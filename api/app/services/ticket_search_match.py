"""Where a search term was found in each ticket of a result page, with the excerpt.

Only for the page on screen: ``ts_headline`` reads the whole text, so it never runs
over the full result set. The subject comes back highlighted when the term is there;
otherwise the first place it was found (description, then the latest message or
internal note) comes back as a short excerpt. The excerpt is a list of segments, so a
client marks the matches without parsing markup.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import ColumnElement, SQLColumnExpression, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.search_schema import TS_CONFIG
from app.models.ticket import Ticket
from app.models.ticket_message import TicketMessage
from app.services.ticket_search import TicketSearch

MatchField = Literal["subject", "description", "message", "internal_note", "reference"]

# Control characters cannot appear in what people type, so they mark matches safely
# and ts_headline never confuses them with the text (it strips HTML-looking tags).
_START, _STOP = "\x02", "\x03"
_SUBJECT_OPTIONS = f"HighlightAll=true, StartSel={_START}, StopSel={_STOP}"
_EXCERPT_OPTIONS = (
    'MaxWords=18, MinWords=8, ShortWord=2, MaxFragments=1, FragmentDelimiter=" … ", '
    f"StartSel={_START}, StopSel={_STOP}"
)


@dataclass(frozen=True)
class SnippetSegment:
    text: str
    match: bool


@dataclass(frozen=True)
class SearchMatch:
    field: MatchField
    snippet: list[SnippetSegment]


def split_highlighted(headline: str) -> list[SnippetSegment]:
    """'a \\x02b\\x03 c' → [a , b (match),  c]."""
    segments: list[SnippetSegment] = []
    for index, chunk in enumerate(headline.split(_START)):
        if index == 0:
            text, rest = "", chunk
        else:
            text, _, rest = chunk.partition(_STOP)
        if text:
            segments.append(SnippetSegment(text=text, match=True))
        if rest:
            segments.append(SnippetSegment(text=rest, match=False))
    return segments


def _headline(
    text: SQLColumnExpression[Any], query: ColumnElement[str], options: str
) -> ColumnElement[str]:
    return func.ts_headline(literal_column(f"'{TS_CONFIG}'::regconfig"), text, query, options)


def _ts_match(text: SQLColumnExpression[Any], query: ColumnElement[str]) -> ColumnElement[bool]:
    vector = func.to_tsvector(literal_column(f"'{TS_CONFIG}'::regconfig"), func.coalesce(text, ""))
    return vector.op("@@")(query)


async def describe_matches(
    db: AsyncSession, search: TicketSearch, ticket_ids: Sequence[int]
) -> dict[int, SearchMatch]:
    if not ticket_ids:
        return {}
    if not search.looks_up_text:
        return {ticket_id: SearchMatch(field="reference", snippet=[]) for ticket_id in ticket_ids}
    if search.tsquery is None:
        # Nothing but punctuation: only the subject substring can have matched.
        return {ticket_id: SearchMatch(field="subject", snippet=[]) for ticket_id in ticket_ids}

    query = search.tsquery_expression()
    in_subject = or_(
        _ts_match(Ticket.subject, query),
        func.f_unaccent(Ticket.subject).ilike(func.f_unaccent(search.like_pattern()), escape="\\"),
        search.typo_match(),
    )
    page_rows = await db.execute(
        select(
            Ticket.id,
            in_subject.label("in_subject"),
            _headline(Ticket.subject, query, _SUBJECT_OPTIONS).label("subject_headline"),
            _ts_match(Ticket.description, query).label("in_description"),
        ).where(Ticket.id.in_(ticket_ids))
    )
    matches: dict[int, SearchMatch] = {}
    by_description: list[int] = []
    for row in page_rows:
        if row.in_subject:
            matches[row.id] = SearchMatch(
                field="subject", snippet=split_highlighted(row.subject_headline)
            )
        elif row.in_description:
            by_description.append(row.id)

    if by_description:
        description_rows = await db.execute(
            select(
                Ticket.id, _headline(Ticket.description, query, _EXCERPT_OPTIONS).label("excerpt")
            ).where(Ticket.id.in_(by_description))
        )
        for description_row in description_rows:
            matches[description_row.id] = SearchMatch(
                field="description", snippet=split_highlighted(description_row.excerpt)
            )

    remaining = [ticket_id for ticket_id in ticket_ids if ticket_id not in matches]
    if remaining:
        message_rows = await db.execute(
            select(
                TicketMessage.ticket_id,
                TicketMessage.is_internal,
                _headline(TicketMessage.body, query, _EXCERPT_OPTIONS).label("excerpt"),
            )
            .where(
                TicketMessage.ticket_id.in_(remaining),
                TicketMessage.search_vector.op("@@")(query),
            )
            .distinct(TicketMessage.ticket_id)
            .order_by(TicketMessage.ticket_id, TicketMessage.created_at.desc())
        )
        for message_row in message_rows:
            matches[message_row.ticket_id] = SearchMatch(
                field="internal_note" if message_row.is_internal else "message",
                snippet=split_highlighted(message_row.excerpt),
            )
    if search.looks_up_reference:
        # A number found nothing in the text: it matched the id or the reference.
        for ticket_id in ticket_ids:
            matches.setdefault(ticket_id, SearchMatch(field="reference", snippet=[]))
    return matches
