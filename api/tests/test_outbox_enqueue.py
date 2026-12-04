"""Routes that report a change to the source system queue it in the outbox
(ADR-014) instead of sending it from a BackgroundTask."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.canned_response import CannedResponse
from app.models.outbox import OutboxEvent


@pytest.fixture(autouse=True)
def _isolated_upload_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))


async def queued(db: AsyncSession, ticket_id: int) -> list[OutboxEvent]:
    result = await db.execute(
        select(OutboxEvent).where(OutboxEvent.ticket_id == ticket_id).order_by(OutboxEvent.id)
    )
    return list(result.scalars().all())


@pytest.mark.asyncio
async def test_public_reply_with_attachment_queues_agent_reply_with_attachment_ids(
    admin_client: AsyncClient, db_session: AsyncSession, ingested_ticket: dict
) -> None:
    resp = await admin_client.post(
        f"/v1/tickets/{ingested_ticket['ticket_id']}/messages",
        data={"body": "Segue o print"},
        files={"file": ("print.png", b"\x89PNG fake", "image/png")},
    )
    assert resp.status_code == 201
    attachment_id = resp.json()["attachments"][0]["id"]

    events = await queued(db_session, ingested_ticket["ticket_id"])
    assert [e.event_type for e in events] == ["agent_reply"]
    assert events[0].payload == {
        "external_id": ingested_ticket["external_id"],
        "body": "Segue o print",
        "agent_name": "Test Admin",
        "attachment_ids": [attachment_id],
    }


@pytest.mark.asyncio
async def test_internal_note_is_not_queued(
    admin_client: AsyncClient, db_session: AsyncSession, ingested_ticket: dict
) -> None:
    resp = await admin_client.post(
        f"/v1/tickets/{ingested_ticket['ticket_id']}/messages",
        data={"body": "Só para a equipe", "is_internal": "true"},
    )
    assert resp.status_code == 201

    assert await queued(db_session, ingested_ticket["ticket_id"]) == []


@pytest.mark.asyncio
async def test_checklist_change_queues_full_snapshot(
    admin_client: AsyncClient, db_session: AsyncSession, ingested_ticket: dict
) -> None:
    resp = await admin_client.post(
        f"/v1/tickets/{ingested_ticket['ticket_id']}/checklist", json={"text": "Ajustar a tela"}
    )
    assert resp.status_code == 201

    events = await queued(db_session, ingested_ticket["ticket_id"])
    assert [e.event_type for e in events] == ["checklist_updated"]
    assert events[0].payload == {
        "external_id": ingested_ticket["external_id"],
        "items": [{"text": "Ajustar a tela", "is_done": False}],
        "done": 0,
        "total": 1,
    }


@pytest.mark.asyncio
async def test_assign_queues_assigned(
    admin_client: AsyncClient, db_session: AsyncSession, ingested_ticket: dict, admin_user: dict
) -> None:
    resp = await admin_client.patch(
        f"/v1/tickets/{ingested_ticket['ticket_id']}/assign", json={"user_id": admin_user["id"]}
    )
    assert resp.status_code == 200

    events = await queued(db_session, ingested_ticket["ticket_id"])
    assert [e.event_type for e in events] == ["assigned"]
    assert events[0].payload["assigned_to_name"] == "Test Admin"


@pytest.mark.asyncio
async def test_canned_response_queues_status_once_and_the_reply(
    admin_client: AsyncClient, db_session: AsyncSession, ingested_ticket: dict
) -> None:
    """Regression: the route sent its own status_changed besides the one from
    ticket_sync_hooks (two webhooks), and its copy skipped status_for_source."""
    canned = CannedResponse(title="Resolve", body="Resolvido.", actions={"status": "resolved"})
    db_session.add(canned)
    await db_session.commit()

    resp = await admin_client.post(
        "/v1/canned-responses/apply",
        json={"ticket_id": ingested_ticket["ticket_id"], "canned_response_id": canned.id},
    )
    assert resp.status_code == 200

    events = await queued(db_session, ingested_ticket["ticket_id"])
    assert [e.event_type for e in events] == ["status_changed", "agent_reply"]
    assert events[0].payload["status"] == "resolved"
    assert events[1].payload["body"] == "Resolvido."


@pytest.mark.asyncio
async def test_checklist_snapshot_reflects_the_change_just_made(
    admin_client: AsyncClient, db_session: AsyncSession, ingested_ticket: dict
) -> None:
    """Regression: the snapshot was built from ticket.checklist_items as loaded
    before the change, so the source got the checklist one change behind."""
    ticket_id = ingested_ticket["ticket_id"]
    created = await admin_client.post(f"/v1/tickets/{ticket_id}/checklist", json={"text": "A"})
    item_id = created.json()["id"]

    resp = await admin_client.patch(
        f"/v1/tickets/{ticket_id}/checklist/{item_id}", json={"is_done": True}
    )
    assert resp.status_code == 200
    resp = await admin_client.delete(f"/v1/tickets/{ticket_id}/checklist/{item_id}")
    assert resp.status_code == 204

    snapshots = [
        (e.payload["done"], e.payload["total"]) for e in await queued(db_session, ticket_id)
    ]
    assert snapshots == [(0, 1), (1, 1), (0, 0)]
