from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.models.source import Source
    from app.models.tag import Tag
    from app.models.ticket_attachment import TicketAttachment
    from app.models.ticket_checklist_item import TicketChecklistItem
    from app.models.ticket_event import TicketEvent
    from app.models.ticket_message import TicketMessage
    from app.models.user import User

from sqlalchemy import (  # noqa: F401
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from app.core.database import Base
from app.core.search_schema import TICKET_SEARCH_VECTOR_SQL
from app.models.tag import ticket_tags

# Tickets opened inside Aegis (the "Report a problem" flow) get external_id AEGIS-<ts>.
INTERNAL_EXTERNAL_ID_PREFIX = "AEGIS-"


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="RESTRICT"), nullable=False, index=True
    )

    # Identity in the source system (e.g. "SUP-2026-0042")
    external_id: Mapped[str] = mapped_column(String(100), nullable=False)

    # Normalised fields — mapped from source system values
    type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    priority: Mapped[str | None] = mapped_column(String(50), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Raw payload from source — preserved without modification
    source_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # Timestamps from the source system
    source_created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    source_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Assignment — Aegis operator who owns this ticket
    assigned_to_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # SLA deadline — computed in business hours when ticket enters in_progress
    sla_due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    # When the SLA clock first started (first transition to in_progress)
    sla_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Accumulated wall-clock seconds the ticket spent in waiting_client (paused)
    sla_paused_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # Non-null while the ticket is currently paused (waiting_client)
    sla_paused_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # First response clock (docs/sla.md): the deadline for the team's first public
    # reply, set at creation for client tickets when the policy has a target, and
    # when that reply happened (any ticket).
    first_response_due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_response_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # When the ticket was moved to a terminal status (resolved, closed, etc.)
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    # Deployment info — set when ticket moves to pending_closure
    deployment_scheduled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    pr_number: Mapped[str | None] = mapped_column(String(200), nullable=True)

    # CSAT — satisfaction survey
    csat_rating: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    csat_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    csat_submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    csat_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Merge — set when this ticket is absorbed into another
    merged_into_ticket_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True
    )
    merged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Alert contract (docs/alert-ingest.md): the problem this ticket tracks, how many
    # times the source reported it while open, and the closed ticket of the same
    # problem it recurred from.
    alert_fingerprint: Mapped[str | None] = mapped_column(String(200), nullable=True)
    occurrence_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    last_occurrence_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    previous_ticket_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True
    )

    # Aegis-managed timestamps
    first_ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # When the ticket entered its current status — set by ticket_sync_hooks on
    # every status change, whatever the code path (auto-close counts from it).
    status_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Full-text search over subject (weight A) and description (B); generated by
    # the database (app.core.search_schema). Deferred: only queried, never loaded.
    search_vector: Mapped[str] = deferred(
        mapped_column(TSVECTOR, Computed(TICKET_SEARCH_VECTOR_SQL, persisted=True), nullable=False)
    )

    source: Mapped[Source] = relationship("Source", back_populates="tickets")
    events: Mapped[list[TicketEvent]] = relationship(
        "TicketEvent", back_populates="ticket", order_by="TicketEvent.occurred_at"
    )
    messages: Mapped[list[TicketMessage]] = relationship(
        "TicketMessage", back_populates="ticket", order_by="TicketMessage.created_at"
    )
    attachments: Mapped[list[TicketAttachment]] = relationship(
        "TicketAttachment", back_populates="ticket", order_by="TicketAttachment.created_at"
    )
    checklist_items: Mapped[list[TicketChecklistItem]] = relationship(
        "TicketChecklistItem", back_populates="ticket", order_by="TicketChecklistItem.position"
    )
    tags: Mapped[list[Tag]] = relationship("Tag", secondary=ticket_tags, back_populates="tickets")
    assignee: Mapped[User | None] = relationship("User", foreign_keys=[assigned_to_user_id])

    __table_args__ = (
        # Unique ticket per source — prevents duplicate ingestion
        UniqueConstraint("source_id", "external_id", name="uq_ticket_source_external"),
        # At most one open ticket per alert problem — closes the race between two
        # concurrent first occurrences (see AlertIngestService).
        Index(
            "uq_ticket_open_alert_fingerprint",
            "source_id",
            "alert_fingerprint",
            unique=True,
            postgresql_where=text(
                "alert_fingerprint IS NOT NULL "
                "AND status NOT IN ('resolved', 'closed', 'cancelled', 'merged')"
            ),
        ),
        Index("ix_tickets_search_vector", "search_vector", postgresql_using="gin"),
        # Trigram indexes: accent-insensitive substring and typo matching on the
        # subject, substring matching on the reference (SUP-…).
        Index(
            "ix_tickets_subject_trgm",
            func.f_unaccent(text("subject")).label("subject_unaccent"),
            postgresql_using="gin",
            postgresql_ops={"subject_unaccent": "gin_trgm_ops"},
        ),
        Index(
            "ix_tickets_external_id_trgm",
            "external_id",
            postgresql_using="gin",
            postgresql_ops={"external_id": "gin_trgm_ops"},
        ),
    )

    # Transient, never persisted. Deliberately NOT a PEP 526 (`name: Type`)
    # annotation — the declarative mapper scans every one of those and would
    # otherwise try (and fail) to treat this as a column; a type comment keeps
    # mypy happy about the type without SQLAlchemy ever seeing it. Set
    # per-instance by whichever service method changes `status` right before
    # it does, so ticket_sync_hooks can report who made the change to the
    # source system's webhook instead of a generic "Aegis". See Aegis #1436/#1437.
    _status_change_actor = None  # type: str | None

    @property
    def is_internal(self) -> bool:
        """Opened by the team inside Aegis, not by a client through a source."""
        return self.external_id.startswith(INTERNAL_EXTERNAL_ID_PREFIX)
