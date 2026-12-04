"""Periodic jobs of the aegis-worker and how one run happens (ADR-014).

A run is one transaction: it takes a transaction-level advisory lock for the
job (another worker, or the manual run route, skips instead of running it
twice), checks again that the job is due when called by the scheduler, runs the
job and records it in job_runs. A dry run rolls everything back and records
nothing. Job services never commit by themselves.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.alert_event import AlertEvent
from app.models.job_run import JobRun, JobRunStatus
from app.models.outbox import OutboxEvent, OutboxStatus
from app.services.auto_close_service import AutoCloseService
from app.services.calendar_reminder_service import CalendarReminderService
from app.services.escalation_service import EscalationService
from app.services.sla_service import SlaService
from app.services.stalled_digest_service import send_stalled_digest

logger = logging.getLogger(__name__)

# First key of the two-key advisory locks taken by jobs ("AEGI" in ASCII).
ADVISORY_LOCK_NAMESPACE = 0x41454749
# After any run (failed or not), wait this long before the scheduler tries again.
MIN_GAP_BETWEEN_RUNS = timedelta(minutes=5)
OUTBOX_DELIVERED_RETENTION = timedelta(days=30)
OUTBOX_DEAD_RETENTION = timedelta(days=90)
JOB_RUN_RETENTION = timedelta(days=90)
# How long a processed alert event_id is remembered for idempotency (docs/alert-ingest.md).
ALERT_EVENT_RETENTION = timedelta(days=90)
_MAX_ERROR_CHARS = 4000

JobFunction = Callable[[AsyncSession], Awaitable[dict[str, Any]]]


class Trigger(StrEnum):
    SCHEDULE = "schedule"
    MANUAL = "manual"
    CLI = "cli"


class RunOutcome(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    LOCKED = "locked"
    NOT_DUE = "not_due"


@dataclass(frozen=True)
class Every:
    interval: timedelta

    def is_due(self, last_success: datetime | None, now: datetime) -> bool:
        return last_success is None or now - last_success >= self.interval


@dataclass(frozen=True)
class DailyAt:
    at: time

    def last_slot(self, now: datetime) -> datetime:
        local_now = now.astimezone(ZoneInfo(settings.scheduler_timezone))
        slot = local_now.replace(hour=self.at.hour, minute=self.at.minute, second=0, microsecond=0)
        if slot > local_now:
            slot -= timedelta(days=1)
        return slot

    def is_due(self, last_success: datetime | None, now: datetime) -> bool:
        return last_success is None or last_success < self.last_slot(now)


@dataclass(frozen=True)
class WeeklyAt:
    weekday: int  # Monday = 0
    at: time

    def last_slot(self, now: datetime) -> datetime:
        local_now = now.astimezone(ZoneInfo(settings.scheduler_timezone))
        slot = local_now.replace(hour=self.at.hour, minute=self.at.minute, second=0, microsecond=0)
        slot -= timedelta(days=(local_now.weekday() - self.weekday) % 7)
        if slot > local_now:
            slot -= timedelta(days=7)
        return slot

    def is_due(self, last_success: datetime | None, now: datetime) -> bool:
        return last_success is None or last_success < self.last_slot(now)


@dataclass(frozen=True)
class Job:
    name: str
    lock_key: int
    schedule: Every | DailyAt | WeeklyAt
    run: JobFunction = field(repr=False)


@dataclass(frozen=True)
class JobResult:
    outcome: RunOutcome
    result: dict[str, Any] | None = None
    error: str | None = None


async def _run_escalation(db: AsyncSession) -> dict[str, Any]:
    return await EscalationService(db).run()


async def _run_auto_close(db: AsyncSession) -> dict[str, Any]:
    return await AutoCloseService(db).process_auto_close()


async def _run_calendar_reminders(db: AsyncSession) -> dict[str, Any]:
    return await CalendarReminderService(db).run()


async def _run_sla_breach(db: AsyncSession) -> dict[str, Any]:
    return await SlaService(db).detect_breaches(datetime.now(UTC))


async def _run_stalled_digest(db: AsyncSession) -> dict[str, Any]:
    return await send_stalled_digest(db, datetime.now(UTC))


async def _run_cleanup(db: AsyncSession) -> dict[str, Any]:
    """Old outbox events (their delivery attempts go with them), job runs and alert
    idempotency records."""
    now = datetime.now(UTC)
    delivered = await db.execute(
        delete(OutboxEvent).where(
            OutboxEvent.status == OutboxStatus.DELIVERED,
            OutboxEvent.finished_at < now - OUTBOX_DELIVERED_RETENTION,
        )
    )
    dead = await db.execute(
        delete(OutboxEvent).where(
            OutboxEvent.status == OutboxStatus.DEAD,
            OutboxEvent.finished_at < now - OUTBOX_DEAD_RETENTION,
        )
    )
    runs = await db.execute(delete(JobRun).where(JobRun.started_at < now - JOB_RUN_RETENTION))
    alert_events = await db.execute(
        delete(AlertEvent).where(AlertEvent.received_at < now - ALERT_EVENT_RETENTION)
    )
    return {
        "outbox_delivered_deleted": delivered.rowcount,  # type: ignore[attr-defined]
        "outbox_dead_deleted": dead.rowcount,  # type: ignore[attr-defined]
        "job_runs_deleted": runs.rowcount,  # type: ignore[attr-defined]
        "alert_events_deleted": alert_events.rowcount,  # type: ignore[attr-defined]
    }


JOBS: dict[str, Job] = {
    job.name: job
    for job in (
        Job("escalation", 1, Every(timedelta(minutes=30)), _run_escalation),
        Job("auto_close", 2, DailyAt(time(2, 0)), _run_auto_close),
        Job("calendar_reminders", 3, DailyAt(time(8, 0)), _run_calendar_reminders),
        Job("cleanup", 4, DailyAt(time(3, 0)), _run_cleanup),
        Job("sla_breach", 5, Every(timedelta(minutes=5)), _run_sla_breach),
        Job("stalled_digest", 6, WeeklyAt(0, time(8, 0)), _run_stalled_digest),
    )
}


async def run_job(
    db: AsyncSession,
    job: Job,
    *,
    trigger: Trigger,
    dry_run: bool = False,
    only_if_due: bool = False,
    now: datetime | None = None,
) -> JobResult:
    """One run of ``job`` in ``db``. Anything pending in ``db`` is committed or
    rolled back with the run, so give it a session with nothing of its own."""
    started_at = now or datetime.now(UTC)
    locked = await db.scalar(
        select(func.pg_try_advisory_xact_lock(ADVISORY_LOCK_NAMESPACE, job.lock_key))
    )
    if not locked:
        await db.rollback()
        logger.info("job %s: already running elsewhere, skipped", job.name)
        return JobResult(RunOutcome.LOCKED)

    if only_if_due and not await is_due(db, job, started_at):
        await db.rollback()
        return JobResult(RunOutcome.NOT_DUE)

    try:
        result = await job.run(db)
    except Exception as exc:
        await db.rollback()
        logger.exception("job %s: failed", job.name)
        error = "".join(traceback.format_exception(exc))[-_MAX_ERROR_CHARS:]
        if not dry_run:
            await _record(db, job, trigger, JobRunStatus.FAILED, started_at, None, error)
        return JobResult(RunOutcome.FAILED, error=error)

    if dry_run:
        await db.rollback()
        logger.info("job %s: dry run, rolled back: %s", job.name, result)
        return JobResult(RunOutcome.SUCCESS, result=result)

    db.add(_job_run(job, trigger, JobRunStatus.SUCCESS, started_at, result, None))
    await db.commit()
    logger.info("job %s: done (%s): %s", job.name, trigger, result)
    return JobResult(RunOutcome.SUCCESS, result=result)


async def is_due(db: AsyncSession, job: Job, now: datetime) -> bool:
    last_run = await db.scalar(select(func.max(JobRun.started_at)).where(JobRun.job == job.name))
    if last_run is not None and now - last_run < MIN_GAP_BETWEEN_RUNS:
        return False
    last_success = await db.scalar(
        select(func.max(JobRun.started_at)).where(
            JobRun.job == job.name, JobRun.status == JobRunStatus.SUCCESS
        )
    )
    return job.schedule.is_due(last_success, now)


async def _record(
    db: AsyncSession,
    job: Job,
    trigger: Trigger,
    status: JobRunStatus,
    started_at: datetime,
    result: dict[str, Any] | None,
    error: str | None,
) -> None:
    db.add(_job_run(job, trigger, status, started_at, result, error))
    await db.commit()


def _job_run(
    job: Job,
    trigger: Trigger,
    status: JobRunStatus,
    started_at: datetime,
    result: dict[str, Any] | None,
    error: str | None,
) -> JobRun:
    return JobRun(
        job=job.name,
        trigger=trigger,
        status=status,
        started_at=started_at,
        finished_at=datetime.now(UTC),
        result=result,
        error=error,
    )
