"""mail inbox forwarding confirmation

The latest Gmail "confirm forwarding" mail received by a user's inbox address
(#602): its code, its link and when it arrived, shown on the account page for a
day. See app/inbound_mail.py.

Nothing to backfill: all three are empty until such a mail arrives. Expand
only: the previous release ignores the columns.

Revision ID: e3b8d5a2c6f1
Revises: a7c2e9f4b1d8
Create Date: 2026-12-23 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e3b8d5a2c6f1"
down_revision: str | Sequence[str] | None = "a7c2e9f4b1d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("mail_inboxes", sa.Column("forwarding_code", sa.String(length=16)))
    op.add_column("mail_inboxes", sa.Column("forwarding_link", sa.String(length=2048)))
    op.add_column("mail_inboxes", sa.Column("forwarding_received_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("mail_inboxes", "forwarding_received_at")
    op.drop_column("mail_inboxes", "forwarding_link")
    op.drop_column("mail_inboxes", "forwarding_code")
