from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class JobRunStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"


class JobRun(Base):
    """One run of an aegis-worker job (escalation, auto-close, …), with its result.

    The scheduler reads the last runs to decide whether a job is due, so a
    restart neither skips nor repeats a run. Dry runs are not recorded.
    """

    __tablename__ = "job_runs"
    __table_args__ = (
        CheckConstraint("status IN ('success', 'failed')", name="ck_job_runs_status"),
        Index("ix_job_runs_job_started_at", "job", "started_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job: Mapped[str] = mapped_column(String(50), nullable=False)
    trigger: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
