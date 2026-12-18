"""proposal reserved ids

An agent's create proposal now reserves the id its record will get (#539), so
later proposals can refer to it and the owner approves a chain in one click:
`entity_id` holds the reserved id, `depends_on` the proposals a proposal builds
on. See app/models/proposal.py.

Nothing to backfill. Expand only: the previous release ignores both columns, and
the creates it writes leave `entity_id` NULL, which approval handles by letting
the record pick its own id.

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-18 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2a3b4c5d6e7"
down_revision: str | Sequence[str] | None = "e1f2a3b4c5d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("agent_proposals", sa.Column("entity_id", sa.Uuid(), nullable=True))
    op.add_column(
        "agent_proposals",
        sa.Column(
            "depends_on",
            postgresql.ARRAY(sa.Uuid()),
            server_default="{}",
            nullable=False,
        ),
    )
    op.create_index(
        "ix_agent_proposals_entity_id",
        "agent_proposals",
        ["entity_id"],
        unique=True,
        postgresql_where=sa.text("entity_id IS NOT NULL"),
    )


def downgrade() -> None:
    """Downgrade schema.

    Chains are lost: pending proposals keep their payloads, but references to
    reserved ids stop resolving. `invalid` rows stay, as a status the older code
    does not know but only displays.
    """
    op.drop_index(
        "ix_agent_proposals_entity_id",
        table_name="agent_proposals",
        postgresql_where=sa.text("entity_id IS NOT NULL"),
    )
    op.drop_column("agent_proposals", "depends_on")
    op.drop_column("agent_proposals", "entity_id")
