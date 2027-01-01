"""proposal field sources

Which web page each value of a research proposal is on (#707).

Expand only: one nullable column, which the previous release neither reads nor
writes. Nothing to backfill: earlier proposals have no page to name.

Revision ID: e3a7c1d5b9f2
Revises: c2f6a9d4e7b3
Create Date: 2026-12-30 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e3a7c1d5b9f2"
down_revision: str | Sequence[str] | None = "c2f6a9d4e7b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "agent_proposals",
        sa.Column("field_sources", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("agent_proposals", "field_sources")
