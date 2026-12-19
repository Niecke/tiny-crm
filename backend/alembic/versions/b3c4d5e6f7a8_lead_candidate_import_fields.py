"""lead candidate import fields

The import of the existing lead database (#532) needs a dedup key and the date a
company was contacted: `firmenbuch_number` (unique per user while set),
`domain` and `contacted_at`.

Expand only: three nullable columns and a partial unique index; the previous
release ignores them. Nothing to backfill.

Revision ID: b3c4d5e6f7a8
Revises: a9b0c1d2e3f4
Create Date: 2026-12-19 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b3c4d5e6f7a8"
down_revision: str | Sequence[str] | None = "a9b0c1d2e3f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("lead_candidates", sa.Column("firmenbuch_number", sa.String(), nullable=True))
    op.add_column("lead_candidates", sa.Column("domain", sa.String(), nullable=True))
    op.add_column(
        "lead_candidates", sa.Column("contacted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        "uq_lead_candidates_user_fn",
        "lead_candidates",
        ["user_id", "firmenbuch_number"],
        unique=True,
        postgresql_where=sa.text("firmenbuch_number IS NOT NULL"),
    )


def downgrade() -> None:
    """Downgrade schema. The three columns and what they held are lost."""
    op.drop_index(
        "uq_lead_candidates_user_fn",
        table_name="lead_candidates",
        postgresql_where=sa.text("firmenbuch_number IS NOT NULL"),
    )
    op.drop_column("lead_candidates", "contacted_at")
    op.drop_column("lead_candidates", "domain")
    op.drop_column("lead_candidates", "firmenbuch_number")
