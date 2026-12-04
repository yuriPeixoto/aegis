from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.ticket import Ticket


class SlaEventKind(StrEnum):
    # Resolution clock
    STARTED = "started"
    PAUSED = "paused"
    RESUMED = "resumed"
    BREACHED = "breached"
    STOPPED = "stopped"
    DUE_OVERRIDDEN = "due_overridden"
    # First response clock
    FIRST_RESPONSE = "first_response"
    FIRST_RESPONSE_BREACHED = "first_response_breached"


# One breach per ticket and deadline: the job and the code paths that notice a late
# finish can both try to record it.
BREACH_KINDS = (SlaEventKind.BREACHED, SlaEventKind.FIRST_RESPONSE_BREACHED)
BREACH_UNIQUE_INDEX = "uq_sla_events_breach"
BREACH_UNIQUE_WHERE = "kind IN ('breached', 'first_response_breached')"


class SlaEvent(Base):
    """Append-only history of a ticket's SLA clocks, for metrics (docs/sla.md).

    The ticket row keeps the current state (sla_due_at, sla_paused_since,
    first_response_at); these rows say when each transition happened."""

    __tablename__ = "sla_events"
    __table_args__ = (
        CheckConstraint(
            "kind IN (" + ", ".join(f"'{kind.value}'" for kind in SlaEventKind) + ")",
            name="ck_sla_events_kind",
        ),
        Index("ix_sla_events_ticket_occurred", "ticket_id", "occurred_at"),
        Index("ix_sla_events_kind_occurred", "kind", "occurred_at"),
        Index(
            BREACH_UNIQUE_INDEX,
            "ticket_id",
            "kind",
            "due_at",
            unique=True,
            postgresql_where=text(BREACH_UNIQUE_WHERE),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    # When the transition happened (a breach: the deadline itself, not when the
    # worker noticed it — that goes in payload.detected_at)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # The deadline in force for this clock at that moment
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    ticket: Mapped[Ticket] = relationship("Ticket")
