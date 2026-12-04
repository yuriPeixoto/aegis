from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import and_, exists, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.business_hours import BusinessHoursConfig
from app.models.holiday import SlaHoliday
from app.models.sla_event import BREACH_UNIQUE_WHERE, SlaEvent, SlaEventKind
from app.models.sla_policy import SlaPolicy
from app.models.source import Source
from app.models.ticket import Ticket
from app.services.business_hours_service import BusinessHoursService

logger = logging.getLogger(__name__)

_PAUSED_STATUSES = frozenset({"pending_closure"})
_TERMINAL = frozenset({"resolved", "closed", "cancelled"})
# Not running any clock: terminal, or folded into another ticket
_INACTIVE = _TERMINAL | {"merged"}


class SlaService:
    """The SLA clocks of a ticket: resolution (start, pause, resume, stop) and first
    response. Mutates the ticket and adds sla_events rows; never commits."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._bh = BusinessHoursService()

    async def on_status_changed(
        self,
        ticket: Ticket,
        old_status: str,
        new_status: str,
        changed_at: datetime,  # UTC
    ) -> None:
        """
        Called by every code path that changes a ticket's status, before committing.
        Mutates `ticket` in place.
        """
        if new_status == "in_progress":
            if old_status in _PAUSED_STATUSES:
                await self._resume(ticket, changed_at)
            elif ticket.sla_started_at is None:
                await self._start(ticket, changed_at)

        elif new_status in _PAUSED_STATUSES:
            if ticket.sla_started_at is not None:
                self._pause(ticket, changed_at)

        elif new_status in _TERMINAL:
            await self._finalize(ticket, new_status, changed_at)

    async def start_clock(self, ticket: Ticket, now: datetime) -> None:
        """Start the SLA clock now, regardless of status — alert sources start it at
        creation (an urgent alert must not sit in "open" without a deadline).
        A no-op when the clock already started; a later move to in_progress then
        leaves it alone too (see on_status_changed)."""
        if ticket.sla_started_at is not None:
            return
        await self._start(ticket, now)

    async def start_first_response_clock(
        self, ticket: Ticket, source: Source, now: datetime
    ) -> None:
        """Set the deadline for the team's first public reply, at creation. Only client
        tickets of a system source: alerts have no one to reply to, and internal
        tickets are the team's own. No target in the priority's policy: no clock."""
        if source.is_alert or ticket.is_internal or ticket.first_response_due_at is not None:
            return
        policy = await self._get_policy(ticket.priority)
        if policy is None or policy.first_response_hours is None:
            return
        config = await self._get_config()
        if config is None:
            return
        holidays = await self._get_holidays()
        ticket.first_response_due_at = self._bh.add_business_hours(
            now, policy.first_response_hours, config, holidays
        )

    async def record_first_response(self, ticket: Ticket, at: datetime) -> None:
        """The team's first public reply on this ticket (an agent's, not an automatic
        message). Later replies change nothing."""
        if ticket.first_response_at is not None:
            return
        ticket.first_response_at = at
        due = ticket.first_response_due_at
        self._add_event(
            ticket,
            SlaEventKind.FIRST_RESPONSE,
            at,
            due,
            {"met": at <= due} if due is not None else None,
        )
        if due is not None and at > due:
            await self.record_breach(ticket.id, SlaEventKind.FIRST_RESPONSE_BREACHED, due, at)

    async def override_due_at(
        self,
        ticket: Ticket,
        new_due_at: datetime,  # UTC
        changed_by: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Directly set sla_due_at (admin/manager override)."""
        previous = ticket.sla_due_at
        ticket.sla_due_at = new_due_at
        payload: dict[str, Any] = {"previous_due_at": previous.isoformat() if previous else None}
        if changed_by:
            payload["changed_by"] = changed_by
        if reason:
            payload["reason"] = reason
        self._add_event(ticket, SlaEventKind.DUE_OVERRIDDEN, datetime.now(UTC), new_due_at, payload)

    def stop_for_merge(self, ticket: Ticket, now: datetime) -> None:
        """A merged ticket's clock ends with it (#1287): the work goes on in the target.
        Clears the deadline so it never counts as overdue."""
        if ticket.sla_started_at is not None:
            self._add_event(
                ticket, SlaEventKind.STOPPED, now, ticket.sla_due_at, {"status": "merged"}
            )
        ticket.sla_due_at = None
        ticket.sla_started_at = None
        ticket.sla_paused_since = None

    async def record_breach(
        self, ticket_id: int, kind: SlaEventKind, due_at: datetime, detected_at: datetime
    ) -> bool:
        """Record that a deadline passed, once per ticket, clock and deadline (the job
        and a late finish may both notice it). Returns whether this call recorded it."""
        stmt = (
            pg_insert(SlaEvent)
            .values(
                ticket_id=ticket_id,
                kind=kind.value,
                occurred_at=due_at,
                due_at=due_at,
                payload={"detected_at": detected_at.isoformat()},
            )
            .on_conflict_do_nothing(
                index_elements=["ticket_id", "kind", "due_at"],
                index_where=text(BREACH_UNIQUE_WHERE),
            )
            .returning(SlaEvent.id)
        )
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def detect_breaches(self, now: datetime) -> dict[str, int]:
        """Record every deadline that has passed on an active ticket and has no breach
        event yet: the resolution clock (not while paused) and the first response
        clock (no reply yet). Run by the aegis-worker; never commits."""
        breached = await self._db.execute(
            select(Ticket.id, Ticket.sla_due_at).where(
                Ticket.sla_due_at.is_not(None),
                Ticket.sla_due_at <= now,
                Ticket.sla_paused_since.is_(None),
                Ticket.status.not_in(_INACTIVE),
                ~self._breach_recorded(SlaEventKind.BREACHED, Ticket.sla_due_at),
            )
        )
        first_response_breached = await self._db.execute(
            select(Ticket.id, Ticket.first_response_due_at).where(
                Ticket.first_response_due_at.is_not(None),
                Ticket.first_response_due_at <= now,
                Ticket.first_response_at.is_(None),
                Ticket.status.not_in(_INACTIVE),
                ~self._breach_recorded(
                    SlaEventKind.FIRST_RESPONSE_BREACHED, Ticket.first_response_due_at
                ),
            )
        )
        counts = {"breached": 0, "first_response_breached": 0}
        for kind, rows in (
            (SlaEventKind.BREACHED, breached.all()),
            (SlaEventKind.FIRST_RESPONSE_BREACHED, first_response_breached.all()),
        ):
            for ticket_id, due_at in rows:
                # The WHERE clause guarantees a deadline
                assert due_at is not None
                if await self.record_breach(ticket_id, kind, due_at, now):
                    counts[kind.value] += 1
        return counts

    @staticmethod
    def _breach_recorded(kind: SlaEventKind, due_column: Any) -> Any:
        return exists().where(
            and_(
                SlaEvent.ticket_id == Ticket.id,
                SlaEvent.kind == kind.value,
                SlaEvent.due_at == due_column,
            )
        )

    async def infer_priority_for_deadline(self, due_at: datetime) -> str | None:
        """
        Return the appropriate priority string based on how many business
        hours remain until due_at.  Uses the configured SLA policies as
        thresholds (sorted ascending by resolution_hours).
        """
        config = await self._get_config()
        if config is None:
            return None
        holidays = await self._get_holidays()
        now = datetime.now(UTC)
        remaining = self._bh.remaining_business_hours(now, due_at, config, holidays)

        result = await self._db.execute(
            select(SlaPolicy).order_by(SlaPolicy.resolution_hours.asc())
        )
        policies = list(result.scalars().all())
        if not policies:
            return None

        for policy in policies:
            if remaining <= policy.resolution_hours:
                return policy.priority

        # More hours remaining than any policy ceiling → lowest priority
        return policies[-1].priority

    # ── private ───────────────────────────────────────────────────────────────

    def _add_event(
        self,
        ticket: Ticket,
        kind: SlaEventKind,
        occurred_at: datetime,
        due_at: datetime | None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        # Through the relationship, not ticket_id: a ticket being created has no id
        # until the flush, and the event then rides along with it.
        self._db.add(
            SlaEvent(
                ticket=ticket,
                kind=kind.value,
                occurred_at=occurred_at,
                due_at=due_at,
                payload=payload,
            )
        )

    async def _start(self, ticket: Ticket, now: datetime) -> None:
        config = await self._get_config()
        policy = await self._get_policy(ticket.priority)
        if config is None or policy is None:
            logger.warning(
                "sla: no config/policy for ticket %s (priority=%s) — SLA not started",
                ticket.id,
                ticket.priority,
            )
            return

        ticket.sla_started_at = now
        ticket.sla_paused_seconds = 0
        ticket.sla_paused_since = None

        holidays = await self._get_holidays()
        ticket.sla_due_at = self._bh.add_business_hours(
            now, policy.resolution_hours, config, holidays
        )
        self._add_event(
            ticket,
            SlaEventKind.STARTED,
            now,
            ticket.sla_due_at,
            {"priority": ticket.priority, "resolution_hours": policy.resolution_hours},
        )
        logger.info(
            "sla: started for ticket %s — due at %s (%dh business)",
            ticket.id,
            ticket.sla_due_at,
            policy.resolution_hours,
        )

    def _pause(self, ticket: Ticket, now: datetime) -> None:
        if ticket.sla_paused_since is not None:
            return
        ticket.sla_paused_since = now
        self._add_event(ticket, SlaEventKind.PAUSED, now, ticket.sla_due_at)

    def _accumulate_pause(self, ticket: Ticket, now: datetime) -> datetime | None:
        """Close the current pause, if any; returns when it began."""
        paused_since = ticket.sla_paused_since
        if paused_since is None:
            return None
        elapsed_secs = int((now - paused_since).total_seconds())
        ticket.sla_paused_seconds = (ticket.sla_paused_seconds or 0) + elapsed_secs
        ticket.sla_paused_since = None
        return paused_since

    async def _resume(self, ticket: Ticket, now: datetime) -> None:
        paused_since = self._accumulate_pause(ticket, now)
        if paused_since is None:
            return
        if ticket.sla_due_at is not None:
            config = await self._get_config()
            holidays = await self._get_holidays()
            if config is not None:
                # Recompute due_at: how many business hours were left when paused?
                remaining_bh = self._bh.remaining_business_hours(
                    paused_since, ticket.sla_due_at, config, holidays
                )
                ticket.sla_due_at = self._bh.add_business_hours(
                    now, max(remaining_bh, 0.0), config, holidays
                )
        self._add_event(ticket, SlaEventKind.RESUMED, now, ticket.sla_due_at)

    async def _finalize(self, ticket: Ticket, new_status: str, now: datetime) -> None:
        # A ticket closed while waiting on the client: that wait still counts as
        # paused, so the clock really stopped when the pause began.
        paused_since = self._accumulate_pause(ticket, now)
        ticket.resolved_at = now
        if ticket.sla_started_at is None:
            return
        due = ticket.sla_due_at
        clock_end = paused_since or now
        met = due is None or clock_end <= due
        self._add_event(ticket, SlaEventKind.STOPPED, now, due, {"status": new_status, "met": met})
        if not met and due is not None and ticket.id is not None:
            await self.record_breach(ticket.id, SlaEventKind.BREACHED, due, now)

    async def _get_config(self) -> BusinessHoursConfig | None:
        result = await self._db.execute(
            select(BusinessHoursConfig).where(BusinessHoursConfig.id == 1)
        )
        return result.scalar_one_or_none()

    async def _get_policy(self, priority: str | None) -> SlaPolicy | None:
        if not priority:
            return None
        result = await self._db.execute(
            select(SlaPolicy).where(SlaPolicy.priority == priority.lower())
        )
        return result.scalar_one_or_none()

    async def _get_holidays(self) -> list[date]:
        result = await self._db.execute(select(SlaHoliday.date))
        return list(result.scalars().all())
