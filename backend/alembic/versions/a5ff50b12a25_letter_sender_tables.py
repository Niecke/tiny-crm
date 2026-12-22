"""company settings and per-user letter sender

Revision ID: a5ff50b12a25
Revises: c4e9a1f7b2d6
Create Date: 2026-12-22

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a5ff50b12a25"
down_revision: str | Sequence[str] | None = "c4e9a1f7b2d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Two new tables, which the previous release ignores. Not seeded here: the
    migrate Job has no LETTER_SENDER; the API does that at startup."""
    op.create_table(
        "company_settings",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("firma", sa.String(), nullable=False),
        sa.Column("firmeninhaber", sa.String(), nullable=True),
        sa.Column("adresse_zeile1", sa.String(), nullable=False),
        sa.Column("adresse_zeile2", sa.String(), nullable=False),
        sa.Column("ort_kurz", sa.String(), nullable=False),
        sa.Column("web", sa.String(), nullable=False),
        sa.Column("gisa", sa.String(), nullable=False),
        sa.Column("fn", sa.String(), nullable=False),
        sa.Column("gericht", sa.String(), nullable=False),
        sa.Column("tagline", sa.String(), nullable=False),
        sa.Column("datenschutz_url", sa.String(), nullable=True),
        sa.Column("datenschutz_hinweis", sa.String(), nullable=True),
        sa.Column("datenschutz_hinweis_en", sa.String(), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_company_settings_single_row"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "user_letter_senders",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("inhaber", sa.String(), nullable=False),
        sa.Column("rolle", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("termin_url", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )


def downgrade() -> None:
    op.drop_table("user_letter_senders")
    op.drop_table("company_settings")
