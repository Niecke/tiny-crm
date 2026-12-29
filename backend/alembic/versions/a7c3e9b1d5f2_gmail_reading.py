"""gmail reading

The state of reading a user's Gmail (#622). See app/models/google_mail.py.

Nothing to backfill: reading is off until a user turns it on.
Expand only: two new tables, which the previous release ignores.
`mail_inboxes` is still read by the previous release and stays.

Revision ID: a7c3e9b1d5f2
Revises: c6e2a9d4f7b1
Create Date: 2026-12-29 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7c3e9b1d5f2"
down_revision: str | Sequence[str] | None = "c6e2a9d4f7b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "google_mail_syncs",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("history_id", sa.String(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["account_id"], ["google_accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
        sa.UniqueConstraint("account_id"),
    )
    op.create_table(
        "google_mail_backfills",
        sa.Column("contact_id", sa.Uuid(), nullable=False),
        sa.Column("address", sa.String(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "finished_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["contact_id"], ["contacts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["google_mail_syncs.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("contact_id", "address"),
    )
    op.create_index(op.f("ix_google_mail_backfills_user_id"), "google_mail_backfills", ["user_id"])


def downgrade() -> None:
    """Downgrade schema.

    Mail reading is off for everyone afterwards; filed mails stay.
    """
    op.drop_index(op.f("ix_google_mail_backfills_user_id"), table_name="google_mail_backfills")
    op.drop_table("google_mail_backfills")
    op.drop_table("google_mail_syncs")
