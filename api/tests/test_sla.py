"""SLA clocks: the first response clock and the sla_events history (Aegis #1953)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, time, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.business_hours import BusinessHoursConfig
from app.models.canned_response import CannedResponse
from app.models.sla_event import SlaEvent, SlaEventKind
from app.models.sla_policy import SlaPolicy
from app.models.source import Source
from app.models.ticket import Ticket
from app.models.ticket_message import TicketMessage
from app.schemas.source import SourceCreate
from app.services.job_runner import JOBS, RunOutcome, Trigger, run_job
from app.services.sla_service import SlaService
from app.services.source_service import SourceService

INGEST_URL = "/v1/ingest/tickets"


@pytest.fixture
async def sla_config(db_session: AsyncSession) -> None:
    """Round-the-clock business hours in UTC: business hours equal wall-clock hours."""
    db_session.add(
        BusinessHoursConfig(
            id=1,
            work_days=[0, 1, 2, 3, 4, 5, 6],
            work_start=time(0, 0),
            work_end=time(23, 59),
            timezone="UTC",
        )
    )
    db_session.add(SlaPolicy(priority="high", resolution_hours=24, first_response_hours=4))
    db_session.add(SlaPolicy(priority="low", resolution_hours=56))
    await db_session.commit()


@pytest.fixture
async def system_source(admin_client: AsyncClient) -> dict:
    resp = await admin_client.post(
        "/v1/sources", json={"name": "GF", "slug": f"sla-{uuid.uuid4().hex[:8]}"}
    )
    assert resp.status_code == 201
    return resp.json()


async def _ingest(client: AsyncClient, source: dict, priority: str = "high") -> int:
    resp = await client.post(
        INGEST_URL,
        headers={"X-Aegis-Key": source["api_key"]},
        json={
            "external_id": f"SUP-2026-{uuid.uuid4().hex[:6].upper()}",
            "type": "bug",
            "priority": priority,
            "status": "open",
            "subject": "Report is empty",
        },
    )
    assert resp.status_code == 200
    return int(resp.json()["ticket_id"])


async def _ticket(db: AsyncSession, ticket_id: int) -> Ticket:
    db.expire_all()
    ticket = await db.get(Ticket, ticket_id)
    assert ticket is not None
    return ticket


async def _events(db: AsyncSession, ticket_id: int) -> list[SlaEvent]:
    result = await db.execute(
        select(SlaEvent).where(SlaEvent.ticket_id == ticket_id).order_by(SlaEvent.id)
    )
    return list(result.scalars().all())


async def _plain_ticket(db: AsyncSession, **fields: object) -> Ticket:
    source, _, _ = await SourceService(db).create(
        SourceCreate(name="SLA Source", slug=f"sla-{uuid.uuid4().hex[:8]}")
    )
    values: dict[str, object] = {
        "source_id": source.id,
        "external_id": f"SUP-{uuid.uuid4().hex[:8]}",
        "status": "open",
        "priority": "high",
        "subject": "SLA ticket",
    }
    values.update(fields)
    ticket = Ticket(**values)
    db.add(ticket)
    await db.commit()
    await db.refresh(ticket)
    return ticket


# ─── First response clock ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_first_response_deadline_set_at_creation(
    client: AsyncClient, db_session: AsyncSession, sla_config: None, system_source: dict
) -> None:
    ticket = await _ticket(db_session, await _ingest(client, system_source))

    assert ticket.first_response_due_at is not None
    delta = ticket.first_response_due_at - ticket.first_ingested_at
    assert timedelta(hours=3, minutes=55) < delta <= timedelta(hours=4, minutes=5)
    # The resolution clock still waits for in_progress
    assert ticket.sla_started_at is None


@pytest.mark.asyncio
async def test_no_first_response_deadline_without_target(
    client: AsyncClient, db_session: AsyncSession, sla_config: None, system_source: dict
) -> None:
    ticket = await _ticket(db_session, await _ingest(client, system_source, priority="low"))
    assert ticket.first_response_due_at is None


@pytest.mark.asyncio
async def test_alert_source_has_no_first_response_clock(
    client: AsyncClient, admin_client: AsyncClient, db_session: AsyncSession, sla_config: None
) -> None:
    source = await admin_client.post(
        "/v1/sources",
        json={"name": "Monitor", "slug": f"sla-{uuid.uuid4().hex[:8]}", "kind": "alert"},
    )
    ticket = await _ticket(db_session, await _ingest(client, source.json()))
    assert ticket.first_response_due_at is None


@pytest.mark.asyncio
async def test_internal_ticket_has_no_first_response_clock(
    db_session: AsyncSession, sla_config: None
) -> None:
    ticket = await _plain_ticket(db_session, external_id="AEGIS-1796394724")
    source = await db_session.get(Source, ticket.source_id)
    assert source is not None
    await SlaService(db_session).start_first_response_clock(ticket, source, datetime.now(UTC))
    assert ticket.first_response_due_at is None


@pytest.mark.asyncio
async def test_agent_public_reply_records_first_response(
    client: AsyncClient,
    agent_client: AsyncClient,
    db_session: AsyncSession,
    sla_config: None,
    system_source: dict,
) -> None:
    ticket_id = await _ingest(client, system_source)

    # An internal note is not a response
    note = await agent_client.post(
        f"/v1/tickets/{ticket_id}/messages", data={"body": "checking", "is_internal": "true"}
    )
    assert note.status_code in (200, 201)
    assert (await _ticket(db_session, ticket_id)).first_response_at is None

    reply = await agent_client.post(f"/v1/tickets/{ticket_id}/messages", data={"body": "On it"})
    assert reply.status_code in (200, 201)
    ticket = await _ticket(db_session, ticket_id)
    assert ticket.first_response_at is not None
    first = ticket.first_response_at

    events = await _events(db_session, ticket_id)
    assert [e.kind for e in events] == [SlaEventKind.FIRST_RESPONSE]
    assert events[0].due_at == ticket.first_response_due_at
    assert events[0].payload == {"met": True}

    # A later reply changes nothing
    await agent_client.post(f"/v1/tickets/{ticket_id}/messages", data={"body": "Still on it"})
    ticket = await _ticket(db_session, ticket_id)
    assert ticket.first_response_at == first
    assert len(await _events(db_session, ticket_id)) == 1

    detail = await agent_client.get(f"/v1/tickets/{ticket_id}")
    assert detail.json()["first_response_at"] is not None
    assert detail.json()["first_response_due_at"] is not None


@pytest.mark.asyncio
async def test_late_first_response_records_breach(
    db_session: AsyncSession, sla_config: None
) -> None:
    due = datetime.now(UTC) - timedelta(hours=1)
    ticket = await _plain_ticket(db_session, first_response_due_at=due)

    await SlaService(db_session).record_first_response(ticket, datetime.now(UTC))
    await db_session.commit()

    kinds = [e.kind for e in await _events(db_session, ticket.id)]
    assert kinds == [SlaEventKind.FIRST_RESPONSE_BREACHED, SlaEventKind.FIRST_RESPONSE]
    first_response = (await _events(db_session, ticket.id))[1]
    assert first_response.payload == {"met": False}


@pytest.mark.asyncio
async def test_canned_reply_counts_as_first_response(
    admin_client: AsyncClient, admin_user: dict, db_session: AsyncSession, sla_config: None
) -> None:
    ticket = await _plain_ticket(db_session)
    canned = CannedResponse(title="Ack", body="We are looking into it.")
    db_session.add(canned)
    await db_session.commit()

    resp = await admin_client.post(
        "/v1/canned-responses/apply",
        json={"ticket_id": ticket.id, "canned_response_id": canned.id},
    )
    assert resp.status_code == 200

    assert (await _ticket(db_session, ticket.id)).first_response_at is not None
    message = (
        await db_session.execute(select(TicketMessage).where(TicketMessage.ticket_id == ticket.id))
    ).scalar_one()
    assert message.author_user_id == admin_user["id"]


# ─── Resolution clock events ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_status_lifecycle_records_events(db_session: AsyncSession, sla_config: None) -> None:
    ticket = await _plain_ticket(db_session)
    sla = SlaService(db_session)
    start = datetime.now(UTC)

    await sla.on_status_changed(ticket, "open", "in_progress", start)
    await sla.on_status_changed(
        ticket, "in_progress", "pending_closure", start + timedelta(hours=1)
    )
    await sla.on_status_changed(
        ticket, "pending_closure", "in_progress", start + timedelta(hours=3)
    )
    await sla.on_status_changed(ticket, "in_progress", "resolved", start + timedelta(hours=4))
    await db_session.commit()

    events = await _events(db_session, ticket.id)
    assert [e.kind for e in events] == [
        SlaEventKind.STARTED,
        SlaEventKind.PAUSED,
        SlaEventKind.RESUMED,
        SlaEventKind.STOPPED,
    ]
    assert events[0].payload == {"priority": "high", "resolution_hours": 24}
    # Resuming pushes the deadline by the time spent paused
    assert events[2].due_at is not None and events[0].due_at is not None
    assert events[2].due_at > events[0].due_at
    assert events[3].payload == {"status": "resolved", "met": True}
    assert ticket.sla_paused_seconds == 2 * 3600


@pytest.mark.asyncio
async def test_late_resolution_is_not_met_and_records_breach(
    db_session: AsyncSession, sla_config: None
) -> None:
    ticket = await _plain_ticket(db_session)
    sla = SlaService(db_session)
    start = datetime.now(UTC) - timedelta(hours=30)

    await sla.on_status_changed(ticket, "open", "in_progress", start)
    await sla.on_status_changed(ticket, "in_progress", "resolved", datetime.now(UTC))
    await db_session.commit()

    events = await _events(db_session, ticket.id)
    kinds = [e.kind for e in events]
    assert SlaEventKind.BREACHED in kinds
    stopped = next(e for e in events if e.kind == SlaEventKind.STOPPED)
    assert stopped.payload == {"status": "resolved", "met": False}
    breached = next(e for e in events if e.kind == SlaEventKind.BREACHED)
    assert breached.occurred_at == ticket.sla_due_at


@pytest.mark.asyncio
async def test_closed_while_paused_before_deadline_is_met(
    db_session: AsyncSession, sla_config: None
) -> None:
    ticket = await _plain_ticket(db_session)
    sla = SlaService(db_session)
    start = datetime.now(UTC) - timedelta(hours=40)

    await sla.on_status_changed(ticket, "open", "in_progress", start)
    # Waiting on the client from hour 2: the clock stopped well before the 24h deadline
    await sla.on_status_changed(
        ticket, "in_progress", "pending_closure", start + timedelta(hours=2)
    )
    await sla.on_status_changed(ticket, "pending_closure", "closed", datetime.now(UTC))
    await db_session.commit()

    stopped = (await _events(db_session, ticket.id))[-1]
    assert stopped.kind == SlaEventKind.STOPPED
    assert stopped.payload == {"status": "closed", "met": True}


@pytest.mark.asyncio
async def test_override_records_event(
    admin_client: AsyncClient, db_session: AsyncSession, sla_config: None
) -> None:
    old_due = datetime.now(UTC) + timedelta(hours=5)
    ticket = await _plain_ticket(db_session, sla_due_at=old_due)
    new_due = datetime.now(UTC) + timedelta(days=3)

    resp = await admin_client.patch(
        f"/v1/tickets/{ticket.id}/sla",
        json={"due_at": new_due.isoformat(), "reason": "Waiting on a supplier"},
    )
    assert resp.status_code == 200

    (event,) = await _events(db_session, ticket.id)
    assert event.kind == SlaEventKind.DUE_OVERRIDDEN
    assert event.due_at == new_due
    assert event.payload is not None
    assert event.payload["reason"] == "Waiting on a supplier"
    assert event.payload["previous_due_at"] == old_due.isoformat()


# ─── Breach detection (aegis-worker job) ─────────────────────────────────────


@pytest.mark.asyncio
async def test_breach_job_records_each_deadline_once(
    db_session: AsyncSession, sla_config: None
) -> None:
    now = datetime.now(UTC)
    overdue = await _plain_ticket(
        db_session, status="in_progress", sla_due_at=now - timedelta(hours=2)
    )
    paused = await _plain_ticket(
        db_session,
        status="pending_closure",
        sla_due_at=now - timedelta(hours=2),
        sla_paused_since=now - timedelta(hours=3),
    )
    resolved = await _plain_ticket(
        db_session, status="resolved", sla_due_at=now - timedelta(hours=2)
    )
    on_time = await _plain_ticket(
        db_session, status="in_progress", sla_due_at=now + timedelta(hours=2)
    )
    no_reply = await _plain_ticket(db_session, first_response_due_at=now - timedelta(minutes=10))
    replied = await _plain_ticket(
        db_session,
        first_response_due_at=now - timedelta(minutes=10),
        first_response_at=now - timedelta(minutes=30),
    )

    first = await SlaService(db_session).detect_breaches(now)
    await db_session.commit()
    second = await SlaService(db_session).detect_breaches(now + timedelta(minutes=5))
    await db_session.commit()

    assert first == {"breached": 1, "first_response_breached": 1}
    assert second == {"breached": 0, "first_response_breached": 0}

    (breach,) = await _events(db_session, overdue.id)
    assert breach.kind == SlaEventKind.BREACHED
    assert breach.occurred_at == overdue.sla_due_at
    assert breach.payload == {"detected_at": now.isoformat()}
    (frt_breach,) = await _events(db_session, no_reply.id)
    assert frt_breach.kind == SlaEventKind.FIRST_RESPONSE_BREACHED
    for quiet in (paused, resolved, on_time, replied):
        assert await _events(db_session, quiet.id) == []


@pytest.mark.asyncio
async def test_new_deadline_after_resume_can_breach_again(
    db_session: AsyncSession, sla_config: None
) -> None:
    now = datetime.now(UTC)
    ticket = await _plain_ticket(
        db_session, status="in_progress", sla_due_at=now - timedelta(hours=5)
    )
    await SlaService(db_session).detect_breaches(now)
    await db_session.commit()

    ticket.sla_due_at = now - timedelta(hours=1)
    await db_session.commit()
    await SlaService(db_session).detect_breaches(now)
    await db_session.commit()

    kinds = [e.kind for e in await _events(db_session, ticket.id)]
    assert kinds == [SlaEventKind.BREACHED, SlaEventKind.BREACHED]


@pytest.mark.asyncio
async def test_breach_job_runs_in_the_worker(db_session: AsyncSession, sla_config: None) -> None:
    ticket = await _plain_ticket(
        db_session, status="in_progress", sla_due_at=datetime.now(UTC) - timedelta(hours=1)
    )
    result = await run_job(db_session, JOBS["sla_breach"], trigger=Trigger.CLI)
    assert result.outcome == RunOutcome.SUCCESS
    assert result.result == {"breached": 1, "first_response_breached": 0}
    assert [e.kind for e in await _events(db_session, ticket.id)] == [SlaEventKind.BREACHED]


# ─── Policy API ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_policy_first_response_target_kept_when_omitted(
    admin_client: AsyncClient, sla_config: None
) -> None:
    resp = await admin_client.patch("/v1/settings/sla/policies/high", json={"resolution_hours": 20})
    assert resp.status_code == 200
    assert resp.json() == {"priority": "high", "resolution_hours": 20, "first_response_hours": 4}

    resp = await admin_client.patch(
        "/v1/settings/sla/policies/high",
        json={"resolution_hours": 20, "first_response_hours": None},
    )
    assert resp.json()["first_response_hours"] is None
