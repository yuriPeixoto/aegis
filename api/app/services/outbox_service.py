"""Writing webhooks to the outbox (ADR-014).

Nothing here sends anything: rows written by these functions are delivered by
the aegis-worker (app/worker). Both functions only add to the current
transaction — the caller commits, together with the change being reported.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Insert, Integer, String, insert, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox import OutboxEvent
from app.models.source import Source
from app.models.ticket import Ticket


def enqueue_webhook(
    db: AsyncSession, ticket: Ticket, event_type: str, payload: dict[str, Any]
) -> bool:
    """Queue a webhook about ``ticket`` for its source, if the source has a webhook URL.

    ``ticket.source`` must already be loaded. Returns whether an event was queued.
    """
    source = ticket.source
    if source is None or not source.webhook_url:
        return False
    db.add(
        OutboxEvent(
            source_id=source.id,
            ticket_id=ticket.id,
            event_type=event_type,
            payload=payload,
        )
    )
    return True


def outbox_insert_for_source(
    *, source_id: int, ticket_id: int | None, event_type: str, payload: dict[str, Any]
) -> Insert:
    """INSERT … SELECT that queues a webhook only if the source has a webhook URL.

    For code that runs inside a flush (ticket_sync_hooks), where loading the
    source through the ORM is not an option.
    """
    has_webhook = select(
        Source.id,
        literal(ticket_id, Integer()),
        literal(event_type, String()),
        literal(payload, JSONB),
    ).where(Source.id == source_id, Source.webhook_url.is_not(None), Source.webhook_url != "")
    return insert(OutboxEvent).from_select(
        ["source_id", "ticket_id", "event_type", "payload"], has_webhook
    )
