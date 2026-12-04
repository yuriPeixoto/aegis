"""job_runs and tickets.status_changed_at

Revision ID: 047
Revises: 046
Create Date: 2026-12-04 00:00:00.000000

- job_runs: one row per run of an aegis-worker job (ADR-014), read by the
  scheduler to know whether a job is due;
- tickets.status_changed_at: when the ticket entered its current status, kept
  by ticket_sync_hooks on every status change. Auto-close measures inactivity
  from it instead of last_synced_at, which every row update and every source
  sync renews.

Backfill: the latest status_changed event that moved the ticket into its
current status; without one, last_synced_at (never earlier than the real
moment, so auto-close can only start later, never sooner).

Only adds: the 1.10.0 code runs with it.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "047"
down_revision: str | None = "046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "job_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("job", sa.String(50), nullable=False),
        sa.Column("trigger", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint("status IN ('success', 'failed')", name="ck_job_runs_status"),
    )
    op.create_index("ix_job_runs_job_started_at", "job_runs", ["job", "started_at"])

    op.add_column(
        "tickets", sa.Column("status_changed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute(
        """
        UPDATE tickets t
        SET status_changed_at = COALESCE(
            (
                SELECT MAX(e.occurred_at)
                FROM ticket_events e
                WHERE e.ticket_id = t.id
                  AND e.event_type = 'status_changed'
                  AND COALESCE(e.payload ->> 'to', e.payload ->> 'new_status') = t.status
            ),
            t.last_synced_at
        )
        """
    )


def downgrade() -> None:
    op.drop_column("tickets", "status_changed_at")
    op.drop_index("ix_job_runs_job_started_at", table_name="job_runs")
    op.drop_table("job_runs")
