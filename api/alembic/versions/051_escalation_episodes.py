"""Escalation episodes, internal tickets per rule, notification payload

Revision ID: 051
Revises: 050
Create Date: 2026-12-04 00:00:00.000000

- ticket_escalations.state_key: the state a rule warned about (the last real
  activity, the SLA deadline, the last assignment). The rule warns once per state;
  a ticket that stays put gets no new note. Existing rows keep it null: a null row
  triggered after the state began counts as already warned (no burst of notes on
  the first run);
- escalation_rules.include_internal: whether the rule looks at internal tickets
  (AEGIS-...). Off for the "no update" rules (internal tickets are the team's own
  backlog), on for the others, as before;
- notifications.payload: data of a notification that is not about one ticket (the
  weekly digest of stalled tickets).

Only adds: the 1.10.0 code runs with it.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "051"
down_revision: str | None = "050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ticket_escalations", sa.Column("state_key", sa.String(100), nullable=True))
    op.add_column(
        "escalation_rules",
        sa.Column("include_internal", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute(
        "UPDATE escalation_rules SET include_internal = true WHERE trigger_type <> 'no_update'"
    )
    op.add_column("notifications", sa.Column("payload", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("notifications", "payload")
    op.drop_column("escalation_rules", "include_internal")
    op.drop_column("ticket_escalations", "state_key")
