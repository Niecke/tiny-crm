"""interaction direction

Who started an interaction: outbound, inbound or internal (#135).

Expand only: the server default fills every existing row with 'outbound' (all
entries so far were ones the operator made) and covers inserts from the
previous release, which doesn't know the column.

Revision ID: a8b9c0d1e2f3
Revises: b8c9d0e1f2a3
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a8b9c0d1e2f3"
down_revision: str | Sequence[str] | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "interactions",
        sa.Column("direction", sa.String(), server_default="outbound", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("interactions", "direction")
