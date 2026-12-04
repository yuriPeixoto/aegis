"""What a ticket search term matches and how the results rank (ADR-015).

A term that looks like a reference (``SUP-2026-0012``, ``AEGIS-17``) is looked up in
``external_id`` only. Any other term is looked up in the text: full text over subject,
description and messages (accent-insensitive, Portuguese stemming, every word taken as
a prefix so a half-typed word still matches), an accent-insensitive substring of the
subject (everything the old ``ILIKE`` found), and a trigram match for typos in the
subject. A bare number is both: the ticket id, a piece of a reference, or text.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from sqlalchemy import (
    ColumnElement,
    Select,
    case,
    false,
    func,
    literal,
    literal_column,
    or_,
    select,
    union,
)

from app.core.search_schema import TS_CONFIG
from app.models.ticket import Ticket
from app.models.ticket_message import TicketMessage

_TICKET_ID = re.compile(r"#?(\d{1,9})")
# A reference: a prefix, a dash and at least one digit (SUP-2026-0012, AEGIS-17,
# client-telemetry:b7d3…), a bare prefix with its dash (SUP-, AEGIS-), or digits
# joined by dashes (2026-0012). A hyphenated word with no digit (check-list) is text.
_REFERENCE = re.compile(r"#?[A-Za-z][\w-]*-[\w:-]*\d[\w:-]*|[A-Za-z]{2,12}-|\d+(?:-\d+)+")
_WORD = re.compile(r"[^\W_]+")
# Longest first: "manutencoes" must lose "coes", not just "oes".
_NASAL_ENDINGS = ("coes", "cao", "oes", "aes", "ao")
_MIN_ROOT_LENGTH = 4
# Below this, trigram similarity matches almost anything.
MIN_TYPO_TERM_LENGTH = 4
EXACT_REFERENCE_BOOST = 2.0
# ts_rank_cd normalization 32: rank / (rank + 1), so text ranks stay below 1 and add up
# with the trigram similarity (0 to 1) on the same scale.
_RANK_NORMALIZATION = 32


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _strip_accents(word: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFD", word) if not unicodedata.combining(char)
    )


def _word_query(word: str) -> str:
    """One word as a prefix, or with its root when it ends in -ão/-ões/-ção/-ções.

    Unaccented, the Portuguese stemmer no longer folds those endings: "manutenção" and
    "manutenções" stem to manutenca and manutenco. The root (manuten:*) matches both.
    """
    plain = _strip_accents(word).lower()
    for ending in _NASAL_ENDINGS:
        root = plain.removesuffix(ending)
        if root != plain and len(root) >= _MIN_ROOT_LENGTH:
            return f"({word}:* | {root}:*)"
    return f"{word}:*"


def _prefix_tsquery(term: str) -> str | None:
    """'manut prev' → 'manut:* & prev:*'. Words only, so no tsquery syntax gets through."""
    words = _WORD.findall(term)
    if not words:
        return None
    return " & ".join(_word_query(word) for word in words)


@dataclass(frozen=True)
class TicketSearch:
    term: str
    ticket_id: int | None
    is_reference: bool
    tsquery: str | None

    @classmethod
    def parse(cls, raw: str | None) -> TicketSearch | None:
        term = (raw or "").strip()
        if not term:
            return None
        id_match = _TICKET_ID.fullmatch(term)
        return cls(
            term=term,
            ticket_id=int(id_match.group(1)) if id_match else None,
            is_reference=_REFERENCE.fullmatch(term) is not None,
            tsquery=_prefix_tsquery(term),
        )

    @property
    def looks_up_text(self) -> bool:
        return not self.is_reference

    @property
    def looks_up_reference(self) -> bool:
        return self.is_reference or self.ticket_id is not None

    def tsquery_expression(self) -> ColumnElement[str]:
        return func.to_tsquery(literal_column(f"'{TS_CONFIG}'::regconfig"), self.tsquery)

    def like_pattern(self) -> str:
        return f"%{_escape_like(self.term)}%"

    def _text_conditions(self) -> list[ColumnElement[bool]]:
        """Conditions on the tickets table itself (each one served by an index)."""
        conditions: list[ColumnElement[bool]] = [
            func.f_unaccent(Ticket.subject).ilike(
                func.f_unaccent(self.like_pattern()), escape="\\"
            ),
        ]
        if self.tsquery is not None:
            conditions.append(Ticket.search_vector.op("@@")(self.tsquery_expression()))
        if len(self.term) >= MIN_TYPO_TERM_LENGTH:
            conditions.append(self.typo_match())
        return conditions

    def typo_match(self) -> ColumnElement[bool]:
        """Trigram word similarity above pg_trgm.word_similarity_threshold (0.6)."""
        return func.f_unaccent(Ticket.subject).op("%>")(func.f_unaccent(self.term))

    def _reference_conditions(self) -> list[ColumnElement[bool]]:
        conditions: list[ColumnElement[bool]] = [
            Ticket.external_id.ilike(self.like_pattern(), escape="\\"),
        ]
        if self.ticket_id is not None:
            conditions.append(Ticket.id == self.ticket_id)
        return conditions

    def condition(self) -> ColumnElement[bool]:
        """``tickets.id IN (matching tickets UNION tickets of matching messages)``.

        Not one OR over the joined conditions: an EXISTS on the messages inside an OR
        keeps PostgreSQL from combining the indexes, and it scans every ticket. As a
        UNION, each branch uses its own index (BitmapOr over the ticket indexes, the
        GIN index on the messages).
        """
        ticket_conditions: list[ColumnElement[bool]] = []
        if self.looks_up_text:
            ticket_conditions.extend(self._text_conditions())
        if self.looks_up_reference:
            ticket_conditions.extend(self._reference_conditions())
        if not ticket_conditions:
            return false()
        # correlate(None): these are standalone subqueries with their own FROM, even
        # though the enclosing query selects from tickets too.
        branches: list[Select[int]] = [
            select(Ticket.id).where(or_(*ticket_conditions)).correlate(None)
        ]
        if self.looks_up_text and self.tsquery is not None:
            branches.append(
                select(TicketMessage.ticket_id)
                .where(TicketMessage.search_vector.op("@@")(self.tsquery_expression()))
                .correlate(None)
            )
        if len(branches) == 1:
            return Ticket.id.in_(branches[0])
        return Ticket.id.in_(union(*branches))

    def rank(self) -> ColumnElement[float]:
        """Higher is better: exact reference or id, then text relevance plus similarity."""
        score: ColumnElement[float] = literal(0.0)
        if self.looks_up_reference:
            score = score + case(
                (func.lower(Ticket.external_id) == self.term.lower(), EXACT_REFERENCE_BOOST),
                else_=0.0,
            )
            if self.ticket_id is not None:
                score = score + case(
                    (Ticket.id == self.ticket_id, EXACT_REFERENCE_BOOST), else_=0.0
                )
        if not self.looks_up_text:
            return score
        if self.tsquery is not None:
            query = self.tsquery_expression()
            message_rank = (
                select(
                    func.max(
                        func.ts_rank_cd(TicketMessage.search_vector, query, _RANK_NORMALIZATION)
                    )
                )
                .where(
                    TicketMessage.ticket_id == Ticket.id,
                    TicketMessage.search_vector.op("@@")(query),
                )
                .correlate(Ticket)
                .scalar_subquery()
            )
            score = (
                score
                + func.ts_rank_cd(Ticket.search_vector, query, _RANK_NORMALIZATION)
                + func.coalesce(message_rank, 0.0)
            )
        if len(self.term) < MIN_TYPO_TERM_LENGTH:
            return score
        # Only a similarity that passes the typo threshold counts: below it, short words
        # shared by chance ("o", "de") would outrank real text matches.
        similarity = func.word_similarity(
            func.f_unaccent(self.term), func.f_unaccent(Ticket.subject)
        )
        return score + case((self.typo_match(), similarity), else_=0.0)
