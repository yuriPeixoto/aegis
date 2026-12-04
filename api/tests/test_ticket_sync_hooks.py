from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox import OutboxEvent
from app.models.ticket import Ticket


def unique_external_id() -> str:
    return f"SUP-2026-{uuid.uuid4().hex[:6].upper()}"


async def queued_events(db: AsyncSession, ticket_id: int) -> list[OutboxEvent]:
    result = await db.execute(
        select(OutboxEvent).where(OutboxEvent.ticket_id == ticket_id).order_by(OutboxEvent.id)
    )
    return list(result.scalars().all())


@pytest.mark.asyncio
async def test_update_ticket_status_queues_exactly_once(
    admin_client: AsyncClient,
    db_session: AsyncSession,
    ingested_ticket: dict,
) -> None:
    """Regressão: TicketController::updateStatus() só disparava o webhook granular
    quando a troca vinha da rota manual — todo o resto (addResponse, reopenTicket,
    assignTicket, qualityReview) contava só com o upsert completo. Aqui a garantia
    é uma só, pelo hook — não deve haver evento duplicado."""
    resp = await admin_client.patch(
        f"/v1/tickets/{ingested_ticket['ticket_id']}/status",
        json={"status": "in_progress", "comment": "Assumindo o chamado"},
    )
    assert resp.status_code == 200

    events = await queued_events(db_session, ingested_ticket["ticket_id"])
    assert len(events) == 1
    event = events[0]
    assert event.event_type == "status_changed"
    assert event.status == "pending"
    assert event.source_id == ingested_ticket["source_id"]
    assert event.payload == {
        "external_id": ingested_ticket["external_id"],
        "status": "in_progress",
        "changed_by": "Test Admin",
    }


@pytest.mark.asyncio
async def test_merge_ticket_queues_closed_for_source(
    admin_client: AsyncClient,
    client: AsyncClient,
    db_session: AsyncSession,
    source_with_webhook: dict,
    ingested_ticket: dict,
) -> None:
    """Aegis #1437: merge_ticket() mudava ticket.status pra "merged" sem nunca
    notificar o sistema de origem — o ticket ficava travado pra sempre no último
    status sincronizado (achado via #SUP-2026-0670). "merged" também não tem
    equivalente no GF, então é reportado como "closed" (ver
    app.services.status_mapping.STATUS_OVERRIDES_FOR_SOURCE)."""
    target_resp = await client.post(
        "/v1/ingest/tickets",
        headers={"X-Aegis-Key": source_with_webhook["api_key"]},
        json={
            "external_id": unique_external_id(),
            "type": "bug",
            "priority": "high",
            "status": "open",
            "subject": "Target ticket for merge",
            "description": "n/a",
        },
    )
    assert target_resp.status_code == 200
    target_id = target_resp.json()["ticket_id"]

    resp = await admin_client.post(
        f"/v1/tickets/{ingested_ticket['ticket_id']}/merge",
        json={"target_ticket_id": target_id},
    )
    assert resp.status_code == 200

    events = await queued_events(db_session, ingested_ticket["ticket_id"])
    assert [e.event_type for e in events] == ["status_changed"]
    assert events[0].payload["status"] == "closed"
    assert events[0].payload["changed_by"] == "Test Admin"


@pytest.mark.asyncio
async def test_bulk_update_queues_status_changed_not_status_updated(
    admin_client: AsyncClient,
    db_session: AsyncSession,
    ingested_ticket: dict,
) -> None:
    """Regressão: a rota de bulk-update disparava event_type="status_updated" —
    a AegisWebhookController do GF só reconhece "status_changed" (nome diferente
    por acidente), então mudanças de status em massa nunca chegavam no GF,
    mesmo com webhook_url configurado e a chamada HTTP "funcionando"."""
    resp = await admin_client.post(
        "/v1/tickets/bulk-update",
        json={"ticket_ids": [ingested_ticket["ticket_id"]], "status": "cancelled"},
    )
    assert resp.status_code == 200

    events = await queued_events(db_session, ingested_ticket["ticket_id"])
    assert [e.event_type for e in events] == ["status_changed"]
    assert events[0].payload["status"] == "cancelled"


@pytest.mark.asyncio
async def test_nothing_queued_when_source_has_no_webhook_url(
    admin_client: AsyncClient,
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    source_resp = await admin_client.post(
        "/v1/sources", json={"name": "No Webhook Source", "slug": f"nowh-{uuid.uuid4().hex[:8]}"}
    )
    assert source_resp.status_code == 201
    source = source_resp.json()

    ingest_resp = await client.post(
        "/v1/ingest/tickets",
        headers={"X-Aegis-Key": source["api_key"]},
        json={
            "external_id": unique_external_id(),
            "type": "bug",
            "priority": "high",
            "status": "open",
            "subject": "No webhook configured",
            "description": "n/a",
        },
    )
    assert ingest_resp.status_code == 200
    ticket_id = ingest_resp.json()["ticket_id"]

    resp = await admin_client.patch(
        f"/v1/tickets/{ticket_id}/status", json={"status": "in_progress"}
    )
    assert resp.status_code == 200

    assert await queued_events(db_session, ticket_id) == []


@pytest.mark.asyncio
async def test_rolled_back_status_change_queues_nothing(
    db_session: AsyncSession,
    ingested_ticket: dict,
) -> None:
    """The outbox row is written in the flush of the change itself: a rollback
    takes both away — no webhook about a change that never happened."""
    ticket = await db_session.get(Ticket, ingested_ticket["ticket_id"])
    assert ticket is not None
    ticket.status = "in_progress"
    await db_session.flush()

    assert len(await queued_events(db_session, ticket.id)) == 1

    await db_session.rollback()

    assert await queued_events(db_session, ingested_ticket["ticket_id"]) == []


@pytest.mark.asyncio
async def test_status_changes_in_one_transaction_are_queued_in_order(
    db_session: AsyncSession,
    ingested_ticket: dict,
) -> None:
    ticket = await db_session.get(Ticket, ingested_ticket["ticket_id"])
    assert ticket is not None
    ticket.status = "in_progress"
    await db_session.flush()
    ticket._status_change_actor = "Robot"
    ticket.status = "resolved"
    await db_session.commit()

    events = await queued_events(db_session, ticket.id)
    assert [(e.payload["status"], e.payload["changed_by"]) for e in events] == [
        ("in_progress", "Aegis"),
        ("resolved", "Robot"),
    ]
