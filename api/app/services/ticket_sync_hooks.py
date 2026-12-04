"""Guarantees that any change to Ticket.status is relayed to the source system's
webhook, no matter which code path made the change.

This exists because the previous convention — "whichever router changes a
ticket's status remembers to call the webhook itself" — kept getting missed:
merge_ticket() never called it (Aegis #1437), AutoCloseService never called it,
and bulk_update() called it under the wrong event_type ("status_updated"
instead of "status_changed", which the GF-side webhook receiver doesn't
recognize). Hooking at the SQLAlchemy Session level catches all of these
uniformly, including future code and the aegis-worker jobs that mutate
Ticket.status directly — mirrors the guarantee SupportTicketObserver gives on
the GF side (see Aegis #1436).

The webhook is written to the outbox inside the same flush, so it commits or
rolls back together with the status change, and the aegis-worker delivers it
with retries (ADR-014). Several status changes of one ticket in one transaction
are all queued, in order; the source ends at the last one.

To attach a human-readable name to a change (otherwise it's reported to the
source system as "Aegis"), set `ticket._status_change_actor` on the instance
before the session is flushed.
"""

from __future__ import annotations

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session, UOWTransaction

from app.models.ticket import Ticket
from app.services.outbox_service import outbox_insert_for_source
from app.services.status_mapping import status_for_source

STATUS_CHANGED_EVENT = "status_changed"
_DEFAULT_ACTOR = "Aegis"


@event.listens_for(Session, "after_flush")
def _queue_ticket_status_changes(session: Session, flush_context: UOWTransaction) -> None:
    # In after_flush the dirty list and attribute history still describe what
    # was just written, and the INSERT runs on the flush's own connection.
    for obj in list(session.dirty):
        if not isinstance(obj, Ticket) or obj.id is None:
            continue

        history = inspect(obj).attrs.status.history
        if not history.has_changes():
            continue

        old_status = history.deleted[0] if history.deleted else None
        new_status = history.added[0] if history.added else obj.status
        if old_status == new_status:
            continue

        actor_name = getattr(obj, "_status_change_actor", None)
        session.connection().execute(
            outbox_insert_for_source(
                source_id=obj.source_id,
                ticket_id=obj.id,
                event_type=STATUS_CHANGED_EVENT,
                payload={
                    "external_id": obj.external_id,
                    "status": status_for_source(new_status),
                    "changed_by": actor_name or _DEFAULT_ACTOR,
                },
            )
        )
