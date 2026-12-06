"""link projects to deals

A project could not say which deal paid for it, so "how much of what I won
got delivered" had no answer (#119). One nullable FK, SET NULL: deleting the
deal must not delete the record of the work.

Nothing to backfill: projects predate deals, and internal work has none.
Expand only: a new nullable column, which the previous release ignores.

Revision ID: a8b9c0d1e2f3
Revises: 304ca8ea4cad
Create Date: 2026-12-04 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8b9c0d1e2f3"
down_revision: str | Sequence[str] | None = "304ca8ea4cad"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("projects", sa.Column("deal_id", sa.Uuid(), nullable=True))
    op.create_index(op.f("ix_projects_deal_id"), "projects", ["deal_id"], unique=False)
    op.create_foreign_key(
        "fk_projects_deal_id_deals",
        "projects",
        "deals",
        ["deal_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("fk_projects_deal_id_deals", "projects", type_="foreignkey")
    op.drop_index(op.f("ix_projects_deal_id"), table_name="projects")
    op.drop_column("projects", "deal_id")
