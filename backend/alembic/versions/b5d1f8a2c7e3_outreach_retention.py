"""outreach retention: keep flag, anonymized deals, marks

The keep flag on organizations and contacts, the moment a deal was anonymized,
and the list of what is waiting for approval to be deleted (#596).

Additive only: three columns (nullable or with a server default) and one new
table, nothing the previous release reads or has to write. Nothing to backfill.

Revision ID: b5d1f8a2c7e3
Revises: a7c2e9f4b1d8
Create Date: 2026-12-23 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b5d1f8a2c7e3"
down_revision: str | Sequence[str] | None = "a7c2e9f4b1d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    for table in ("organizations", "contacts"):
        op.add_column(
            table,
            sa.Column("retention_keep", sa.Boolean(), server_default=sa.false(), nullable=False),
        )
    op.add_column("deals", sa.Column("anonymized_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "retention_marks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("contact_id", sa.Uuid(), nullable=True),
        sa.Column("deal_id", sa.Uuid(), nullable=True),
        sa.Column("marked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.CheckConstraint(
            "num_nonnulls(organization_id, contact_id, deal_id) = 1",
            name="ck_retention_marks_one_party",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["contact_id"], ["contacts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["deal_id"], ["deals.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id"),
        sa.UniqueConstraint("contact_id"),
        sa.UniqueConstraint("deal_id"),
    )
    op.create_index(
        op.f("ix_retention_marks_user_id"), "retention_marks", ["user_id"], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_retention_marks_user_id"), table_name="retention_marks")
    op.drop_table("retention_marks")
    op.drop_column("deals", "anonymized_at")
    for table in ("contacts", "organizations"):
        op.drop_column(table, "retention_keep")
