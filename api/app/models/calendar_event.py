from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import Date, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.source import Source
    from app.models.ticket import Ticket
    from app.models.user import User

EVENT_TYPE_ON_CALL = "on_call"
EVENT_TYPE_TRAINING = "training"
EVENT_TYPE_DEPLOYMENT = "deployment"
EVENT_TYPE_TASK = "task"


class CalendarEvent(Base):
    __tablename__ = "calendar_events"
    __table_args__ = (
        Index("ix_calendar_events_agent_id", "agent_id"),
        Index("ix_calendar_events_event_date", "event_date"),
        Index("ix_calendar_events_type", "type"),
        # One on-call agent per day.
        Index(
            "uq_on_call_per_date",
            "event_date",
            unique=True,
            postgresql_where=text("type = 'on_call'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="on_call | training | deployment | task"
    )
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    agent_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    start_time: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "HH:MM"
    end_time: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "HH:MM"
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("sources.id", ondelete="SET NULL"), nullable=True
    )
    ticket_id: Mapped[int | None] = mapped_column(
        ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True
    )
    # override manual, "#RRGGBB"
    color: Mapped[str | None] = mapped_column(String(7), nullable=True)
    # PR vinculado, se houver
    pr_number: Mapped[str | None] = mapped_column(String(200), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # tarefa concluída (fechamento do ticket) — presença = "feita"
    recurrence_group_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True
    )  # UUID compartilhado entre as ocorrências materializadas de uma série
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    agent: Mapped[User] = relationship("User", foreign_keys=[agent_id], lazy="selectin")
    source: Mapped[Source | None] = relationship(
        "Source", foreign_keys=[source_id], lazy="selectin"
    )
    ticket: Mapped[Ticket | None] = relationship(
        "Ticket", foreign_keys=[ticket_id], lazy="selectin"
    )
