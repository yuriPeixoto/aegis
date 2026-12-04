"""A job started from the API (an admin's "run now" button)."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.job_runner import Job, RunOutcome, Trigger, run_job


async def run_job_or_raise(db: AsyncSession, job: Job) -> dict[str, Any]:
    """Run ``job`` now (under its advisory lock) and return its result.

    409 when the worker is running it at this moment; 500 when it fails (the
    failure is recorded in job_runs and logged with the traceback).
    """
    outcome = await run_job(db, job, trigger=Trigger.MANUAL)
    if outcome.outcome == RunOutcome.LOCKED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job {job.name} is already running",
        )
    if outcome.outcome != RunOutcome.SUCCESS or outcome.result is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Job {job.name} failed",
        )
    return outcome.result
