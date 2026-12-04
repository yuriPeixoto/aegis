"""Jobs of the aegis-worker: one run under an advisory lock, recorded in job_runs
(ADR-014)."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.alert_event import AlertEvent
from app.models.global_setting import GlobalSetting
from app.models.job_run import JobRun
from app.models.outbox import OutboxEvent
from app.services.job_runner import (
    ADVISORY_LOCK_NAMESPACE,
    JOBS,
    DailyAt,
    Every,
    Job,
    RunOutcome,
    Trigger,
    is_due,
    run_job,
)
from app.worker.scheduler import JobScheduler

_TZ = ZoneInfo("America/Cuiaba")


async def _write_marker(db: AsyncSession) -> dict[str, Any]:
    db.add(GlobalSetting(key="job_marker", value="written"))
    await db.flush()
    return {"wrote": 1}


async def _explode(db: AsyncSession) -> dict[str, Any]:
    db.add(GlobalSetting(key="job_marker", value="half-done"))
    await db.flush()
    raise RuntimeError("boom")


MARKER_JOB = Job("marker", 101, Every(timedelta(minutes=30)), _write_marker)
FAILING_JOB = Job("failing", 102, Every(timedelta(minutes=30)), _explode)


async def marker(db: AsyncSession) -> str | None:
    db.expire_all()
    return await db.scalar(select(GlobalSetting.value).where(GlobalSetting.key == "job_marker"))


async def runs(db: AsyncSession, job: str) -> list[JobRun]:
    result = await db.execute(select(JobRun).where(JobRun.job == job).order_by(JobRun.id))
    return list(result.scalars().all())


@pytest.mark.asyncio
async def test_a_run_commits_the_job_and_records_it(
    session_factory: async_sessionmaker[AsyncSession], db_session: AsyncSession
) -> None:
    async with session_factory() as session:
        result = await run_job(session, MARKER_JOB, trigger=Trigger.CLI)

    assert result.outcome == RunOutcome.SUCCESS
    assert result.result == {"wrote": 1}
    assert await marker(db_session) == "written"
    [run] = await runs(db_session, "marker")
    assert (run.status, run.trigger, run.result) == ("success", "cli", {"wrote": 1})
    assert run.finished_at >= run.started_at


@pytest.mark.asyncio
async def test_a_dry_run_rolls_back_and_records_nothing(
    session_factory: async_sessionmaker[AsyncSession], db_session: AsyncSession
) -> None:
    async with session_factory() as session:
        result = await run_job(session, MARKER_JOB, trigger=Trigger.CLI, dry_run=True)

    assert result.outcome == RunOutcome.SUCCESS
    assert result.result == {"wrote": 1}
    assert await marker(db_session) is None
    assert await runs(db_session, "marker") == []


@pytest.mark.asyncio
async def test_a_failure_is_rolled_back_and_recorded_with_the_traceback(
    session_factory: async_sessionmaker[AsyncSession], db_session: AsyncSession
) -> None:
    async with session_factory() as session:
        result = await run_job(session, FAILING_JOB, trigger=Trigger.SCHEDULE)

    assert result.outcome == RunOutcome.FAILED
    assert await marker(db_session) is None
    [run] = await runs(db_session, "failing")
    assert run.status == "failed"
    assert run.error is not None
    assert "RuntimeError: boom" in run.error


@pytest.mark.asyncio
async def test_a_job_held_by_another_worker_is_skipped(
    session_factory: async_sessionmaker[AsyncSession], db_session: AsyncSession
) -> None:
    async with session_factory() as other_worker:
        await other_worker.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :key)"),
            {"ns": ADVISORY_LOCK_NAMESPACE, "key": MARKER_JOB.lock_key},
        )
        async with session_factory() as session:
            result = await run_job(session, MARKER_JOB, trigger=Trigger.SCHEDULE)
        await other_worker.rollback()

    assert result.outcome == RunOutcome.LOCKED
    assert await marker(db_session) is None


@pytest.mark.asyncio
async def test_manual_run_answers_409_while_the_worker_runs_the_job(
    admin_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    async with session_factory() as worker:
        await worker.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :key)"),
            {"ns": ADVISORY_LOCK_NAMESPACE, "key": JOBS["escalation"].lock_key},
        )
        resp = await admin_client.post("/v1/escalation/run")
        await worker.rollback()

    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_manual_run_is_recorded(admin_client: AsyncClient, db_session: AsyncSession) -> None:
    resp = await admin_client.post("/v1/escalation/run")

    assert resp.status_code == 200
    assert resp.json()["rules_evaluated"] == 0
    [run] = await runs(db_session, "escalation")
    assert (run.status, run.trigger) == ("success", "manual")


def test_every_is_due_after_its_interval() -> None:
    schedule = Every(timedelta(minutes=30))
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)

    assert schedule.is_due(None, now)
    assert not schedule.is_due(now - timedelta(minutes=29), now)
    assert schedule.is_due(now - timedelta(minutes=30), now)


def test_daily_at_is_due_once_per_local_day_after_its_time() -> None:
    schedule = DailyAt(time(2, 0))
    before_slot = datetime(2026, 12, 4, 1, 59, tzinfo=_TZ)
    after_slot = datetime(2026, 12, 4, 2, 1, tzinfo=_TZ)
    ran_yesterday = datetime(2026, 12, 3, 2, 0, 30, tzinfo=_TZ)

    assert not schedule.is_due(ran_yesterday, before_slot)
    assert schedule.is_due(ran_yesterday, after_slot)
    assert not schedule.is_due(after_slot, after_slot + timedelta(hours=20))
    assert schedule.is_due(None, before_slot)


@pytest.mark.asyncio
async def test_not_due_right_after_a_run_even_a_failed_one(db_session: AsyncSession) -> None:
    now = datetime.now(UTC)
    db_session.add(
        JobRun(
            job="failing",
            trigger="schedule",
            status="failed",
            started_at=now - timedelta(minutes=2),
            finished_at=now - timedelta(minutes=2),
        )
    )
    await db_session.commit()

    assert not await is_due(db_session, FAILING_JOB, now)
    assert await is_due(db_session, FAILING_JOB, now + timedelta(minutes=4))


@pytest.mark.asyncio
async def test_scheduler_runs_due_jobs_once(
    session_factory: async_sessionmaker[AsyncSession], db_session: AsyncSession
) -> None:
    scheduler = JobScheduler(session_factory, {MARKER_JOB.name: MARKER_JOB})

    assert await scheduler.run_due_once() == {"marker": RunOutcome.SUCCESS}
    assert await scheduler.run_due_once() == {"marker": RunOutcome.NOT_DUE}
    assert len(await runs(db_session, "marker")) == 1


@pytest.mark.asyncio
async def test_cleanup_removes_old_finished_outbox_events_only(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    ingested_ticket: dict,
) -> None:
    now = datetime.now(UTC)

    def event(status: str, finished_days_ago: int | None) -> OutboxEvent:
        return OutboxEvent(
            source_id=ingested_ticket["source_id"],
            ticket_id=None,
            event_type="status_changed",
            payload={},
            status=status,
            finished_at=None
            if finished_days_ago is None
            else now - timedelta(days=finished_days_ago),
        )

    db_session.add_all(
        [
            event("delivered", 31),  # deleted
            event("delivered", 5),
            event("dead", 31),
            event("dead", 91),  # deleted
            event("pending", None),
        ]
    )
    await db_session.commit()

    async with session_factory() as session:
        result = await run_job(session, JOBS["cleanup"], trigger=Trigger.CLI)

    assert result.result == {
        "outbox_delivered_deleted": 1,
        "outbox_dead_deleted": 1,
        "job_runs_deleted": 0,
        "alert_events_deleted": 0,
    }
    remaining = await db_session.scalar(select(func.count()).select_from(OutboxEvent))
    assert remaining == 3


@pytest.mark.asyncio
async def test_cleanup_forgets_alert_event_ids_after_90_days(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    ingested_ticket: dict,
) -> None:
    now = datetime.now(UTC)

    def alert_event(event_id: str, days_ago: int) -> AlertEvent:
        return AlertEvent(
            source_id=ingested_ticket["source_id"],
            event_id=event_id,
            fingerprint="disk-full",
            result="occurrence",
            received_at=now - timedelta(days=days_ago),
        )

    db_session.add_all([alert_event("old", 91), alert_event("recent", 89)])
    await db_session.commit()

    async with session_factory() as session:
        result = await run_job(session, JOBS["cleanup"], trigger=Trigger.CLI)

    assert result.result is not None
    assert result.result["alert_events_deleted"] == 1
    remaining = await db_session.scalars(select(AlertEvent.event_id))
    assert list(remaining) == ["recent"]
