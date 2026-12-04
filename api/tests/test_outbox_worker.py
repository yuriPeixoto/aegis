"""aegis-worker delivery of the outbox (ADR-014)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.models.outbox import OutboxDelivery, OutboxEvent
from app.models.source import Source
from app.services.attachment_service import AttachmentService
from app.worker.delivery import MAX_EVENT_AGE, OutboxDeliverer, retry_delay

Handler = Callable[[httpx.Request], httpx.Response]


class Destination:
    """A fake source system: answers with whatever ``respond`` says and keeps
    every request it got."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.respond: Handler = lambda request: httpx.Response(200)

    def go_down(self) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Connection refused", request=request)

        self.respond = refuse

    def answer(self, status_code: int) -> None:
        self.respond = lambda request: httpx.Response(status_code, text="nope")

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._handle))


@pytest.fixture
def destination() -> Destination:
    return Destination()


@pytest.fixture
async def deliverer(
    session_factory: async_sessionmaker[AsyncSession], destination: Destination
) -> OutboxDeliverer:
    async with destination.client() as http_client:
        yield OutboxDeliverer(session_factory, http_client)


async def queue(
    db: AsyncSession, ticket: dict, event_type: str = "status_changed", **payload: object
) -> int:
    event = OutboxEvent(
        source_id=ticket["source_id"],
        ticket_id=ticket["ticket_id"],
        event_type=event_type,
        payload={"external_id": ticket["external_id"], **payload},
    )
    db.add(event)
    await db.commit()
    return event.id


async def load(db: AsyncSession, event_id: int) -> OutboxEvent:
    db.expire_all()
    event = await db.get(OutboxEvent, event_id)
    assert event is not None
    return event


async def deliveries(db: AsyncSession, event_id: int) -> list[OutboxDelivery]:
    result = await db.execute(
        select(OutboxDelivery)
        .where(OutboxDelivery.outbox_event_id == event_id)
        .order_by(OutboxDelivery.attempt)
    )
    return list(result.scalars().all())


async def make_all_due(db: AsyncSession) -> None:
    await db.execute(update(OutboxEvent).values(next_attempt_at=datetime.now(UTC)))
    await db.commit()


@pytest.mark.asyncio
async def test_webhook_to_a_down_destination_is_delivered_when_it_comes_back(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
    source_with_webhook: dict,
) -> None:
    event_id = await queue(db_session, ingested_ticket, status="in_progress", changed_by="Ana")

    destination.go_down()
    assert await deliverer.run_once() == 1

    event = await load(db_session, event_id)
    assert event.status == "pending"
    assert event.attempts == 1
    assert "ConnectError" in (event.last_error or "")
    assert event.next_attempt_at > datetime.now(UTC) + retry_delay(1) - timedelta(seconds=5)

    # Not due yet: nothing is sent before the backoff has passed.
    assert await deliverer.run_once() == 0

    destination.respond = lambda request: httpx.Response(200)
    await make_all_due(db_session)
    assert await deliverer.run_once() == 1

    event = await load(db_session, event_id)
    assert event.status == "delivered"
    assert event.attempts == 2
    assert event.finished_at is not None
    assert event.last_error is None

    attempts = await deliveries(db_session, event_id)
    assert [(a.attempt, a.status_code) for a in attempts] == [(1, None), (2, 200)]
    assert "ConnectError" in (attempts[0].error or "")

    request = destination.requests[-1]
    body = request.content
    assert json.loads(body) == {
        "event": "status_changed",
        "external_id": ingested_ticket["external_id"],
        "status": "in_progress",
        "changed_by": "Ana",
    }
    expected = hmac.new(
        source_with_webhook["webhook_secret"].encode(), body, hashlib.sha256
    ).hexdigest()
    assert request.headers["X-Aegis-Signature"] == f"sha256={expected}"
    assert request.headers["X-Aegis-Delivery"] == str(event_id)
    assert request.headers["X-Aegis-Event"] == "status_changed"
    assert str(request.url) == "http://gf.test/api/aegis/webhook"


@pytest.mark.asyncio
async def test_events_of_one_ticket_wait_for_the_earlier_one(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
) -> None:
    first = await queue(db_session, ingested_ticket, status="in_progress")
    second = await queue(db_session, ingested_ticket, status="resolved")

    destination.answer(503)
    assert await deliverer.run_once() == 1  # only the head of the ticket
    assert (await load(db_session, second)).attempts == 0

    destination.respond = lambda request: httpx.Response(200)
    await make_all_due(db_session)
    assert await deliverer.run_once() == 1
    assert (await load(db_session, first)).status == "delivered"
    assert (await load(db_session, second)).status == "pending"

    assert await deliverer.run_once() == 1
    assert (await load(db_session, second)).status == "delivered"
    sent = [json.loads(r.content)["status"] for r in destination.requests]
    assert sent == ["in_progress", "in_progress", "resolved"]


@pytest.mark.asyncio
async def test_a_stuck_ticket_does_not_hold_back_other_tickets(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
) -> None:
    other_ticket = {**ingested_ticket, "ticket_id": None, "external_id": "SUP-OTHER"}
    stuck = await queue(db_session, ingested_ticket)
    await queue(db_session, ingested_ticket)
    free = await queue(db_session, other_ticket)

    destination.respond = lambda request: (
        httpx.Response(503) if b"SUP-OTHER" not in request.content else httpx.Response(200)
    )
    assert await deliverer.run_once() == 2

    assert (await load(db_session, stuck)).status == "pending"
    assert (await load(db_session, free)).status == "delivered"


@pytest.mark.asyncio
async def test_client_error_gives_up_at_once_and_unblocks_the_ticket(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
) -> None:
    rejected = await queue(db_session, ingested_ticket)
    following = await queue(db_session, ingested_ticket)

    destination.answer(422)
    await deliverer.run_once()

    event = await load(db_session, rejected)
    assert event.status == "dead"
    assert event.last_error is not None
    assert event.last_error.startswith("rejected: HTTP 422")

    destination.respond = lambda request: httpx.Response(204)
    assert await deliverer.run_once() == 1
    assert (await load(db_session, following)).status == "delivered"


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [408, 429, 500, 502])
async def test_retryable_answers_are_retried(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
    status_code: int,
) -> None:
    event_id = await queue(db_session, ingested_ticket)

    destination.answer(status_code)
    await deliverer.run_once()

    event = await load(db_session, event_id)
    assert event.status == "pending"
    assert event.last_error == f"HTTP {status_code}: nope"


@pytest.mark.asyncio
async def test_gives_up_with_the_reason_after_the_maximum_age(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
) -> None:
    event_id = await queue(db_session, ingested_ticket)
    await db_session.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id == event_id)
        .values(created_at=datetime.now(UTC) - MAX_EVENT_AGE)
    )
    await db_session.commit()

    destination.go_down()
    await deliverer.run_once()

    event = await load(db_session, event_id)
    assert event.status == "dead"
    assert event.last_error is not None
    assert event.last_error.startswith("gave up after 1 attempts in 24h: ConnectError")


@pytest.mark.asyncio
async def test_source_without_webhook_url_at_delivery_time_gives_up(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
) -> None:
    event_id = await queue(db_session, ingested_ticket)
    await db_session.execute(
        update(Source).where(Source.id == ingested_ticket["source_id"]).values(webhook_url=None)
    )
    await db_session.commit()

    await deliverer.run_once()

    event = await load(db_session, event_id)
    assert event.status == "dead"
    assert event.last_error == "source has no webhook_url"
    assert destination.requests == []
    assert [a.error for a in await deliveries(db_session, event_id)] == [
        "source has no webhook_url"
    ]


@pytest.mark.asyncio
async def test_destination_is_read_from_the_source_at_delivery_time(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
) -> None:
    """A URL fixed after the event was queued is used; webhook_url_internal is
    called with the Host of the public URL (hairpin NAT)."""
    await queue(db_session, ingested_ticket)
    await db_session.execute(
        update(Source)
        .where(Source.id == ingested_ticket["source_id"])
        .values(
            webhook_url="https://gf.example.com/api/aegis/webhook",
            webhook_url_internal="http://127.0.0.1/api/aegis/webhook",
        )
    )
    await db_session.commit()

    await deliverer.run_once()

    request = destination.requests[0]
    assert str(request.url) == "http://127.0.0.1/api/aegis/webhook"
    assert request.headers["Host"] == "gf.example.com"


@pytest.mark.asyncio
async def test_rows_locked_by_another_worker_are_skipped(
    db_session: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    deliverer: OutboxDeliverer,
    ingested_ticket: dict,
) -> None:
    other_ticket = {**ingested_ticket, "ticket_id": None}
    locked = await queue(db_session, other_ticket)
    free = await queue(db_session, other_ticket)

    async with session_factory() as other_worker:
        await other_worker.execute(
            text("SELECT id FROM outbox_events WHERE id = :id FOR UPDATE"), {"id": locked}
        )
        assert await deliverer.run_once() == 1
        await other_worker.rollback()

    assert (await load(db_session, locked)).status == "pending"
    assert (await load(db_session, free)).status == "delivered"


@pytest.mark.asyncio
async def test_an_expired_lease_is_claimed_again(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    ingested_ticket: dict,
) -> None:
    """A worker that died mid-delivery leaves the lease behind: once it runs
    out, the event is delivered (at least once)."""
    event_id = await queue(db_session, ingested_ticket)
    await db_session.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id == event_id)
        .values(locked_until=datetime.now(UTC) + timedelta(minutes=1), attempts=1)
    )
    await db_session.commit()
    assert await deliverer.run_once() == 0

    await db_session.execute(
        update(OutboxEvent)
        .where(OutboxEvent.id == event_id)
        .values(locked_until=datetime.now(UTC) - timedelta(seconds=1))
    )
    await db_session.commit()
    assert await deliverer.run_once() == 1

    event = await load(db_session, event_id)
    assert event.status == "delivered"
    assert event.attempts == 2


@pytest.mark.asyncio
async def test_agent_reply_attachments_are_read_at_delivery_time(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    attachment = await AttachmentService(db_session).store_from_bytes(
        ticket_id=ingested_ticket["ticket_id"],
        filename="log.txt",
        content_type="text/plain",
        content=b"stack trace",
    )
    await queue(
        db_session,
        ingested_ticket,
        "agent_reply",
        body="Veja o log",
        agent_name="Ana",
        attachment_ids=[attachment.id],
    )

    await deliverer.run_once()

    sent = json.loads(destination.requests[0].content)
    assert "attachment_ids" not in sent
    assert sent["attachments"] == [
        {
            "filename": "log.txt",
            "content_type": "text/plain",
            "size_bytes": 11,
            "data": base64.b64encode(b"stack trace").decode(),
        }
    ]


@pytest.mark.asyncio
async def test_missing_attachment_file_gives_up_with_the_reason(
    db_session: AsyncSession,
    deliverer: OutboxDeliverer,
    destination: Destination,
    ingested_ticket: dict,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    attachment = await AttachmentService(db_session).store_from_bytes(
        ticket_id=ingested_ticket["ticket_id"],
        filename="log.txt",
        content_type="text/plain",
        content=b"x",
    )
    attachment_id = attachment.id
    (tmp_path / attachment.stored_path).unlink()
    event_id = await queue(
        db_session, ingested_ticket, "agent_reply", attachment_ids=[attachment.id]
    )

    await deliverer.run_once()

    event = await load(db_session, event_id)
    assert event.status == "dead"
    assert (event.last_error or "").startswith(f"attachment {attachment_id} unreadable")
    assert destination.requests == []
