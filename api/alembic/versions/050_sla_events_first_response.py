"""SLA events and the first response clock

Revision ID: 050
Revises: 049
Create Date: 2026-12-04 00:00:00.000000

- sla_events: append-only history of each ticket's SLA clocks (started, paused,
  resumed, breached, stopped, due_overridden, first_response,
  first_response_breached), for metrics. One breach per ticket, kind and deadline
  (partial unique index);
- sla_policies.first_response_hours: target for the team's first public reply, in
  business hours. Null for every priority here: no first response clock until a
  target is set;
- tickets.first_response_due_at / first_response_at.

Backfill: first_response_at from the earliest public outbound message written by
an agent (author_user_id set, or a person's name: canned replies used to leave
author_user_id empty; automatic messages are signed "Aegis ..."). No deadline and
no events for existing tickets: their history is not rebuilt.

Only adds: the 1.10.0 code runs with it.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "050"
down_revision: str | None = "049"
branch_labels = None
depends_on = None

# Frozen copy of app.models.sla_event.SlaEventKind as of this revision
_KINDS = (
    "started",
    "paused",
    "resumed",
    "breached",
    "stopped",
    "due_overridden",
    "first_response",
    "first_response_breached",
)

_BACKFILL_FIRST_RESPONSE = """
UPDATE tickets AS t
SET first_response_at = first_reply.at
FROM (
    SELECT ticket_id, min(created_at) AS at
    FROM ticket_messages
    WHERE direction = 'outbound'
      AND NOT is_internal
      AND (author_user_id IS NOT NULL OR author_name NOT LIKE 'Aegis %')
    GROUP BY ticket_id
) AS first_reply
WHERE first_reply.ticket_id = t.id
  AND t.first_response_at IS NULL
"""


def upgrade() -> None:
    op.add_column("sla_policies", sa.Column("first_response_hours", sa.Integer(), nullable=True))
    op.add_column(
        "tickets",
        sa.Column("first_response_due_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "tickets",
        sa.Column("first_response_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "sla_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "ticket_id",
            sa.Integer(),
            sa.ForeignKey("tickets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN (" + ", ".join(f"'{kind}'" for kind in _KINDS) + ")",
            name="ck_sla_events_kind",
        ),
    )
    op.create_index("ix_sla_events_ticket_occurred", "sla_events", ["ticket_id", "occurred_at"])
    op.create_index("ix_sla_events_kind_occurred", "sla_events", ["kind", "occurred_at"])
    op.create_index(
        "uq_sla_events_breach",
        "sla_events",
        ["ticket_id", "kind", "due_at"],
        unique=True,
        postgresql_where=sa.text("kind IN ('breached', 'first_response_breached')"),
    )

    op.execute(_BACKFILL_FIRST_RESPONSE)


def downgrade() -> None:
    op.drop_index("uq_sla_events_breach", table_name="sla_events")
    op.drop_index("ix_sla_events_kind_occurred", table_name="sla_events")
    op.drop_index("ix_sla_events_ticket_occurred", table_name="sla_events")
    op.drop_table("sla_events")
    op.drop_column("tickets", "first_response_at")
    op.drop_column("tickets", "first_response_due_at")
    op.drop_column("sla_policies", "first_response_hours")
