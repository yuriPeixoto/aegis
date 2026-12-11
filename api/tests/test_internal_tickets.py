from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import ticket_service
from app.services.ticket_service import TicketService

FROZEN_SECOND = 1_797_000_000


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):  # type: ignore[no-untyped-def,override]
        return datetime.fromtimestamp(FROZEN_SECOND, tz or UTC)


@pytest.fixture
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ticket_service, "datetime", _FrozenDatetime)


async def _create(db_session: AsyncSession, user_id: int, subject: str) -> str:
    ticket = await TicketService(db_session).create_internal_ticket(
        subject=subject, description="d", type="bug", priority="medium", user_id=user_id
    )
    return ticket.external_id


@pytest.mark.asyncio
async def test_internal_tickets_in_the_same_second_get_distinct_references(
    db_session: AsyncSession, admin_user: dict, frozen_clock: None
) -> None:
    first = await _create(db_session, admin_user["id"], "first")
    second = await _create(db_session, admin_user["id"], "second")
    third = await _create(db_session, admin_user["id"], "third")

    assert first == f"AEGIS-{FROZEN_SECOND}"
    assert second == f"AEGIS-{FROZEN_SECOND + 1}"
    assert third == f"AEGIS-{FROZEN_SECOND + 2}"


@pytest.mark.asyncio
async def test_two_internal_tickets_through_the_api_in_the_same_second(
    admin_client: AsyncClient, frozen_clock: None
) -> None:
    form = {"description": "d", "type": "bug", "priority": "medium"}
    first = await admin_client.post("/v1/tickets/internal", data={**form, "subject": "first"})
    second = await admin_client.post("/v1/tickets/internal", data={**form, "subject": "second"})

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["external_id"] != second.json()["external_id"]


@pytest.mark.asyncio
async def test_a_reference_taken_by_a_concurrent_request_moves_to_the_next(
    db_session: AsyncSession, admin_user: dict, frozen_clock: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = await _create(db_session, admin_user["id"], "first")
    lookups: list[int] = []
    real_lookup = TicketService._next_free_internal_number

    async def stale_then_real(self: TicketService, source_id: int, now: datetime) -> int:
        # The first lookup misses the ticket a concurrent request has just inserted
        lookups.append(source_id)
        if len(lookups) == 1:
            return FROZEN_SECOND
        return await real_lookup(self, source_id, now)

    monkeypatch.setattr(TicketService, "_next_free_internal_number", stale_then_real)

    second = await _create(db_session, admin_user["id"], "second")

    assert taken == f"AEGIS-{FROZEN_SECOND}"
    assert second == f"AEGIS-{FROZEN_SECOND + 1}"
    assert len(lookups) == 2
