"""stage probabilities

The operator's default win probability per stage in play (#120). See
app/models/stage_probability.py.

Nothing to backfill: a stage without a row uses the default recorded in the
repo (DEFAULT_STAGE_PROBABILITIES). Expand only: a new table, which the
previous release ignores.

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-04 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9d0e1f2a3b4"
down_revision: str | Sequence[str] | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "stage_probabilities",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("probability", sa.Integer(), nullable=False),
        sa.CheckConstraint("probability BETWEEN 0 AND 100", name="ck_stage_probabilities_range"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "stage"),
    )


def downgrade() -> None:
    """Downgrade schema.

    The operator's own defaults are gone; every deal falls back to the repo's.
    """
    op.drop_table("stage_probabilities")
