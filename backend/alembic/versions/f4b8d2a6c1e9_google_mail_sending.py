"""google accounts: sending mail

Whether the user turned on sending mail through Gmail (#625).

Additive only: one NOT NULL column with a server default, so the previous
release ignores it and its inserts get the default. Nothing to backfill.

Revision ID: f4b8d2a6c1e9
Revises: e3a7c1d5b9f2
Create Date: 2027-01-01 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4b8d2a6c1e9"
down_revision: str | Sequence[str] | None = "e3a7c1d5b9f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "google_accounts",
        sa.Column("mail_sending", sa.Boolean(), server_default="false", nullable=False),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("google_accounts", "mail_sending")
