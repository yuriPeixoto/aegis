from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.user import User


class EscalationRule(Base):
    __tablename__ = "escalation_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Trigger
    trigger_type: Mapped[str] = mapped_column(String(50), nullable=False)
    trigger_hours: Mapped[float] = mapped_column(Float, nullable=False)

    # Conditions (empty list = match all)
    condition_priority: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    condition_status: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)

    # Action
    action_type: Mapped[str] = mapped_column(String(50), nullable=False)
    action_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action_tag_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tags.id", ondelete="SET NULL"), nullable=True
    )
    cooldown_hours: Mapped[float] = mapped_column(Float, nullable=False, default=24.0)
    # Whether the rule looks at internal tickets (AEGIS-…): off for "no update" rules,
    # since those tickets are the team's own backlog
    include_internal: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    action_user: Mapped[User | None] = relationship(
        "User", foreign_keys=[action_user_id], lazy="selectin"
    )


class TicketEscalation(Base):
    __tablename__ = "ticket_escalations"
    __table_args__ = (
        Index("ix_ticket_escalations_ticket_id", "ticket_id"),
        Index("ix_ticket_escalations_rule_ticket", "rule_id", "ticket_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    rule_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("escalation_rules.id", ondelete="SET NULL"), nullable=True
    )
    rule_name: Mapped[str] = mapped_column(String(255), nullable=False)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # The state the rule warned about (EscalationService): it warns once per state.
    # Null on rows from before 1.11.0.
    state_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
