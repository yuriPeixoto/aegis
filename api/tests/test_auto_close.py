"""Auto-close of tickets waiting on the client (pending_closure), run as an
aegis-worker job."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.escalation_rule import EscalationRule
from app.models.global_setting import GlobalSetting
from app.models.outbox import OutboxEvent
from app.models.ticket import Ticket
from app.models.ticket_event import TicketEvent
from app.models.ticket_message import TicketMessage
from app.services.auto_close_service import AutoCloseService
from app.services.job_runner import JOBS, Trigger, run_job

WARNING = "Sem interação há 3 dias; fecha em 2."
CLOSING = "Fechado por inatividade."


@pytest.fixture
async def auto_close_on(db_session: AsyncSession) -> None:
    db_session.add_all(
        [
            GlobalSetting(key="auto_close_enabled", value="true"),
            GlobalSetting(key="auto_close_wait_days", value="5"),
            GlobalSetting(key="auto_close_warning_days", value="3"),
            GlobalSetting(key="auto_close_message", value=CLOSING),
            GlobalSetting(key="auto_close_warning_message", value=WARNING),
        ]
    )
    await db_session.commit()


async def put_in_pending_closure(db: AsyncSession, ticket_id: int, days_ago: float) -> None:
    await db.execute(
        update(Ticket)
        .where(Ticket.id == ticket_id)
        .values(
            status="pending_closure",
            status_changed_at=datetime.now(UTC) - timedelta(days=days_ago),
        )
    )
    await db.commit()


async def backdate_warning(db: AsyncSession, ticket_id: int, days_ago: float) -> None:
    await db.execute(
        update(TicketEvent)
        .where(TicketEvent.ticket_id == ticket_id, TicketEvent.event_type == "auto_warning_sent")
        .values(occurred_at=datetime.now(UTC) - timedelta(days=days_ago))
    )
    await db.execute(
        update(TicketMessage)
        .where(TicketMessage.ticket_id == ticket_id, TicketMessage.author_name == "Aegis System")
        .values(created_at=datetime.now(UTC) - timedelta(days=days_ago))
    )
    await db.commit()


async def run_auto_close(db: AsyncSession) -> dict:
    result = await AutoCloseService(db).process_auto_close()
    await db.commit()
    return result


async def ticket_status(db: AsyncSession, ticket_id: int) -> str:
    db.expire_all()
    ticket = await db.get(Ticket, ticket_id)
    assert ticket is not None
    return ticket.status


async def outbox(db: AsyncSession, ticket_id: int) -> list[tuple[str, dict]]:
    result = await db.execute(
        select(OutboxEvent).where(OutboxEvent.ticket_id == ticket_id).order_by(OutboxEvent.id)
    )
    return [(e.event_type, e.payload) for e in result.scalars()]


@pytest.mark.asyncio
async def test_disabled_does_nothing(db_session: AsyncSession, ingested_ticket: dict) -> None:
    await put_in_pending_closure(db_session, ingested_ticket["ticket_id"], days_ago=30)

    assert await run_auto_close(db_session) == {"enabled": False, "warned": [], "closed": []}
    assert await ticket_status(db_session, ingested_ticket["ticket_id"]) == "pending_closure"


@pytest.mark.asyncio
@pytest.mark.usefixtures("auto_close_on")
async def test_long_inactive_ticket_is_warned_first_never_closed_at_once(
    db_session: AsyncSession, ingested_ticket: dict
) -> None:
    """Turning the feature on must not close every old pending_closure ticket in one go."""
    ticket_id = ingested_ticket["ticket_id"]
    await put_in_pending_closure(db_session, ticket_id, days_ago=120)

    result = await run_auto_close(db_session)

    assert result == {"enabled": True, "warned": [ticket_id], "closed": []}
    assert await ticket_status(db_session, ticket_id) == "pending_closure"
    assert await outbox(db_session, ticket_id) == [
        (
            "agent_reply",
            {
                "external_id": ingested_ticket["external_id"],
                "body": WARNING,
                "agent_name": "Aegis System",
                "attachment_ids": [],
            },
        )
    ]

    # Same day again: already warned, not closed yet.
    assert await run_auto_close(db_session) == {"enabled": True, "warned": [], "closed": []}


@pytest.mark.asyncio
@pytest.mark.usefixtures("auto_close_on")
async def test_internal_tickets_are_left_out(
    db_session: AsyncSession, ingested_ticket: dict
) -> None:
    """A ticket opened inside Aegis has no counterpart in the source system: no
    client would read the warning, and closing the team's own work is the team's call."""
    ticket_id = ingested_ticket["ticket_id"]
    await db_session.execute(
        update(Ticket).where(Ticket.id == ticket_id).values(external_id="AEGIS-1785434643")
    )
    await put_in_pending_closure(db_session, ticket_id, days_ago=120)

    assert await run_auto_close(db_session) == {"enabled": True, "warned": [], "closed": []}
    assert await outbox(db_session, ticket_id) == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("auto_close_on")
async def test_recently_pending_ticket_is_left_alone(
    db_session: AsyncSession, ingested_ticket: dict
) -> None:
    await put_in_pending_closure(db_session, ingested_ticket["ticket_id"], days_ago=2)

    assert await run_auto_close(db_session) == {"enabled": True, "warned": [], "closed": []}


@pytest.mark.asyncio
@pytest.mark.usefixtures("auto_close_on")
async def test_closes_after_the_warning_period_with_message_before_status(
    db_session: AsyncSession, ingested_ticket: dict
) -> None:
    ticket_id = ingested_ticket["ticket_id"]
    await put_in_pending_closure(db_session, ticket_id, days_ago=10)
    await run_auto_close(db_session)
    await backdate_warning(db_session, ticket_id, days_ago=2)

    result = await run_auto_close(db_session)

    assert result == {"enabled": True, "warned": [], "closed": [ticket_id]}
    assert await ticket_status(db_session, ticket_id) == "resolved"
    queued = await outbox(db_session, ticket_id)
    assert [event_type for event_type, _ in queued] == [
        "agent_reply",
        "agent_reply",
        "status_changed",
    ]
    assert queued[1][1]["body"] == CLOSING
    assert queued[2][1] == {
        "external_id": ingested_ticket["external_id"],
        "status": "resolved",
        "changed_by": "Aegis (fechamento automático por inatividade)",
    }


@pytest.mark.asyncio
@pytest.mark.usefixtures("auto_close_on")
async def test_client_reply_after_the_warning_restarts_the_clock(
    db_session: AsyncSession, ingested_ticket: dict
) -> None:
    ticket_id = ingested_ticket["ticket_id"]
    await put_in_pending_closure(db_session, ticket_id, days_ago=10)
    await run_auto_close(db_session)
    await backdate_warning(db_session, ticket_id, days_ago=2)
    db_session.add(
        TicketMessage(
            ticket_id=ticket_id,
            direction="inbound",
            author_name="Cliente",
            body="Ainda estou testando",
            created_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    await db_session.commit()

    assert await run_auto_close(db_session) == {"enabled": True, "warned": [], "closed": []}
    assert await ticket_status(db_session, ticket_id) == "pending_closure"


@pytest.mark.asyncio
@pytest.mark.usefixtures("auto_close_on")
async def test_internal_notes_do_not_count_as_activity(
    db_session: AsyncSession, ingested_ticket: dict
) -> None:
    ticket_id = ingested_ticket["ticket_id"]
    await put_in_pending_closure(db_session, ticket_id, days_ago=4)
    db_session.add(
        TicketMessage(
            ticket_id=ticket_id,
            direction="outbound",
            author_name="Equipe",
            body="nota",
            is_internal=True,
        )
    )
    await db_session.commit()

    assert (await run_auto_close(db_session))["warned"] == [ticket_id]


@pytest.mark.asyncio
@pytest.mark.usefixtures("auto_close_on")
async def test_status_change_stamps_status_changed_at(
    db_session: AsyncSession, ingested_ticket: dict
) -> None:
    ticket = await db_session.get(Ticket, ingested_ticket["ticket_id"])
    assert ticket is not None
    before = datetime.now(UTC)
    ticket.status = "pending_closure"
    await db_session.commit()

    assert ticket.status_changed_at is not None
    assert ticket.status_changed_at >= before


@pytest.mark.asyncio
@pytest.mark.usefixtures("auto_close_on")
async def test_dry_run_through_the_job_changes_nothing(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    ingested_ticket: dict,
) -> None:
    ticket_id = ingested_ticket["ticket_id"]
    await put_in_pending_closure(db_session, ticket_id, days_ago=10)

    async with session_factory() as session:
        result = await run_job(session, JOBS["auto_close"], trigger=Trigger.CLI, dry_run=True)

    assert result.result == {"enabled": True, "warned": [ticket_id], "closed": []}
    assert await outbox(db_session, ticket_id) == []
    events = await db_session.execute(
        select(TicketEvent).where(
            TicketEvent.ticket_id == ticket_id, TicketEvent.event_type == "auto_warning_sent"
        )
    )
    assert events.first() is None


@pytest.mark.asyncio
async def test_escalation_priority_bump_is_queued_for_the_source(
    session_factory: async_sessionmaker[AsyncSession],
    db_session: AsyncSession,
    ingested_ticket: dict,
) -> None:
    db_session.add(
        EscalationRule(
            name="SLA estourado",
            is_active=True,
            trigger_type="unassigned_time",
            trigger_hours=1,
            condition_priority=[],
            condition_status=[],
            action_type="increase_priority",
            cooldown_hours=24.0,
        )
    )
    await db_session.execute(
        update(Ticket)
        .where(Ticket.id == ingested_ticket["ticket_id"])
        .values(first_ingested_at=datetime.now(UTC) - timedelta(hours=2))
    )
    await db_session.commit()

    async with session_factory() as session:
        result = await run_job(session, JOBS["escalation"], trigger=Trigger.CLI)

    assert result.result is not None
    assert result.result["tickets_escalated"] == 1
    assert await outbox(db_session, ingested_ticket["ticket_id"]) == [
        (
            "priority_updated",
            {
                "external_id": ingested_ticket["external_id"],
                "priority": "urgent",
                "changed_by": "Aegis (escalation: SLA estourado)",
            },
        )
    ]
