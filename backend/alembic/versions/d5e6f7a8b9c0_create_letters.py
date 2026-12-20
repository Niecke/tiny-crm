"""create letters

The letters written on a deal (#535): Markdown with the fields of a letter
file, editable until they are marked as sent.

Additive only: one new table, nothing the previous release reads or writes.
Nothing to backfill.

Revision ID: d5e6f7a8b9c0
Revises: c4d5e6f7a8b9
Create Date: 2026-12-20 14:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5e6f7a8b9c0"
down_revision: str | Sequence[str] | None = "c4d5e6f7a8b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "letters",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("deal_id", sa.Uuid(), nullable=False),
        sa.Column("recipient_company", sa.String(), server_default="", nullable=False),
        sa.Column("recipient_contact", sa.String(), nullable=True),
        sa.Column("recipient_address", sa.String(), nullable=True),
        sa.Column("recipient_city", sa.String(), nullable=True),
        sa.Column("subject", sa.String(), server_default="", nullable=False),
        sa.Column("letter_date", sa.Date(), nullable=True),
        sa.Column("language", sa.String(length=2), nullable=True),
        sa.Column("qr_code", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("qr_url", sa.String(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("body", sa.Text(), server_default="", nullable=False),
        sa.Column("sent_on", sa.Date(), nullable=True),
        sa.Column("interaction_id", sa.Uuid(), nullable=True),
        sa.Column("source_file", sa.String(), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["deal_id"], ["deals.id"], ondelete="CASCADE"),
        # SET NULL: deleting the log entry must not delete what was sent.
        sa.ForeignKeyConstraint(["interaction_id"], ["interactions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("interaction_id"),
    )
    op.create_index(op.f("ix_letters_user_id"), "letters", ["user_id"], unique=False)
    op.create_index(op.f("ix_letters_deal_id"), "letters", ["deal_id"], unique=False)
    op.create_index(
        "uq_letters_user_source",
        "letters",
        ["user_id", "source_file", "letter_date"],
        unique=True,
        postgresql_where=sa.text("source_file IS NOT NULL"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("uq_letters_user_source", table_name="letters")
    op.drop_index(op.f("ix_letters_deal_id"), table_name="letters")
    op.drop_index(op.f("ix_letters_user_id"), table_name="letters")
    op.drop_table("letters")
