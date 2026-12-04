"""Database objects behind ticket search (ADR-015).

Migration 049 holds a frozen copy of these statements. A database superuser creates
the extensions before the migration runs (see docs/deploy.md); ``CREATE EXTENSION IF
NOT EXISTS`` is then a no-op that needs no privilege, and still creates them where the
migration user may (tests, CI, a database owner, since both extensions are trusted).

``pt_unaccent`` is the Portuguese configuration with ``unaccent`` before the stemmer:
"Manutenção", "manutençao" and "manutencao" all become the same lexeme. Passed as a
constant, ``to_tsvector('public.pt_unaccent', ...)`` is immutable, so the search vectors
are generated columns: every write keeps them current, with no trigger or application
code. ``f_unaccent`` is the immutable wrapper the trigram indexes need (``unaccent(text)``
is only stable, because it looks the dictionary up through ``search_path``).
"""

from __future__ import annotations

TS_CONFIG = "public.pt_unaccent"

EXTENSIONS_DDL: tuple[str, ...] = (
    "CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public",
    "CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public",
)

SEARCH_OBJECTS_DDL: tuple[str, ...] = (
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_ts_config c
            JOIN pg_namespace n ON n.oid = c.cfgnamespace
            WHERE n.nspname = 'public' AND c.cfgname = 'pt_unaccent'
        ) THEN
            CREATE TEXT SEARCH CONFIGURATION public.pt_unaccent (COPY = pg_catalog.portuguese);
            ALTER TEXT SEARCH CONFIGURATION public.pt_unaccent
                ALTER MAPPING FOR hword, hword_part, word
                WITH public.unaccent, pg_catalog.portuguese_stem;
        END IF;
    END
    $$
    """,
    """
    CREATE OR REPLACE FUNCTION public.f_unaccent(text) RETURNS text
        LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
        RETURN public.unaccent('public.unaccent'::regdictionary, $1)
    """,
)

TICKET_SEARCH_VECTOR_SQL = (
    f"setweight(to_tsvector('{TS_CONFIG}'::regconfig, coalesce(subject, '')), 'A') || "
    f"setweight(to_tsvector('{TS_CONFIG}'::regconfig, coalesce(description, '')), 'B')"
)
MESSAGE_SEARCH_VECTOR_SQL = (
    f"setweight(to_tsvector('{TS_CONFIG}'::regconfig, coalesce(body, '')), 'C')"
)
