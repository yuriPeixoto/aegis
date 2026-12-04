"""Runs the periodic jobs (app.services.job_runner.JOBS) when they are due."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.job_runner import JOBS, Job, RunOutcome, Trigger, run_job
from app.worker.delivery import wait_or_stop

logger = logging.getLogger(__name__)

DEFAULT_TICK_SECONDS = 30.0


class JobScheduler:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        jobs: dict[str, Job] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._jobs = jobs if jobs is not None else JOBS

    async def run_due_once(self) -> dict[str, RunOutcome]:
        """Give every job a chance to run; each one runs in its own session."""
        outcomes: dict[str, RunOutcome] = {}
        for job in self._jobs.values():
            async with self._session_factory() as session:
                result = await run_job(session, job, trigger=Trigger.SCHEDULE, only_if_due=True)
            outcomes[job.name] = result.outcome
        return outcomes

    async def run_forever(
        self, stop: asyncio.Event, tick_seconds: float = DEFAULT_TICK_SECONDS
    ) -> None:
        while not stop.is_set():
            try:
                await self.run_due_once()
            except Exception:
                logger.exception("scheduler: round failed")
            await wait_or_stop(stop, tick_seconds)
