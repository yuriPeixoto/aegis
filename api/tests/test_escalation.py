from __future__ import annotations

import uuid
from datetime import UTC, datetime, time, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.escalation_rule import EscalationRule, TicketEscalation
from app.models.notification import Notification
from app.models.ticket import Ticket
from app.models.ticket_event import TicketEvent
from app.models.ticket_message import TicketMessage
from app.services.escalation_service import EscalationService
from app.services.job_runner import JOBS, RunOutcome, Trigger, WeeklyAt, run_job
from app.services.user_service import UserService

_NO_UPDATE_RULE = "Sem atualização — 48h"
_NO_UPDATE_LOW_RULE = "Sem atualização — 48h (baixa/média prioridade)"


def unique_slug() -> str:
    return f"src-{uuid.uuid4().hex[:8]}"


def unique_external_id() -> str:
    return f"SUP-2026-{uuid.uuid4().hex[:6].upper()}"


@pytest.fixture
async def source_with_key(admin_client: AsyncClient) -> dict:
    resp = await admin_client.post(
        "/v1/sources",
        json={"name": "Escalation Test Source", "slug": unique_slug()},
    )
    assert resp.status_code == 201
    return resp.json()


async def _ingest_stale_ticket(
    client: AsyncClient,
    db_session: AsyncSession,
    api_key: str,
    priority: str,
    hours_stale: float = 50,
) -> int:
    """Ingest a ticket and backdate first_ingested_at so it looks stale for no_update rules."""
    resp = await client.post(
        "/v1/ingest/tickets",
        headers={"X-Aegis-Key": api_key},
        json={
            "external_id": unique_external_id(),
            "type": "bug",
            "priority": priority,
            "status": "open",
            "subject": "Ticket parado",
            "description": "Sem atividade há tempos.",
        },
    )
    assert resp.status_code == 200
    ticket_id = resp.json()["ticket_id"]

    # Both the ticket's own timestamp and its "created" TicketEvent (which also counts
    # as activity for _last_activity_at) need to be backdated for a no_update rule to
    # consider this ticket stale.
    stale_at = datetime.now(tz=UTC) - timedelta(hours=hours_stale)
    await db_session.execute(
        update(Ticket).where(Ticket.id == ticket_id).values(first_ingested_at=stale_at)
    )
    await db_session.execute(
        update(TicketEvent).where(TicketEvent.ticket_id == ticket_id).values(occurred_at=stale_at)
    )
    await db_session.commit()
    return ticket_id


@pytest.fixture
async def senior_agent(db_session: AsyncSession) -> dict:
    email = f"senior-{uuid.uuid4().hex[:8]}@aegis.test"
    user = await UserService(db_session).create(
        email=email,
        password="SeniorP@ss1",
        name="Senior Agent",
        role="agent",
        must_change_password=False,
    )
    await UserService(db_session).update(user.id, is_senior=True)
    return {"id": user.id, "email": email}


async def _make_rule(db_session: AsyncSession, **overrides) -> EscalationRule:
    """Builds an EscalationRule row directly — tests run against Base.metadata.create_all,
    not the alembic migrations, so the production seed data from 022/036 isn't present."""
    defaults = dict(
        name=_NO_UPDATE_RULE,
        is_active=True,
        trigger_type="no_update",
        trigger_hours=48,
        condition_priority=["high", "urgent"],
        condition_status=["open", "in_progress"],
        action_type="notify_senior_agents",
        action_user_id=None,
        action_tag_id=None,
        cooldown_hours=24.0,
    )
    defaults.update(overrides)
    rule = EscalationRule(**defaults)
    db_session.add(rule)
    await db_session.commit()
    await db_session.refresh(rule)
    return rule


@pytest.fixture
async def no_update_rules(db_session: AsyncSession) -> dict[str, EscalationRule]:
    """The two rules 036 creates in production, mirrored here for the escalation tests."""
    high = await _make_rule(db_session)
    low = await _make_rule(
        db_session,
        name=_NO_UPDATE_LOW_RULE,
        condition_priority=["low", "medium"],
        cooldown_hours=168.0,
    )
    return {"high": high, "low": low}


@pytest.mark.asyncio
async def test_no_update_rule_ignores_low_priority(
    client: AsyncClient,
    db_session: AsyncSession,
    source_with_key: dict,
    senior_agent: dict,
    no_update_rules: dict[str, EscalationRule],
) -> None:
    """Aegis #1249: a regra original passou a ignorar prioridade baixa."""
    ticket_id = await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="low"
    )

    result = await EscalationService(db_session).run()

    original_hits = [
        a for a in result["actions_taken"] if _NO_UPDATE_RULE in a and "baixa" not in a
    ]
    assert not any(f"ticket#{ticket_id}" in a for a in original_hits)

    msg_result = await db_session.execute(
        select(TicketMessage).where(TicketMessage.ticket_id == ticket_id)
    )
    notes = msg_result.scalars().all()
    assert len(notes) == 1
    assert _NO_UPDATE_LOW_RULE in notes[0].body


@pytest.mark.asyncio
async def test_no_update_rule_still_fires_for_high_priority(
    client: AsyncClient,
    db_session: AsyncSession,
    source_with_key: dict,
    senior_agent: dict,
    no_update_rules: dict[str, EscalationRule],
) -> None:
    ticket_id = await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="high"
    )

    result = await EscalationService(db_session).run()

    assert any(f"ticket#{ticket_id}" in a and _NO_UPDATE_RULE in a for a in result["actions_taken"])
    msg_result = await db_session.execute(
        select(TicketMessage).where(TicketMessage.ticket_id == ticket_id)
    )
    notes = msg_result.scalars().all()
    assert len(notes) == 1
    assert notes[0].escalation_rule_id is not None


async def _notes(db: AsyncSession, ticket_id: int) -> list[TicketMessage]:
    db.expire_all()
    result = await db.execute(
        select(TicketMessage)
        .where(TicketMessage.ticket_id == ticket_id, TicketMessage.escalation_rule_id.isnot(None))
        .order_by(TicketMessage.id)
    )
    return list(result.scalars().all())


async def _mentions(db: AsyncSession, ticket_id: int) -> list[Notification]:
    result = await db.execute(
        select(Notification).where(
            Notification.ticket_id == ticket_id, Notification.type == "mention"
        )
    )
    return list(result.scalars().all())


async def _run(db: AsyncSession, now: datetime) -> dict:
    result = await EscalationService(db).run(now)
    await db.commit()
    return result


@pytest.mark.asyncio
async def test_stalled_ticket_gets_one_note_not_one_per_run(
    client: AsyncClient,
    db_session: AsyncSession,
    source_with_key: dict,
    senior_agent: dict,
    no_update_rules: dict[str, EscalationRule],
) -> None:
    """Aegis #1953: #855 and #1258 had a note rewritten and bumped every run for
    months. A ticket that stays put gets one note, and the next runs leave it alone."""
    ticket_id = await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="urgent"
    )
    now = datetime.now(tz=UTC)

    first = await _run(db_session, now)
    assert first["tickets_escalated"] == 1
    (note,) = await _notes(db_session, ticket_id)
    created_at = note.created_at
    assert "Sem atualização desde" in note.body
    assert "disparo" not in note.body

    # Past the cooldown, a day later, two weeks later: still the same state
    for later in (timedelta(hours=25), timedelta(days=1, hours=1), timedelta(days=14)):
        result = await _run(db_session, now + later)
        assert result["tickets_escalated"] == 0
        assert result["tickets_stalled"] == 1

    (note,) = await _notes(db_session, ticket_id)
    assert note.created_at == created_at  # not bumped to the end of the conversation
    escalations = await db_session.execute(
        select(TicketEscalation).where(TicketEscalation.ticket_id == ticket_id)
    )
    assert len(escalations.scalars().all()) == 1
    # The warning reaches the bell once per person
    (mention,) = await _mentions(db_session, ticket_id)
    assert mention.user_id == senior_agent["id"]
    assert mention.message_id == note.id
    assert mention.actor_name == "Aegis (automático)"


@pytest.mark.asyncio
async def test_new_activity_then_silence_gets_a_new_note(
    client: AsyncClient,
    db_session: AsyncSession,
    source_with_key: dict,
    senior_agent: dict,
    no_update_rules: dict[str, EscalationRule],
) -> None:
    ticket_id = await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="urgent"
    )
    now = datetime.now(tz=UTC)
    await _run(db_session, now)

    # The client writes back an hour later; the ticket then goes quiet again
    replied_at = now + timedelta(hours=1)
    db_session.add(
        TicketMessage(
            ticket_id=ticket_id,
            direction="inbound",
            author_name="Client",
            body="Any news?",
            created_at=replied_at,
        )
    )
    await db_session.commit()

    assert (await _run(db_session, replied_at + timedelta(hours=10)))["tickets_escalated"] == 0
    assert (await _run(db_session, replied_at + timedelta(hours=49)))["tickets_escalated"] == 1

    first, second = await _notes(db_session, ticket_id)
    assert first.created_at == now  # the earlier note stays where it was
    assert second.created_at == replied_at + timedelta(hours=49)


@pytest.mark.asyncio
async def test_own_note_is_not_activity(
    client: AsyncClient,
    db_session: AsyncSession,
    source_with_key: dict,
    senior_agent: dict,
    no_update_rules: dict[str, EscalationRule],
) -> None:
    """The warning note and its escalation_notified event must not reset the clock
    they warn about (they used to, so the rule kept a 48h rhythm forever)."""
    ticket_id = await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="urgent"
    )
    now = datetime.now(tz=UTC)
    await _run(db_session, now)

    stalled = await EscalationService(db_session).stalled(now + timedelta(days=3))
    assert [entry.ticket.id for entry in stalled] == [ticket_id]
    ticket = await db_session.get(Ticket, ticket_id)
    assert ticket is not None
    assert stalled[0].since == ticket.first_ingested_at


@pytest.mark.asyncio
async def test_rows_from_before_the_upgrade_count_as_already_warned(
    client: AsyncClient,
    db_session: AsyncSession,
    source_with_key: dict,
    senior_agent: dict,
    no_update_rules: dict[str, EscalationRule],
) -> None:
    """Deploying 1.11.0 must not drop a fresh note on every ticket already warned
    about: a row without state_key, newer than the last activity, is that warning."""
    ticket_id = await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="urgent", hours_stale=24 * 5
    )
    rule = no_update_rules["high"]
    db_session.add(
        TicketEscalation(
            ticket_id=ticket_id,
            rule_id=rule.id,
            rule_name=rule.name,
            triggered_at=datetime.now(tz=UTC) - timedelta(days=3),
        )
    )
    await db_session.commit()

    result = await _run(db_session, datetime.now(tz=UTC))
    assert result["tickets_escalated"] == 0
    assert result["tickets_stalled"] == 1
    assert await _notes(db_session, ticket_id) == []


@pytest.mark.asyncio
async def test_no_update_rule_skips_internal_tickets(
    db_session: AsyncSession,
    senior_agent: dict,
    no_update_rules: dict[str, EscalationRule],
    source_with_key: dict,
) -> None:
    stale = datetime.now(tz=UTC) - timedelta(days=30)
    ticket = Ticket(
        source_id=source_with_key["id"],
        external_id="AEGIS-1788290065",
        status="open",
        priority="medium",
        subject="Team backlog item",
        first_ingested_at=stale,
    )
    db_session.add(ticket)
    await db_session.commit()

    assert (await _run(db_session, datetime.now(tz=UTC)))["tickets_escalated"] == 0

    # A rule that opts in still sees it
    await _make_rule(
        db_session,
        name="Internal backlog",
        condition_priority=["medium"],
        include_internal=True,
    )
    assert (await _run(db_session, datetime.now(tz=UTC)))["tickets_escalated"] == 1


@pytest.mark.asyncio
async def test_sla_breach_warns_once_per_deadline(
    db_session: AsyncSession, senior_agent: dict, source_with_key: dict
) -> None:
    rule = await _make_rule(
        db_session,
        name="SLA estourado",
        trigger_type="sla_breach",
        trigger_hours=0,
        condition_priority=[],
        condition_status=[],
        include_internal=True,
    )
    now = datetime.now(tz=UTC)
    ticket = Ticket(
        source_id=source_with_key["id"],
        external_id=unique_external_id(),
        status="in_progress",
        priority="high",
        subject="Late",
        sla_due_at=now - timedelta(hours=2),
    )
    db_session.add(ticket)
    await db_session.commit()
    rule_id, ticket_id = rule.id, ticket.id

    await _run(db_session, now)
    await _run(db_session, now + timedelta(days=2))
    (note,) = await _notes(db_session, ticket_id)
    assert "SLA venceu em" in note.body
    assert note.escalation_rule_id == rule_id

    # A new deadline (resumed, overridden) that passes too is a new state
    await db_session.execute(
        update(Ticket)
        .where(Ticket.id == ticket_id)
        .values(sla_due_at=now + timedelta(days=2, hours=1))
    )
    await db_session.commit()
    await _run(db_session, now + timedelta(days=3))
    assert len(await _notes(db_session, ticket_id)) == 2


@pytest.mark.asyncio
async def test_rule_created_without_include_internal_gets_the_default(
    admin_client: AsyncClient,
) -> None:
    base = {
        "name": "r",
        "trigger_hours": 48,
        "action_type": "notify_admins",
    }
    no_update = await admin_client.post(
        "/v1/escalation/rules", json={**base, "trigger_type": "no_update"}
    )
    breach = await admin_client.post(
        "/v1/escalation/rules", json={**base, "trigger_type": "sla_breach"}
    )
    assert no_update.json()["include_internal"] is False
    assert breach.json()["include_internal"] is True


# ─── Stalled tickets: list and weekly digest ─────────────────────────────────


@pytest.mark.asyncio
async def test_stalled_list_and_ticket_filter(
    client: AsyncClient,
    admin_client: AsyncClient,
    db_session: AsyncSession,
    source_with_key: dict,
    senior_agent: dict,
    no_update_rules: dict[str, EscalationRule],
) -> None:
    stalled_id = await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="urgent", hours_stale=24 * 10
    )
    fresh_id = await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="urgent", hours_stale=1
    )
    await _run(db_session, datetime.now(tz=UTC))

    resp = await admin_client.get("/v1/escalation/stalled")
    assert resp.status_code == 200
    (entry,) = resp.json()
    assert entry["ticket_id"] == stalled_id
    assert entry["stalled_days"] == 10
    assert entry["rule_ids"] == [no_update_rules["high"].id]

    listed = await admin_client.get("/v1/tickets", params={"stalled": "true"})
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == stalled_id
    assert body["items"][0]["stalled_since"] is not None
    assert fresh_id not in [item["id"] for item in body["items"]]


@pytest.mark.asyncio
async def test_weekly_digest_one_notification_per_recipient(
    client: AsyncClient,
    db_session: AsyncSession,
    source_with_key: dict,
    senior_agent: dict,
    no_update_rules: dict[str, EscalationRule],
) -> None:
    first = await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="urgent", hours_stale=24 * 5
    )
    await _ingest_stale_ticket(
        client, db_session, source_with_key["api_key"], priority="high", hours_stale=24 * 3
    )
    await _run(db_session, datetime.now(tz=UTC))
    await db_session.execute(
        update(Ticket)
        .where(Ticket.id == first)
        .values(sla_due_at=datetime.now(tz=UTC) - timedelta(hours=1))
    )
    await db_session.commit()

    result = await run_job(db_session, JOBS["stalled_digest"], trigger=Trigger.CLI)
    assert result.outcome == RunOutcome.SUCCESS
    assert result.result == {"stalled": 2, "recipients": 1}

    digests = (
        (
            await db_session.execute(
                select(Notification).where(Notification.type == "stalled_digest")
            )
        )
        .scalars()
        .all()
    )
    (digest,) = digests
    assert digest.user_id == senior_agent["id"]
    assert digest.ticket_id is None
    assert digest.payload == {"count": 2, "clients": 2, "sla_breached": 1, "oldest_days": 5}
    # No note anywhere from the digest
    assert len(await _notes(db_session, first)) == 1


@pytest.mark.asyncio
async def test_weekly_digest_skips_when_nothing_is_stalled(db_session: AsyncSession) -> None:
    result = await run_job(db_session, JOBS["stalled_digest"], trigger=Trigger.CLI)
    assert result.result == {"stalled": 0, "recipients": 0}


def test_weekly_slot_is_last_monday_morning() -> None:
    schedule = WeeklyAt(0, time(8, 0))
    # Friday 2026-12-04 15:00 in Cuiabá (UTC-4): the slot is Monday 2026-11-30 08:00
    friday = datetime(2026, 12, 4, 19, 0, tzinfo=UTC)
    assert schedule.last_slot(friday) == datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    # Monday 07:00 local, before the slot: still the previous Monday
    early_monday = datetime(2026, 12, 7, 11, 0, tzinfo=UTC)
    assert schedule.last_slot(early_monday) == datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    assert schedule.is_due(datetime(2026, 11, 30, 11, 0, tzinfo=UTC), friday)
    assert not schedule.is_due(datetime(2026, 11, 30, 12, 30, tzinfo=UTC), friday)
