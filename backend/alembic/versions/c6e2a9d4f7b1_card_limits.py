"""card limits

The limits on business-card scanning a superuser sets (#630). See
app/models/card_limits.py.

Nothing to backfill: with no row the defaults in app/card_limits.py apply.
Expand only: a new table, which the previous release ignores.

Revision ID: c6e2a9d4f7b1
Revises: c7e2a9d4f1b6
Create Date: 2026-12-26 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c6e2a9d4f7b1"
down_revision: str | Sequence[str] | None = "c7e2a9d4f1b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "card_limits",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("scans_per_window", sa.Integer(), nullable=False),
        sa.Column("imports_per_window", sa.Integer(), nullable=False),
        sa.Column("max_waiting_scans", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_card_limits_single_row"),
        sa.CheckConstraint(
            "scans_per_window >= 1 AND imports_per_window >= 1 AND max_waiting_scans >= 1",
            name="ck_card_limits_positive",
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    """Downgrade schema.

    The saved limits are gone; the defaults apply again.
    """
    op.drop_table("card_limits")
