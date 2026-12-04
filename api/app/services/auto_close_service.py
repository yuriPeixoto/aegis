"""Automatic closure of tickets left waiting on the client (status pending_closure).

A ticket is inactive since the later of: entering pending_closure
(Ticket.status_changed_at) and its last public message, not counting the
messages this service sends itself. After ``warning_days`` of inactivity the
client gets the warning message; ``wait_days - warning_days`` after the warning,
still without activity, the ticket is resolved with the closing message. A
ticket is never closed without a warning first, so turning the feature on sends
warnings, not a wave of closures.

Internal tickets (opened inside Aegis, external_id ``AEGIS-…``) are left out:
the source system has no such ticket, so no client would read the messages,
and closing the team's own work is the team's call.

Both messages go to the source system as agent replies, through the outbox.
The service never commits: the aegis-worker job commits (or rolls back, in a dry
run) the whole run.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.global_setting import GlobalSetting
from app.models.ticket import Ticket
from app.models.ticket_event import TicketEvent
from app.models.ticket_message import TicketMessage
from app.services.outbox_service import enqueue_webhook
from app.services.sla_service import SlaService
from app.services.ticket_service import INTERNAL_EXTERNAL_ID_PREFIX

logger = logging.getLogger(__name__)

AUTO_CLOSE_AUTHOR = "Aegis System"
WARNING_EVENT = "auto_warning_sent"
CLOSED_EVENT = "auto_closed"
PENDING_CLOSURE = "pending_closure"
CLOSED_STATUS = "resolved"
_STATUS_ACTOR = "Aegis (fechamento automático por inatividade)"

_DEFAULT_WAIT_DAYS = 5
_DEFAULT_WARNING_DAYS = 3


@dataclass(frozen=True)
class AutoCloseSettings:
    enabled: bool
    wait_days: int
    warning_days: int
    close_message: str
    warning_message: str

    @property
    def close_after_warning(self) -> timedelta:
        return timedelta(days=max(self.wait_days - self.warning_days, 0))


class AutoCloseService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_settings(self) -> AutoCloseSettings:
        stmt = select(GlobalSetting).where(GlobalSetting.key.like("auto\\_close\\_%"))
        result = await self.db.execute(stmt)
        values = {row.key: row.value or "" for row in result.scalars()}
        return AutoCloseSettings(
            enabled=values.get("auto_close_enabled") == "true",
            wait_days=int(values.get("auto_close_wait_days") or _DEFAULT_WAIT_DAYS),
            warning_days=int(values.get("auto_close_warning_days") or _DEFAULT_WARNING_DAYS),
            close_message=values.get("auto_close_message", ""),
            warning_message=values.get("auto_close_warning_message", ""),
        )

    async def process_auto_close(self, now: datetime | None = None) -> dict[str, Any]:
        """Warns and closes what is due. Returns the counts and the ticket ids."""
        settings = await self.get_settings()
        if not settings.enabled:
            logger.info("auto-close: disabled")
            return {"enabled": False, "warned": [], "closed": []}

        now = now or datetime.now(UTC)
        result = await self.db.execute(
            select(Ticket)
            .where(
                Ticket.status == PENDING_CLOSURE,
                Ticket.external_id.not_like(f"{INTERNAL_EXTERNAL_ID_PREFIX}%"),
            )
            .options(selectinload(Ticket.source))
            .order_by(Ticket.id)
        )
        warned: list[int] = []
        closed: list[int] = []
        for ticket in result.scalars().all():
            inactive_since = await self._inactive_since(ticket)
            warning_at = await self._warning_sent_at(ticket.id, inactive_since)

            if warning_at is None:
                if now - inactive_since >= timedelta(days=settings.warning_days):
                    await self._warn(ticket, settings, now)
                    warned.append(ticket.id)
            elif now - warning_at >= settings.close_after_warning:
                await self._close(ticket, settings, now)
                closed.append(ticket.id)

        logger.info("auto-close: %d warned, %d closed", len(warned), len(closed))
        return {"enabled": True, "warned": warned, "closed": closed}

    async def _inactive_since(self, ticket: Ticket) -> datetime:
        last_message = await self.db.scalar(
            select(func.max(TicketMessage.created_at)).where(
                TicketMessage.ticket_id == ticket.id,
                TicketMessage.is_internal.is_(False),
                TicketMessage.author_name != AUTO_CLOSE_AUTHOR,
            )
        )
        candidates = [
            moment for moment in (ticket.status_changed_at, last_message) if moment is not None
        ]
        return max(candidates) if candidates else ticket.last_synced_at

    async def _warning_sent_at(self, ticket_id: int, inactive_since: datetime) -> datetime | None:
        """When the warning for the current stretch of inactivity was sent, if it was."""
        return await self.db.scalar(
            select(func.max(TicketEvent.occurred_at)).where(
                TicketEvent.ticket_id == ticket_id,
                TicketEvent.event_type == WARNING_EVENT,
                TicketEvent.occurred_at >= inactive_since,
            )
        )

    async def _warn(self, ticket: Ticket, settings: AutoCloseSettings, now: datetime) -> None:
        self._send_message(ticket, settings.warning_message, now)
        self.db.add(
            TicketEvent(
                ticket_id=ticket.id,
                event_type=WARNING_EVENT,
                payload={"days_inactive": settings.warning_days},
                occurred_at=now,
            )
        )

    async def _close(self, ticket: Ticket, settings: AutoCloseSettings, now: datetime) -> None:
        self._send_message(ticket, settings.close_message, now)
        self.db.add(
            TicketEvent(
                ticket_id=ticket.id,
                event_type=CLOSED_EVENT,
                payload={"reason": "inactivity", "days_inactive": settings.wait_days},
                occurred_at=now,
            )
        )
        old_status = ticket.status
        # The message goes before the status in the outbox: the client reads
        # why the ticket was closed before seeing it closed.
        await self.db.flush()
        ticket._status_change_actor = _STATUS_ACTOR
        ticket.status = CLOSED_STATUS
        ticket.resolved_at = now
        await SlaService(self.db).on_status_changed(ticket, old_status, CLOSED_STATUS, now)

    def _send_message(self, ticket: Ticket, body: str, now: datetime) -> None:
        if not body.strip():
            return
        self.db.add(
            TicketMessage(
                ticket_id=ticket.id,
                direction="outbound",
                author_name=AUTO_CLOSE_AUTHOR,
                body=body,
                created_at=now,
            )
        )
        enqueue_webhook(
            self.db,
            ticket,
            "agent_reply",
            {
                "external_id": ticket.external_id,
                "body": body,
                "agent_name": AUTO_CLOSE_AUTHOR,
                "attachment_ids": [],
            },
        )
