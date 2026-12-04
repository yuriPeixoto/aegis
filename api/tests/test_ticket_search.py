"""Ticket search (ADR-015): accents, typos, partial words, messages, references, ranking."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.source import Source
from app.models.tag import Tag
from app.models.ticket import Ticket
from app.models.ticket_message import TicketMessage
from app.services.ticket_search import TicketSearch
from app.services.ticket_search_match import split_highlighted


@pytest.fixture
async def source(db_session: AsyncSession) -> Source:
    source = Source(name="Search Source", slug=f"src-{uuid.uuid4().hex[:8]}", api_key_hash="x")
    db_session.add(source)
    await db_session.commit()
    return source


_BASE_TIME = datetime(2026, 12, 1, tzinfo=UTC)


async def _ticket(
    db: AsyncSession,
    source: Source,
    subject: str,
    *,
    description: str | None = None,
    external_id: str | None = None,
    age_minutes: int = 0,
) -> Ticket:
    ticket = Ticket(
        source_id=source.id,
        external_id=external_id or f"SUP-2026-{uuid.uuid4().hex[:6].upper()}",
        status="open",
        priority="medium",
        subject=subject,
        description=description,
        first_ingested_at=_BASE_TIME - timedelta(minutes=age_minutes),
    )
    db.add(ticket)
    await db.commit()
    return ticket


async def _search(client: AsyncClient, term: str, **params: object) -> list[int]:
    resp = await client.get("/v1/tickets", params={"search": term, **params})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == len(body["items"])
    return [item["id"] for item in body["items"]]


@pytest.mark.asyncio
async def test_search_ignores_accents_both_ways(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    accented = await _ticket(db_session, source, "Manutenção preventiva do caminhão")
    half = await _ticket(db_session, source, "Agendar manutençao da frota")
    plain = await _ticket(db_session, source, "manutencao corretiva")
    plural = await _ticket(db_session, source, "Pneus", description="Duas manutenções atrasadas")
    await _ticket(db_session, source, "Troca de pneus")

    expected = {accented.id, half.id, plain.id, plural.id}
    for term in ("manutencao", "Manutenção", "manutençao", "MANUTENCAO", "manutencoes"):
        assert set(await _search(admin_client, term)) == expected, term


@pytest.mark.asyncio
async def test_search_matches_half_typed_word(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    ticket = await _ticket(db_session, source, "Manutenção preventiva")
    assert await _search(admin_client, "manut") == [ticket.id]
    assert await _search(admin_client, "manut prev") == [ticket.id]


@pytest.mark.asyncio
async def test_search_tolerates_a_typo_in_the_subject(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    ticket = await _ticket(db_session, source, "Relatório de abastecimento")
    await _ticket(db_session, source, "Troca de pneus")
    assert await _search(admin_client, "abastecimeto") == [ticket.id]
    assert await _search(admin_client, "abastesimento") == [ticket.id]


@pytest.mark.asyncio
async def test_search_reaches_description_and_messages(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    by_description = await _ticket(
        db_session, source, "Erro na tela", description="Falha ao exportar a planilha"
    )
    by_message = await _ticket(db_session, source, "Dúvida")
    db_session.add(
        TicketMessage(
            ticket_id=by_message.id,
            direction="inbound",
            author_name="Cliente",
            body="A exportação da planilha travou de novo",
        )
    )
    await db_session.commit()

    assert set(await _search(admin_client, "planilha")) == {by_description.id, by_message.id}
    # Stemming: the plural finds the singular.
    assert set(await _search(admin_client, "planilhas")) == {by_description.id, by_message.id}
    # The -ção root also reaches the verb: exportação → exporta → export.
    assert set(await _search(admin_client, "exportacao")) == {by_description.id, by_message.id}


@pytest.mark.asyncio
async def test_search_still_finds_what_ilike_found(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    """A substring in the middle of a word, which full text alone would miss."""
    ticket = await _ticket(db_session, source, "Integração GF-Telemetria")
    assert await _search(admin_client, "telemetria") == [ticket.id]
    assert await _search(admin_client, "gf-telemetria") == [ticket.id]
    assert await _search(admin_client, "grac") == [ticket.id]


@pytest.mark.asyncio
async def test_reference_term_looks_only_at_external_id(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    ticket = await _ticket(db_session, source, "Erro qualquer", external_id="SUP-2026-0042")
    other = await _ticket(db_session, source, "Cita SUP-2026-0042 no assunto")

    assert await _search(admin_client, "SUP-2026-0042") == [ticket.id]
    assert await _search(admin_client, "sup-2026-00") == [ticket.id]
    assert other.id not in await _search(admin_client, "2026-0042")


@pytest.mark.asyncio
async def test_plain_word_does_not_match_the_reference_prefix(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    """'Aegis' used to match every internal ticket (AEGIS-…) through external_id."""
    about_aegis = await _ticket(db_session, source, "Busca nova do Aegis", external_id="AEGIS-1")
    await _ticket(db_session, source, "Troca de pneus", external_id="AEGIS-2")

    assert await _search(admin_client, "aegis") == [about_aegis.id]
    assert len(await _search(admin_client, "AEGIS-")) == 2


@pytest.mark.asyncio
async def test_number_matches_ticket_id_reference_and_text(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    by_id = await _ticket(db_session, source, "Primeiro")
    by_text = await _ticket(db_session, source, f"Erro {by_id.id}0 no servidor")
    by_reference = await _ticket(
        db_session, source, "Terceiro", external_id=f"SUP-2026-{by_id.id:04d}"
    )

    found = await _search(admin_client, str(by_id.id), sort="relevance")
    assert found[0] == by_id.id
    assert {by_text.id, by_reference.id} <= set(found)
    assert (await _search(admin_client, f"#{by_id.id}", sort="relevance"))[0] == by_id.id


@pytest.mark.asyncio
async def test_relevance_puts_subject_before_description_before_message(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    in_message = await _ticket(db_session, source, "Outro assunto", age_minutes=0)
    db_session.add(
        TicketMessage(
            ticket_id=in_message.id,
            direction="outbound",
            author_name="Equipe",
            body="Ajustamos o odômetro",
            is_internal=True,
        )
    )
    in_description = await _ticket(
        db_session, source, "Tela lenta", description="O odômetro não atualiza", age_minutes=1
    )
    in_subject = await _ticket(db_session, source, "Odômetro zerado", age_minutes=2)
    await db_session.commit()

    assert await _search(admin_client, "odometro", sort="relevance") == [
        in_subject.id,
        in_description.id,
        in_message.id,
    ]
    # The default order is unchanged: newest first among equals.
    assert await _search(admin_client, "odometro") == [
        in_message.id,
        in_description.id,
        in_subject.id,
    ]


@pytest.mark.asyncio
async def test_search_terms_are_not_sql_or_tsquery_syntax(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    ticket = await _ticket(db_session, source, "Desconto de 100% no frete")
    await _ticket(db_session, source, "Outro")
    assert await _search(admin_client, "100%") == [ticket.id]
    for term in ("a & !b | (", "':*", "___", "\\"):
        await _search(admin_client, term, sort="relevance")


@pytest.mark.asyncio
async def test_tag_filter_returns_each_ticket_once(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    first = Tag(name=f"t-{uuid.uuid4().hex[:6]}")
    second = Tag(name=f"t-{uuid.uuid4().hex[:6]}")
    ticket = await _ticket(db_session, source, "Com duas tags")
    ticket_with_tags = await db_session.get(Ticket, ticket.id, options=[])
    assert ticket_with_tags is not None
    await db_session.refresh(ticket_with_tags, ["tags"])
    ticket_with_tags.tags.extend([first, second])
    await db_session.commit()

    resp = await admin_client.get("/v1/tickets", params={"tag_ids": [first.id, second.id]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [ticket.id]


@pytest.mark.parametrize(
    ("term", "ticket_id", "is_reference", "tsquery"),
    [
        ("manutencao", None, False, "(manutencao:* | manuten:*)"),
        ("planilha", None, False, "planilha:*"),
        ("  manut prev  ", None, False, "manut:* & prev:*"),
        ("manutenções", None, False, "(manutenções:* | manuten:*)"),
        ("caminhao", None, False, "(caminhao:* | caminh:*)"),
        ("pao", None, False, "pao:*"),
        ("SUP-2026-0012", None, True, "SUP:* & 2026:* & 0012:*"),
        ("AEGIS-", None, True, "AEGIS:*"),
        ("#SUP-2025-0001", None, True, "SUP:* & 2025:* & 0001:*"),
        ("client-telemetry:b7d3a944", None, True, "client:* & telemetry:* & b7d3a944:*"),
        ("GF-Telemetria", None, False, "GF:* & Telemetria:*"),
        ("check-list", None, False, "check:* & list:*"),
        ("2026-0012", None, True, "2026:* & 0012:*"),
        ("1952", 1952, False, "1952:*"),
        ("#1952", 1952, False, "1952:*"),
        ("a & !b", None, False, "a:* & b:*"),
        ("%%", None, False, None),
    ],
)
def test_parse(term: str, ticket_id: int | None, is_reference: bool, tsquery: str | None) -> None:
    search = TicketSearch.parse(term)
    assert search is not None
    assert (search.ticket_id, search.is_reference, search.tsquery) == (
        ticket_id,
        is_reference,
        tsquery,
    )


def test_parse_blank_is_no_search() -> None:
    assert TicketSearch.parse("   ") is None
    assert TicketSearch.parse(None) is None


# ─── Where the term was found (search_match) ─────────────────────────────────


def _marked(match: dict) -> str:
    return "".join(f"[{s['text']}]" if s["match"] else s["text"] for s in match["snippet"])


@pytest.mark.asyncio
async def test_search_match_says_where_the_term_was_found(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    in_subject = await _ticket(db_session, source, "Manutenção corretiva", age_minutes=0)
    in_description = await _ticket(
        db_session,
        source,
        "Custos duplicados",
        description="Ao somar os custos de manutenções do mês, o total sai em dobro",
        age_minutes=1,
    )
    in_note = await _ticket(db_session, source, "Revisar regras", age_minutes=2)
    db_session.add_all(
        [
            TicketMessage(
                ticket_id=in_note.id,
                direction="inbound",
                author_name="Cliente",
                body="Mensagem antiga sobre manutencao",
                created_at=_BASE_TIME,
            ),
            TicketMessage(
                ticket_id=in_note.id,
                direction="outbound",
                author_name="Equipe",
                body="Deixar a fila de manutenção fora da regra",
                is_internal=True,
                created_at=_BASE_TIME + timedelta(days=1),
            ),
        ]
    )
    await db_session.commit()

    resp = await admin_client.get("/v1/tickets", params={"search": "manutencao"})
    by_id = {item["id"]: item["search_match"] for item in resp.json()["items"]}

    assert by_id[in_subject.id]["field"] == "subject"
    assert _marked(by_id[in_subject.id]) == "[Manutenção] corretiva"
    assert by_id[in_description.id]["field"] == "description"
    assert "[manutenções]" in _marked(by_id[in_description.id])
    # The latest matching message wins: here, the internal note.
    assert by_id[in_note.id]["field"] == "internal_note"
    assert "[manutenção]" in _marked(by_id[in_note.id])


@pytest.mark.asyncio
async def test_search_match_for_reference_and_no_search(
    admin_client: AsyncClient, db_session: AsyncSession, source: Source
) -> None:
    ticket = await _ticket(db_session, source, "Erro", external_id="SUP-2026-0042")

    resp = await admin_client.get("/v1/tickets", params={"search": "SUP-2026-0042"})
    assert resp.json()["items"][0]["search_match"] == {"field": "reference", "snippet": []}

    resp = await admin_client.get("/v1/tickets", params={"search": str(ticket.id)})
    match = {i["id"]: i["search_match"] for i in resp.json()["items"]}[ticket.id]
    assert match["field"] == "reference"

    resp = await admin_client.get("/v1/tickets")
    assert resp.json()["items"][0]["search_match"] is None


def test_split_highlighted() -> None:
    segments = split_highlighted("a \x02b\x03 c \x02d\x03")
    assert [(s.text, s.match) for s in segments] == [
        ("a ", False),
        ("b", True),
        (" c ", False),
        ("d", True),
    ]
    assert split_highlighted("") == []
