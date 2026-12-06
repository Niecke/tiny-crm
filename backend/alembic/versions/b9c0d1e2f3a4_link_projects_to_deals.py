"""link projects to deals

A project could not say which deal paid for it, so "how much of what I won
got delivered" had no answer (#119). One nullable FK, SET NULL: deleting the
deal must not delete the record of the work.

Nothing to backfill: projects predate deals, and internal work has none.
Expand only: a new nullable column, which the previous release ignores.

Re-id'd from a8b9c0d1e2f3 after it collided with interaction_direction (#483).
upgrade() is idempotent in case a database already applied it under the old id.

Revision ID: b9c0d1e2f3a4
Revises: a8b9c0d1e2f3
Create Date: 2026-12-04 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b9c0d1e2f3a4"
down_revision: str | Sequence[str] | None = "a8b9c0d1e2f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema (idempotent)."""
    op.execute("ALTER TABLE projects ADD COLUMN IF NOT EXISTS deal_id UUID")
    op.execute("CREATE INDEX IF NOT EXISTS ix_projects_deal_id ON projects (deal_id)")
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'fk_projects_deal_id_deals'
            ) THEN
                ALTER TABLE projects
                    ADD CONSTRAINT fk_projects_deal_id_deals
                    FOREIGN KEY (deal_id) REFERENCES deals (id) ON DELETE SET NULL;
            END IF;
        END $$
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("fk_projects_deal_id_deals", "projects", type_="foreignkey")
    op.drop_index(op.f("ix_projects_deal_id"), table_name="projects")
    op.drop_column("projects", "deal_id")
