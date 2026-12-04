"""user ui theme

The look each account picks for the React client (#462): "classic", today's
design, or "new". See app/schemas/user.py.

The server default backfills every existing account as "classic". Expand
only: the previous release neither reads nor writes the column, and its
inserts get the default too.

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-04 12:00:00.000000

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
    op.add_column(
        "user",
        sa.Column("ui_theme", sa.String(length=16), nullable=False, server_default="classic"),
    )


def downgrade() -> None:
    """Downgrade schema.

    Every account is back to the classic look; the choice is lost.
    """
    op.drop_column("user", "ui_theme")
