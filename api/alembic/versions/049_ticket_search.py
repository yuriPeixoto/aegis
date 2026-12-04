"""Ticket search: accent-insensitive full text and trigram indexes

Revision ID: 049
Revises: 048
Create Date: 2026-12-04

Run docs/deploy.md's extension step (unaccent, pg_trgm) as a superuser first. The
CREATE EXTENSION IF NOT EXISTS here is then a no-op that needs no privilege; where the
extensions are missing and the user may not create them, it fails before anything
changes. Adding the two generated columns rewrites tickets and ticket_messages (the
backfill), under an exclusive lock for the duration.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import TSVECTOR

# Frozen copies of app.core.search_schema as of this revision: a migration must not
# change when that module does.
_TS_CONFIG = "public.pt_unaccent"
_TICKET_SEARCH_VECTOR_SQL = (
    f"setweight(to_tsvector('{_TS_CONFIG}'::regconfig, coalesce(subject, '')), 'A') || "
    f"setweight(to_tsvector('{_TS_CONFIG}'::regconfig, coalesce(description, '')), 'B')"
)
_MESSAGE_SEARCH_VECTOR_SQL = (
    f"setweight(to_tsvector('{_TS_CONFIG}'::regconfig, coalesce(body, '')), 'C')"
)
_UPGRADE_DDL = (
    "CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public",
    "CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public",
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
_DOWNGRADE_DDL = (
    "DROP FUNCTION IF EXISTS public.f_unaccent(text)",
    "DROP TEXT SEARCH CONFIGURATION IF EXISTS public.pt_unaccent",
)

revision: str = "049"
down_revision: str | None = "048"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    for statement in _UPGRADE_DDL:
        op.execute(statement)

    op.add_column(
        "tickets",
        sa.Column(
            "search_vector",
            TSVECTOR(),
            sa.Computed(_TICKET_SEARCH_VECTOR_SQL, persisted=True),
            nullable=False,
        ),
    )
    op.add_column(
        "ticket_messages",
        sa.Column(
            "search_vector",
            TSVECTOR(),
            sa.Computed(_MESSAGE_SEARCH_VECTOR_SQL, persisted=True),
            nullable=False,
        ),
    )

    op.create_index(
        "ix_tickets_search_vector", "tickets", ["search_vector"], postgresql_using="gin"
    )
    op.create_index(
        "ix_ticket_messages_search_vector",
        "ticket_messages",
        ["search_vector"],
        postgresql_using="gin",
    )
    op.execute(
        "CREATE INDEX ix_tickets_subject_trgm ON tickets "
        "USING gin (public.f_unaccent(subject) gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX ix_tickets_external_id_trgm ON tickets USING gin (external_id gin_trgm_ops)"
    )


def downgrade() -> None:
    op.drop_index("ix_tickets_external_id_trgm", table_name="tickets")
    op.drop_index("ix_tickets_subject_trgm", table_name="tickets")
    op.drop_index("ix_ticket_messages_search_vector", table_name="ticket_messages")
    op.drop_index("ix_tickets_search_vector", table_name="tickets")
    op.drop_column("ticket_messages", "search_vector")
    op.drop_column("tickets", "search_vector")
    # The extensions stay: dropping them needs a superuser (docs/deploy.md has the SQL).
    for statement in _DOWNGRADE_DDL:
        op.execute(statement)
