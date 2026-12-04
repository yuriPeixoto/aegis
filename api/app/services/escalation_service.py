"""Escalation rules: warn once per state, never once per run (Aegis #1953).

A rule matches a ticket in some state: no real activity since X, SLA deadline D
passed or close, no assignee since Y. It acts once for that state (a note, a
reassignment, a tag, a priority bump) and records the state in ticket_escalations.
While the ticket stays in that state it is "stalled": the rule does not act again,
and the ticket shows up in the stalled list and the weekly digest instead. Real
activity (a message, a status or assignee change) or a new deadline starts a new
state, and the rule may act again, no sooner than its cooldown.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, not_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models.escalation_rule import EscalationRule, TicketEscalation
from app.models.notification import Notification
from app.models.tag import Tag, ticket_tags
from app.models.ticket import INTERNAL_EXTERNAL_ID_PREFIX, Ticket
from app.models.ticket_event import TicketEvent
from app.models.ticket_message import TicketMessage
from app.models.user import User
from app.schemas.escalation import EscalationRuleCreate, EscalationRuleUpdate
from app.services.outbox_service import enqueue_webhook

logger = logging.getLogger(__name__)

_TERMINAL_STATUSES = {"resolved", "closed", "cancelled", "merged"}

_PRIORITY_ORDER = ["low", "medium", "high", "urgent"]

ESCALATION_AUTHOR = "Aegis (automático)"
# Escalation's own events are not activity: a warning must not reset the clock it
# warns about.
_OWN_EVENT_PREFIX = "escalation_"
_ASSIGNMENT_EVENTS = ("assigned", "escalation_reassigned")
_NOTE_TIME_FORMAT = "%d/%m %H:%M"


def _bump_priority(current: str | None) -> str | None:
    if current is None:
        return None
    try:
        idx = _PRIORITY_ORDER.index(current.lower())
        if idx < len(_PRIORITY_ORDER) - 1:
            return _PRIORITY_ORDER[idx + 1]
    except ValueError:
        pass
    return current


class Decision(StrEnum):
    ACT = "act"
    STALLED = "stalled"  # already warned about this state
    COOLDOWN = "cooldown"  # a new state, but the rule acted too recently


@dataclass(frozen=True)
class TicketState:
    """The state a rule matches a ticket in: since when, and the key that tells
    one state from the next."""

    since: datetime
    key: str


@dataclass(frozen=True)
class Match:
    ticket: Ticket
    state: TicketState
    decision: Decision


@dataclass
class StalledTicket:
    ticket: Ticket
    since: datetime
    rule_ids: list[int] = field(default_factory=list)


class EscalationService:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    # ── CRUD ──────────────────────────────────────────────────────────────────

    async def list_rules(self) -> list[EscalationRule]:
        result = await self._db.execute(select(EscalationRule).order_by(EscalationRule.created_at))
        return list(result.scalars().all())

    async def get_rule(self, rule_id: int) -> EscalationRule | None:
        result = await self._db.execute(select(EscalationRule).where(EscalationRule.id == rule_id))
        return result.scalar_one_or_none()

    async def create_rule(self, data: EscalationRuleCreate) -> EscalationRule:
        include_internal = (
            data.include_internal
            if data.include_internal is not None
            else data.trigger_type != "no_update"
        )
        rule = EscalationRule(
            name=data.name,
            is_active=data.is_active,
            trigger_type=data.trigger_type,
            trigger_hours=data.trigger_hours,
            condition_priority=data.condition_priority,
            condition_status=data.condition_status,
            action_type=data.action_type,
            action_user_id=data.action_user_id,
            action_tag_id=data.action_tag_id,
            cooldown_hours=data.cooldown_hours,
            include_internal=include_internal,
        )
        self._db.add(rule)
        await self._db.commit()
        await self._db.refresh(rule)
        return rule

    async def update_rule(self, rule_id: int, data: EscalationRuleUpdate) -> EscalationRule | None:
        rule = await self.get_rule(rule_id)
        if rule is None:
            return None
        for field_name, value in data.model_dump(exclude_unset=True).items():
            if field_name == "include_internal" and value is None:
                continue  # not nullable: null means "leave it"
            setattr(rule, field_name, value)
        await self._db.commit()
        await self._db.refresh(rule)
        return rule

    async def delete_rule(self, rule_id: int) -> bool:
        rule = await self.get_rule(rule_id)
        if rule is None:
            return False
        await self._db.delete(rule)
        await self._db.commit()
        return True

    # ── Run ───────────────────────────────────────────────────────────────────

    async def run(self, now: datetime | None = None) -> dict[str, Any]:
        """Evaluate all active rules against active tickets.

        Never commits: the aegis-worker job (or the manual run route) does."""
        now = now or datetime.now(tz=UTC)
        rules = await self.active_rules()

        tickets_escalated = 0
        stalled = 0
        actions_taken: list[str] = []

        for rule in rules:
            for match in await self._evaluate(rule, now):
                if match.decision == Decision.STALLED:
                    stalled += 1
                if match.decision != Decision.ACT:
                    continue
                action_desc = await self._apply_action(rule, match.ticket, match.state, now)
                if action_desc is None:
                    continue
                await self._log_escalation(rule, match.ticket.id, match.state, now)
                tickets_escalated += 1
                actions_taken.append(action_desc)
                logger.info(
                    "escalation: rule=%d ticket=%d action=%s",
                    rule.id,
                    match.ticket.id,
                    action_desc,
                )

        return {
            "rules_evaluated": len(rules),
            "tickets_escalated": tickets_escalated,
            "tickets_stalled": stalled,
            "actions_taken": actions_taken,
        }

    async def stalled(self, now: datetime | None = None) -> list[StalledTicket]:
        """Tickets a rule already warned about that are still in the same state,
        the one that has been stalled longest first."""
        now = now or datetime.now(tz=UTC)
        by_ticket: dict[int, StalledTicket] = {}
        for rule in await self.active_rules():
            for match in await self._evaluate(rule, now):
                if match.decision != Decision.STALLED:
                    continue
                entry = by_ticket.get(match.ticket.id)
                if entry is None:
                    entry = by_ticket[match.ticket.id] = StalledTicket(
                        ticket=match.ticket, since=match.state.since
                    )
                entry.since = min(entry.since, match.state.since)
                entry.rule_ids.append(rule.id)
        return sorted(by_ticket.values(), key=lambda entry: entry.since)

    async def audience_ids(self, rule: EscalationRule) -> list[int]:
        """Who a rule warns: its notify audience; for the other actions, the admins."""
        action = rule.action_type if rule.action_type == "notify_senior_agents" else "notify_admins"
        return await self._get_notify_user_ids(action)

    async def active_rules(self) -> list[EscalationRule]:
        result = await self._db.execute(
            select(EscalationRule)
            .where(EscalationRule.is_active.is_(True))
            .order_by(EscalationRule.id)
        )
        return list(result.scalars().all())

    async def _evaluate(self, rule: EscalationRule, now: datetime) -> list[Match]:
        tickets = await self._fetch_candidate_tickets(rule, now)
        if not tickets:
            return []
        states = await self._states(rule, tickets, now)
        last = await self._last_escalations(rule.id, list(states))
        cooldown_cutoff = now - timedelta(hours=rule.cooldown_hours)

        matches: list[Match] = []
        for ticket in tickets:
            state = states.get(ticket.id)
            if state is None:
                continue
            previous = last.get(ticket.id)
            decision = Decision.ACT
            if previous is not None:
                if self._same_state(previous, state):
                    decision = Decision.STALLED
                elif previous.triggered_at >= cooldown_cutoff:
                    decision = Decision.COOLDOWN
            matches.append(Match(ticket=ticket, state=state, decision=decision))
        return matches

    @staticmethod
    def _same_state(previous: TicketEscalation, state: TicketState) -> bool:
        if previous.state_key is not None:
            return previous.state_key == state.key
        # A row from before 1.11.0 has no key: it warned about the current state if
        # it fired after that state began.
        return previous.triggered_at >= state.since

    async def _states(
        self, rule: EscalationRule, tickets: list[Ticket], now: datetime
    ) -> dict[int, TicketState]:
        threshold = now - timedelta(hours=rule.trigger_hours)
        states: dict[int, TicketState] = {}

        if rule.trigger_type in ("sla_breach", "sla_at_risk"):
            for ticket in tickets:
                due = ticket.sla_due_at
                if due is None:
                    continue
                since = (
                    due
                    if rule.trigger_type == "sla_breach"
                    else due - timedelta(hours=rule.trigger_hours)
                )
                states[ticket.id] = TicketState(since=since, key=f"due:{due.isoformat()}")
            return states

        if rule.trigger_type == "no_update":
            activity = await self._last_activity_map([t.id for t in tickets])
            prefix = "activity"
        elif rule.trigger_type == "unassigned_time":
            activity = await self._last_assignment_map([t.id for t in tickets])
            prefix = "unassigned"
        else:
            return states

        for ticket in tickets:
            since = activity.get(ticket.id) or ticket.first_ingested_at
            if since > threshold:
                continue
            states[ticket.id] = TicketState(since=since, key=f"{prefix}:{since.isoformat()}")
        return states

    async def _fetch_candidate_tickets(self, rule: EscalationRule, now: datetime) -> list[Ticket]:
        stmt = select(Ticket).where(
            Ticket.status.notin_(_TERMINAL_STATUSES),
        )

        # Apply condition filters
        if rule.condition_priority:
            stmt = stmt.where(Ticket.priority.in_(rule.condition_priority))
        if rule.condition_status:
            stmt = stmt.where(Ticket.status.in_(rule.condition_status))
        if not rule.include_internal:
            stmt = stmt.where(Ticket.external_id.not_like(f"{INTERNAL_EXTERNAL_ID_PREFIX}%"))

        # Trigger-type pre-filter at SQL level where possible
        threshold = now - timedelta(hours=rule.trigger_hours)
        if rule.trigger_type == "sla_breach":
            stmt = stmt.where(
                Ticket.sla_due_at.isnot(None),
                Ticket.sla_due_at <= now,
                Ticket.sla_paused_since.is_(None),
            )
        elif rule.trigger_type == "sla_at_risk":
            stmt = stmt.where(
                Ticket.sla_due_at.isnot(None),
                Ticket.sla_due_at > now,
                Ticket.sla_due_at <= now + timedelta(hours=rule.trigger_hours),
                Ticket.sla_paused_since.is_(None),
            )
        elif rule.trigger_type == "unassigned_time":
            stmt = stmt.where(
                Ticket.assigned_to_user_id.is_(None),
                Ticket.first_ingested_at <= threshold,
            )
        # no_update is decided from the last activity (_states)

        result = await self._db.execute(
            stmt.options(selectinload(Ticket.source)).order_by(Ticket.id)
        )
        return list(result.scalars().all())

    async def _last_activity_map(self, ticket_ids: list[int]) -> dict[int, datetime]:
        """Last real activity per ticket: messages and events, minus escalation's own
        notes and events (and the automatic notes from before they were tagged)."""
        messages = await self._db.execute(
            select(TicketMessage.ticket_id, func.max(TicketMessage.created_at))
            .where(
                TicketMessage.ticket_id.in_(ticket_ids),
                TicketMessage.escalation_rule_id.is_(None),
                not_(
                    and_(
                        TicketMessage.is_internal.is_(True),
                        TicketMessage.author_name == ESCALATION_AUTHOR,
                    )
                ),
            )
            .group_by(TicketMessage.ticket_id)
        )
        events = await self._db.execute(
            select(TicketEvent.ticket_id, func.max(TicketEvent.occurred_at))
            .where(
                TicketEvent.ticket_id.in_(ticket_ids),
                TicketEvent.event_type.not_like(f"{_OWN_EVENT_PREFIX}%"),
            )
            .group_by(TicketEvent.ticket_id)
        )
        latest: dict[int, datetime] = {}
        for ticket_id, at in [*messages.all(), *events.all()]:
            if at is not None and (ticket_id not in latest or at > latest[ticket_id]):
                latest[ticket_id] = at
        return latest

    async def _last_assignment_map(self, ticket_ids: list[int]) -> dict[int, datetime]:
        result = await self._db.execute(
            select(TicketEvent.ticket_id, func.max(TicketEvent.occurred_at))
            .where(
                TicketEvent.ticket_id.in_(ticket_ids),
                TicketEvent.event_type.in_(_ASSIGNMENT_EVENTS),
            )
            .group_by(TicketEvent.ticket_id)
        )
        return {ticket_id: at for ticket_id, at in result.all() if at is not None}

    async def _last_escalations(
        self, rule_id: int, ticket_ids: list[int]
    ) -> dict[int, TicketEscalation]:
        if not ticket_ids:
            return {}
        result = await self._db.execute(
            select(TicketEscalation)
            .where(
                TicketEscalation.rule_id == rule_id,
                TicketEscalation.ticket_id.in_(ticket_ids),
            )
            .order_by(TicketEscalation.ticket_id, TicketEscalation.triggered_at.desc())
            .distinct(TicketEscalation.ticket_id)
        )
        return {row.ticket_id: row for row in result.scalars().all()}

    # ── Actions ───────────────────────────────────────────────────────────────

    async def _apply_action(
        self, rule: EscalationRule, ticket: Ticket, state: TicketState, now: datetime
    ) -> str | None:
        if rule.action_type == "reassign_to_user":
            if rule.action_user_id is None:
                return None
            await self._db.execute(
                update(Ticket)
                .where(Ticket.id == ticket.id)
                .values(assigned_to_user_id=rule.action_user_id)
            )
            user_result = await self._db.execute(select(User).where(User.id == rule.action_user_id))
            user = user_result.scalar_one_or_none()
            user_name = user.name if user else f"user#{rule.action_user_id}"
            enqueue_webhook(
                self._db,
                ticket,
                "assigned",
                {"external_id": ticket.external_id, "assigned_to_name": user_name},
            )
            self._db.add(
                TicketEvent(
                    ticket_id=ticket.id,
                    event_type="escalation_reassigned",
                    payload={"rule": rule.name, "assigned_to": user_name},
                    occurred_at=now,
                )
            )
            return f"ticket#{ticket.id}: reassigned to {user_name} (rule: {rule.name})"

        elif rule.action_type == "increase_priority":
            new_priority = _bump_priority(ticket.priority)
            if new_priority == ticket.priority:
                return None  # already at max
            await self._db.execute(
                update(Ticket).where(Ticket.id == ticket.id).values(priority=new_priority)
            )
            enqueue_webhook(
                self._db,
                ticket,
                "priority_updated",
                {
                    "external_id": ticket.external_id,
                    "priority": new_priority,
                    "changed_by": f"Aegis (escalation: {rule.name})",
                },
            )
            self._db.add(
                TicketEvent(
                    ticket_id=ticket.id,
                    event_type="escalation_priority_increased",
                    payload={
                        "rule": rule.name,
                        "from": ticket.priority,
                        "to": new_priority,
                    },
                    occurred_at=now,
                )
            )
            return (
                f"ticket#{ticket.id}: priority {ticket.priority} → {new_priority}"
                f" (rule: {rule.name})"
            )

        elif rule.action_type == "add_tag":
            if rule.action_tag_id is None:
                return None
            tag_result = await self._db.execute(select(Tag).where(Tag.id == rule.action_tag_id))
            tag = tag_result.scalar_one_or_none()
            if tag is None:
                return None
            stmt = (
                pg_insert(ticket_tags)
                .values(ticket_id=ticket.id, tag_id=tag.id)
                .on_conflict_do_nothing()
            )
            await self._db.execute(stmt)
            self._db.add(
                TicketEvent(
                    ticket_id=ticket.id,
                    event_type="escalation_tag_added",
                    payload={"rule": rule.name, "tag": tag.name},
                    occurred_at=now,
                )
            )
            return f"ticket#{ticket.id}: tag '{tag.name}' added (rule: {rule.name})"

        elif rule.action_type in ("notify_admins", "notify_senior_agents"):
            mention_ids = await self._get_notify_user_ids(rule.action_type)
            if not mention_ids:
                return None
            await self._add_note(rule, ticket, state, mention_ids, now)
            return (
                f"ticket#{ticket.id}: notified "
                f"{'admins' if rule.action_type == 'notify_admins' else 'senior agents'} "
                f"(rule: {rule.name})"
            )

        return None

    async def _add_note(
        self,
        rule: EscalationRule,
        ticket: Ticket,
        state: TicketState,
        mention_ids: list[int],
        now: datetime,
    ) -> None:
        """A new note for this state (the note of an earlier state stays where it
        is), and a mention in the bell for everyone it warns."""
        note = TicketMessage(
            ticket_id=ticket.id,
            direction="outbound",
            author_name=ESCALATION_AUTHOR,
            body=(
                f"🚨 Escalação automática — regra: **{rule.name}**\n"
                f"{self._state_description(rule, ticket, state)}"
            ),
            is_internal=True,
            author_user_id=None,
            mentioned_user_ids=mention_ids,
            escalation_rule_id=rule.id,
            created_at=now,
        )
        self._db.add(note)
        await self._db.flush()
        for user_id in mention_ids:
            self._db.add(
                Notification(
                    user_id=user_id,
                    type="mention",
                    ticket_id=ticket.id,
                    message_id=note.id,
                    actor_name=ESCALATION_AUTHOR,
                    ticket_subject=ticket.subject,
                    ticket_external_id=ticket.external_id,
                )
            )
        self._db.add(
            TicketEvent(
                ticket_id=ticket.id,
                event_type="escalation_notified",
                payload={"rule": rule.name, "action": rule.action_type},
                occurred_at=now,
            )
        )

    @staticmethod
    def _state_description(rule: EscalationRule, ticket: Ticket, state: TicketState) -> str:
        zone = ZoneInfo(settings.scheduler_timezone)

        def local(moment: datetime) -> str:
            return moment.astimezone(zone).strftime(_NOTE_TIME_FORMAT)

        if rule.trigger_type == "sla_breach":
            return f"SLA venceu em {local(state.since)}."
        if rule.trigger_type == "sla_at_risk" and ticket.sla_due_at is not None:
            return f"SLA vence em {local(ticket.sla_due_at)}."
        if rule.trigger_type == "unassigned_time":
            return f"Sem responsável desde {local(state.since)}."
        return f"Sem atualização desde {local(state.since)}."

    async def _get_notify_user_ids(self, action_type: str) -> list[int]:
        if action_type == "notify_admins":
            result = await self._db.execute(
                select(User.id).where(User.role == "admin", User.is_active.is_(True))
            )
        else:
            result = await self._db.execute(
                select(User.id).where(
                    User.is_senior.is_(True),
                    User.is_active.is_(True),
                )
            )
        return list(result.scalars().all())

    async def _log_escalation(
        self, rule: EscalationRule, ticket_id: int, state: TicketState, now: datetime
    ) -> None:
        self._db.add(
            TicketEscalation(
                ticket_id=ticket_id,
                rule_id=rule.id,
                rule_name=rule.name,
                triggered_at=now,
                state_key=state.key,
            )
        )
        await self._db.flush()
