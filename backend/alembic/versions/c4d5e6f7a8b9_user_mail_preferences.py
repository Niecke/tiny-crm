"""user mail preferences

Where each account's weekday briefing goes ("email", "slack" or "both"), and
whether the briefing and the Monday outreach digest are sent at all (#550).
See app/schemas/user.py.

The server defaults backfill every existing account: briefing by mail, both
mails on. Expand only: the previous release neither reads nor writes the
columns, and its inserts get the defaults too.

Revision ID: c4d5e6f7a8b9
Revises: b3c4d5e6f7a8
Create Date: 2026-12-20 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4d5e6f7a8b9"
down_revision: str | Sequence[str] | None = "b3c4d5e6f7a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "user",
        sa.Column("briefing_channel", sa.String(length=16), nullable=False, server_default="email"),
    )
    op.add_column(
        "user",
        sa.Column("briefing_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "user",
        sa.Column("weekly_digest_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    """Downgrade schema.

    The choices are lost; every account is back to the Slack-only briefing.
    """
    op.drop_column("user", "weekly_digest_enabled")
    op.drop_column("user", "briefing_enabled")
    op.drop_column("user", "briefing_channel")
