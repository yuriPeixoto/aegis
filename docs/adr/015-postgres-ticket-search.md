# ADR-015: Ticket search in PostgreSQL

**Status:** Accepted
**Date:** 2026-12-04

## Context

Until 1.10.0 the ticket search was `subject ILIKE '%term%' OR external_id ILIKE '%term%'`. It did not look at
the description or the messages, and it was accent-sensitive: in a Portuguese-speaking installation,
"manutencao" did not find "Manutenção". On a real database (about 1,700 tickets and 20,000 messages) the term
"manutenção" matched 52 subjects, while 95 more tickets had it in the description and 60 in the messages. The
`external_id` match also meant that a plain word such as "aegis" returned every internal ticket (`AEGIS-…`).
Results came back in queue order (open first, then priority, then newest), never by relevance.

The volume is small, and the rule for storage is PostgreSQL before any other store, until a pain has a name.
A search engine (Elasticsearch, Meilisearch) would add a service, a sync path and a failure mode for a few
thousand rows.

## Decision

1. **Extensions `unaccent` and `pg_trgm`**, created by a database superuser before the migration (both are
   trusted, so a database owner may create them too). Migration 049 runs `CREATE EXTENSION IF NOT EXISTS`,
   which is a no-op without privilege where they exist.
2. **Text search configuration `public.pt_unaccent`**: Portuguese with `unaccent` before the stemmer, so
   "Manutenção", "manutençao" and "manutencao" become the same lexeme.
3. **Generated `tsvector` columns**: `tickets.search_vector` (subject weight A, description weight B) and
   `ticket_messages.search_vector` (body weight C), each with a GIN index. `to_tsvector` with a constant
   configuration is immutable, so the columns are `GENERATED ALWAYS … STORED`: every write keeps them current,
   whatever the code path (ingest, bulk `UPDATE`, merge, scripts), with no trigger and no application code.
   Messages keep their own vector because a generated column cannot read another table.
4. **Trigram indexes**: `f_unaccent(subject)` (an immutable wrapper; `unaccent(text)` is only stable) and
   `external_id`, both `gin_trgm_ops`. They serve the accent-insensitive substring match on the subject, which
   keeps everything the old `ILIKE` found, the typo match (`%>`, word similarity 0.6), and substring matches on
   the reference.
5. **What a term matches** (`TicketSearch`): a term that looks like a reference (a prefix, a dash and a digit,
   such as `SUP-2026-0012`; or a bare prefix such as `AEGIS-`) is looked up in `external_id` only. Any other
   term is looked up in the text: full text over subject, description and messages, with every word as a
   prefix so a half-typed word matches; the subject substring; the subject typo match. A bare number is also
   the ticket id.
   The filter is `tickets.id IN (matching tickets UNION tickets of matching messages)`, not one `OR`: an
   `EXISTS` on the messages inside an `OR` keeps PostgreSQL from combining indexes and scans every ticket
   (about 39 ms on a copy of a real database), while the `UNION` lets each branch use its own index (about
   2 ms for the count).
6. **Plural of -ão words.** Unaccented, the Portuguese stemmer no longer folds -ção/-ções and -ão/-ões
   ("manutenção" → manutenca, "manutenções" → manutenco). The query adds the root of such a word as an
   alternative prefix (`manuten:*`).
7. **Ranking** (`sort=relevance`): exact reference or id first, then `ts_rank_cd` over the ticket and its best
   message (normalized to 0–1, the weights put subject over description over messages) plus the trigram
   similarity when it passes the threshold. The default order is unchanged; the inbox asks for relevance while
   a search term is present and lets the user switch back to queue order.
8. **Where the term was found** (`search_match` in the list response): for the page on screen only, the
   highlighted subject, or an excerpt from the description or the latest matching message or internal note,
   from `ts_headline`. Returned as segments (`text`, `match`), so clients mark matches without parsing markup.

## Consequences

- A change to `pt_unaccent` or to the vector expressions needs a migration that recreates the generated
  columns (and their backfill). Migration 049 keeps a frozen copy of the statements in
  `app.core.search_schema`.
- Adding the columns rewrites `tickets` and `ticket_messages` under an exclusive lock: seconds at this volume.
- Tests build the schema with `create_all`, so the conftest creates the extensions, the configuration and
  `f_unaccent` first.
- Hyphenated words without a digit (`check-list`) stay text; a reference with no digit and no trailing dash is
  searched as text.
- The stemmer is still imperfect on unaccented Portuguese; prefix matching, the -ão root and the substring and
  typo matches cover the common cases. Revisit only if users report misses.
