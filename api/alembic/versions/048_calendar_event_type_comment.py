"""calendar_events.type comment lists every event type

Revision ID: 048
Revises: 047
Create Date: 2026-12-04

Metadata only: the comment from 029 predates the deployment and task types.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "048"
down_revision: str | None = "047"
branch_labels: str | None = None
depends_on: str | None = None

_COLUMN = {"table_name": "calendar_events", "column_name": "type", "existing_type": sa.String(20)}


def upgrade() -> None:
    op.alter_column(
        **_COLUMN,
        existing_nullable=False,
        comment="on_call | training | deployment | task",
        existing_comment="on_call | training",
    )


def downgrade() -> None:
    op.alter_column(
        **_COLUMN,
        existing_nullable=False,
        comment="on_call | training",
        existing_comment="on_call | training | deployment | task",
    )
