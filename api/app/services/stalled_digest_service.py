"""Weekly digest of stalled tickets (Aegis #1953): one bell notification per person
an escalation rule warns, listing the tickets that rule already warned about and
that are still in the same state. Creates no note on any ticket."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification import Notification
from app.models.ticket import Ticket
from app.services.escalation_service import ESCALATION_AUTHOR, EscalationService, StalledTicket

STALLED_DIGEST_TYPE = "stalled_digest"


def sla_breached(ticket: Ticket, now: datetime) -> bool:
    return (
        ticket.sla_due_at is not None
        and ticket.sla_due_at < now
        and ticket.sla_paused_since is None
    )


def digest_payload(entries: list[StalledTicket], now: datetime) -> dict[str, int]:
    oldest = min(entry.since for entry in entries)
    return {
        "count": len(entries),
        "clients": sum(1 for entry in entries if not entry.ticket.is_internal),
        "sla_breached": sum(1 for entry in entries if sla_breached(entry.ticket, now)),
        "oldest_days": (now - oldest).days,
    }


async def send_stalled_digest(db: AsyncSession, now: datetime) -> dict[str, Any]:
    """Never commits: the aegis-worker job does."""
    escalation = EscalationService(db)
    stalled = await escalation.stalled(now)
    rules = {rule.id: rule for rule in await escalation.active_rules()}

    audiences: dict[int, list[int]] = {}
    per_user: dict[int, dict[int, StalledTicket]] = {}
    for entry in stalled:
        for rule_id in entry.rule_ids:
            if rule_id not in audiences:
                audiences[rule_id] = await escalation.audience_ids(rules[rule_id])
            for user_id in audiences[rule_id]:
                per_user.setdefault(user_id, {})[entry.ticket.id] = entry

    for user_id, entries in per_user.items():
        db.add(
            Notification(
                user_id=user_id,
                type=STALLED_DIGEST_TYPE,
                actor_name=ESCALATION_AUTHOR,
                payload=digest_payload(list(entries.values()), now),
            )
        )
    return {"stalled": len(stalled), "recipients": len(per_user)}
