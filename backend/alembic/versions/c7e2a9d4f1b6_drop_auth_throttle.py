"""drop auth_throttle

The contract step of #245 (#606): the counters moved to the rate-limit store.
0.16 does not use the table, 0.15 reads and writes it.

The rows were expired throttle state, so nothing is copied. The downgrade
recreates the table empty.

Revision ID: c7e2a9d4f1b6
Revises: b5d1f8a2c7e3
Create Date: 2026-12-26 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c7e2a9d4f1b6"
down_revision: str | Sequence[str] | None = "b5d1f8a2c7e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_index(op.f("ix_auth_throttle_last_event_at"), table_name="auth_throttle")
    op.drop_table("auth_throttle")


def downgrade() -> None:
    """Downgrade schema.

    The table comes back empty.
    """
    op.create_table(
        "auth_throttle",
        sa.Column("key", sa.String(length=96), nullable=False),
        sa.Column("count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_index(
        op.f("ix_auth_throttle_last_event_at"), "auth_throttle", ["last_event_at"], unique=False
    )
