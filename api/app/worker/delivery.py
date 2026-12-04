"""Outbox delivery: the aegis-worker side of ADR-014.

Each round claims due events with ``FOR UPDATE SKIP LOCKED`` and a lease, sends
them outside any transaction, and records every attempt. Several workers can
run at once without delivering the same event twice in parallel; delivery is
at least once (a worker that dies mid-request leaves the lease to expire).

Events of one ticket go out in id order: an event is only claimed when no
earlier event of the same ticket is still pending. While a ticket's head event
is being retried, the ones behind it wait; once it is delivered or given up,
the next one moves.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.outbox import OutboxDelivery, OutboxEvent, OutboxStatus
from app.models.ticket_attachment import TicketAttachment
from app.services.attachment_service import AttachmentService
from app.services.webhook_service import (
    DeliveryResult,
    WebhookDestination,
    build_webhook_request,
    send_webhook,
)

logger = logging.getLogger(__name__)

# Wait before attempt 2, 3, … ; after the last entry, every hour.
RETRY_DELAYS: tuple[timedelta, ...] = (
    timedelta(seconds=30),
    timedelta(minutes=2),
    timedelta(minutes=10),
    timedelta(minutes=30),
    timedelta(hours=1),
)
# An event still undelivered this long after it was written is given up.
MAX_EVENT_AGE = timedelta(hours=24)
# Client errors worth retrying; any other 4xx means the request itself is wrong.
RETRYABLE_CLIENT_ERRORS = frozenset({408, 425, 429})

DEFAULT_BATCH_SIZE = 20
# Longer than the webhook timeout, so a live worker never loses its lease.
DEFAULT_LEASE_SECONDS = 60
DEFAULT_POLL_INTERVAL_SECONDS = 2.0
_ERROR_BACKOFF_SECONDS = 5.0
_MAX_ERROR_CHARS = 1000

_CLAIM_SQL = text(
    """
    WITH candidates AS (
        SELECT o.id
        FROM outbox_events o
        WHERE o.status = 'pending'
          AND o.next_attempt_at <= now()
          AND (o.locked_until IS NULL OR o.locked_until < now())
          AND NOT EXISTS (
              SELECT 1
              FROM outbox_events earlier
              WHERE earlier.ticket_id = o.ticket_id
                AND earlier.status = 'pending'
                AND earlier.id < o.id
          )
        ORDER BY o.id
        LIMIT :batch_size
        FOR UPDATE OF o SKIP LOCKED
    )
    UPDATE outbox_events o
    SET locked_until = now() + make_interval(secs => :lease_seconds),
        attempts = o.attempts + 1
    FROM candidates c, sources s
    WHERE o.id = c.id
      AND s.id = o.source_id
    RETURNING o.id, o.ticket_id, o.event_type, o.payload, o.attempts, o.created_at,
              s.webhook_url, s.webhook_secret, s.webhook_url_internal
    """
)


class PermanentDeliveryError(Exception):
    """The event can never be delivered as it is: give up now, with this reason."""


@dataclass(frozen=True)
class ClaimedEvent:
    id: int
    ticket_id: int | None
    event_type: str
    payload: dict[str, Any]
    attempt: int
    created_at: datetime
    webhook_url: str | None
    webhook_secret: str | None
    webhook_url_internal: str | None


@dataclass(frozen=True)
class Outcome:
    result: DeliveryResult
    permanent_reason: str | None = None


def retry_delay(attempt: int) -> timedelta:
    """Wait after failed attempt number ``attempt`` (1-based)."""
    index = min(attempt, len(RETRY_DELAYS)) - 1
    return RETRY_DELAYS[index]


def is_retryable_status(status_code: int | None) -> bool:
    if status_code is None:
        return True
    if 400 <= status_code < 500:
        return status_code in RETRYABLE_CLIENT_ERRORS
    return True


class OutboxDeliverer:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        http_client: httpx.AsyncClient,
        *,
        batch_size: int = DEFAULT_BATCH_SIZE,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
    ) -> None:
        self._session_factory = session_factory
        self._http = http_client
        self._batch_size = batch_size
        self._lease_seconds = lease_seconds

    async def run_once(self) -> int:
        """Claim and deliver one batch. Returns how many events were attempted."""
        claimed = await self._claim()
        if not claimed:
            return 0
        results = await asyncio.gather(
            *(self._deliver_and_record(event) for event in claimed), return_exceptions=True
        )
        for event, outcome in zip(claimed, results, strict=True):
            # The lease runs out and the event is claimed again later.
            if isinstance(outcome, BaseException):
                logger.error(
                    "outbox: could not process #%d %s",
                    event.id,
                    event.event_type,
                    exc_info=outcome,
                )
        return len(claimed)

    async def run_forever(
        self, stop: asyncio.Event, poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS
    ) -> None:
        while not stop.is_set():
            try:
                attempted = await self.run_once()
            except Exception:
                logger.exception("outbox: delivery round failed")
                await wait_or_stop(stop, _ERROR_BACKOFF_SECONDS)
                continue
            # A full batch means there may be more due right now.
            if attempted < self._batch_size:
                await wait_or_stop(stop, poll_interval)

    async def _claim(self) -> list[ClaimedEvent]:
        async with self._session_factory() as session:
            result = await session.execute(
                _CLAIM_SQL,
                {"batch_size": self._batch_size, "lease_seconds": self._lease_seconds},
            )
            rows = result.mappings().all()
            await session.commit()
        return [
            ClaimedEvent(
                id=row["id"],
                ticket_id=row["ticket_id"],
                event_type=row["event_type"],
                payload=row["payload"],
                attempt=row["attempts"],
                created_at=row["created_at"],
                webhook_url=row["webhook_url"],
                webhook_secret=row["webhook_secret"],
                webhook_url_internal=row["webhook_url_internal"],
            )
            for row in rows
        ]

    async def _deliver_and_record(self, event: ClaimedEvent) -> None:
        outcome = await self._deliver(event)
        await self._record(event, outcome)

    async def _deliver(self, event: ClaimedEvent) -> Outcome:
        if not event.webhook_url:
            return _permanent("source has no webhook_url")
        try:
            payload = await self._expand_payload(event)
        except PermanentDeliveryError as exc:
            return _permanent(str(exc))

        request = build_webhook_request(
            WebhookDestination(
                url=event.webhook_url,
                secret=event.webhook_secret,
                url_internal=event.webhook_url_internal,
            ),
            event.event_type,
            payload,
            delivery_id=event.id,
        )
        result = await send_webhook(self._http, request)
        if result.ok or is_retryable_status(result.status_code):
            return Outcome(result=result)
        return Outcome(result=result, permanent_reason=f"rejected: {result.error}")

    async def _expand_payload(self, event: ClaimedEvent) -> dict[str, Any]:
        """Turns references stored in the outbox into what the receiver expects.

        agent_reply stores attachment ids; the bytes are read here, so a large
        file is not copied into the outbox row.
        """
        payload = dict(event.payload)
        attachment_ids: Sequence[int] | None = payload.pop("attachment_ids", None)
        if attachment_ids is None:
            return payload
        payload["attachments"] = await self._load_attachments(attachment_ids)
        return payload

    async def _load_attachments(self, attachment_ids: Sequence[int]) -> list[dict[str, Any]]:
        if not attachment_ids:
            return []
        async with self._session_factory() as session:
            result = await session.execute(
                select(TicketAttachment).where(TicketAttachment.id.in_(attachment_ids))
            )
            attachments = {a.id: a for a in result.scalars()}
            service = AttachmentService(session)

            loaded: list[dict[str, Any]] = []
            for attachment_id in attachment_ids:
                attachment = attachments.get(attachment_id)
                if attachment is None:
                    raise PermanentDeliveryError(f"attachment {attachment_id} no longer exists")
                path = service.resolve_path(attachment)
                try:
                    content = await asyncio.to_thread(path.read_bytes)
                except OSError as exc:
                    raise PermanentDeliveryError(
                        f"attachment {attachment_id} unreadable: {exc}"
                    ) from exc
                loaded.append(
                    {
                        "filename": attachment.original_filename,
                        "content_type": attachment.content_type,
                        "size_bytes": attachment.size_bytes,
                        "data": base64.b64encode(content).decode(),
                    }
                )
        return loaded

    async def _record(self, event: ClaimedEvent, outcome: Outcome) -> None:
        result = outcome.result
        values = _final_values(event, outcome, now=datetime.now(UTC))
        async with self._session_factory() as session:
            session.add(
                OutboxDelivery(
                    outbox_event_id=event.id,
                    attempt=event.attempt,
                    status_code=result.status_code,
                    error=_truncate(result.error),
                    duration_ms=result.duration_ms,
                )
            )
            await session.execute(
                update(OutboxEvent).where(OutboxEvent.id == event.id).values(**values)
            )
            await session.commit()
        _log_outcome(event, values)


def _final_values(event: ClaimedEvent, outcome: Outcome, *, now: datetime) -> dict[str, Any]:
    result = outcome.result
    if result.ok:
        return {
            "status": OutboxStatus.DELIVERED,
            "finished_at": now,
            "locked_until": None,
            "last_error": None,
        }
    if outcome.permanent_reason is not None:
        return _dead(outcome.permanent_reason, now)

    next_attempt_at = now + retry_delay(event.attempt)
    if next_attempt_at - event.created_at > MAX_EVENT_AGE:
        return _dead(
            f"gave up after {event.attempt} attempts in {_hours(MAX_EVENT_AGE)}h: {result.error}",
            now,
        )
    return {
        "next_attempt_at": next_attempt_at,
        "locked_until": None,
        "last_error": _truncate(result.error),
    }


def _dead(reason: str, now: datetime) -> dict[str, Any]:
    return {
        "status": OutboxStatus.DEAD,
        "finished_at": now,
        "locked_until": None,
        "last_error": _truncate(reason),
    }


def _permanent(reason: str) -> Outcome:
    return Outcome(
        result=DeliveryResult(status_code=None, error=reason, duration_ms=0),
        permanent_reason=reason,
    )


def _log_outcome(event: ClaimedEvent, values: dict[str, Any]) -> None:
    status = values.get("status")
    if status == OutboxStatus.DELIVERED:
        logger.info(
            "outbox: delivered #%d %s (ticket %s, attempt %d)",
            event.id,
            event.event_type,
            event.ticket_id,
            event.attempt,
        )
    elif status == OutboxStatus.DEAD:
        logger.error(
            "outbox: gave up #%d %s (ticket %s): %s",
            event.id,
            event.event_type,
            event.ticket_id,
            values["last_error"],
        )
    else:
        logger.warning(
            "outbox: attempt %d of #%d %s failed, retry at %s: %s",
            event.attempt,
            event.id,
            event.event_type,
            values["next_attempt_at"].isoformat(),
            values["last_error"],
        )


def _truncate(message: str | None) -> str | None:
    if message is None:
        return None
    return message[:_MAX_ERROR_CHARS]


def _hours(delta: timedelta) -> int:
    return int(delta.total_seconds() // 3600)


async def wait_or_stop(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)
