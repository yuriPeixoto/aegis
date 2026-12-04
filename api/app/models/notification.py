from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.models.calendar_event import CalendarEvent
    from app.models.ticket import Ticket
    from app.models.ticket_message import TicketMessage
    from app.models.user import User

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_user_unread", "user_id", "read_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)

    # Recipient
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # mention | new_ticket | new_client_message | assigned | critical_source |
    # on_call_reminder | training_reminder | stalled_digest
    type: Mapped[str] = mapped_column(String(50), nullable=False)

    # Ticket-related (nullable — calendar notifications don't have a ticket)
    ticket_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=True
    )
    message_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("ticket_messages.id", ondelete="CASCADE"), nullable=True
    )

    # Calendar-related (nullable — ticket notifications don't have a calendar event)
    calendar_event_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("calendar_events.id", ondelete="CASCADE"), nullable=True
    )
    event_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Denormalized for display — avoids joins in the notification dropdown
    actor_name: Mapped[str] = mapped_column(String(255), nullable=False)
    ticket_subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ticket_external_id: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Data of a notification not about one ticket (stalled_digest: the counts)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])
    ticket: Mapped[Ticket | None] = relationship("Ticket")
    message: Mapped[TicketMessage | None] = relationship("TicketMessage")
    calendar_event: Mapped[CalendarEvent | None] = relationship("CalendarEvent")
