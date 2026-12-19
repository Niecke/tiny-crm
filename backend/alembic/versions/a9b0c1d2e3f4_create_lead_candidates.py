"""create lead candidates and lead blocks

Where companies found by research or a lead-gen agent are kept before they are
a relationship, apart from `organizations`, plus a per-user block list of
companies that must never be proposed again.

Additive only: two new tables, nothing the previous release reads or writes.
Nothing to backfill.

Revision ID: a9b0c1d2e3f4
Revises: f2a3b4c5d6e7
Create Date: 2026-12-18 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a9b0c1d2e3f4"
down_revision: str | Sequence[str] | None = "f2a3b4c5d6e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "lead_candidates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("company_name", sa.String(), nullable=False),
        sa.Column("address", sa.String(), nullable=True),
        sa.Column("postal_code", sa.String(), nullable=True),
        sa.Column("city", sa.String(), nullable=True),
        sa.Column("industry", sa.String(), nullable=True),
        # Mandatory provenance (GDPR Art. 14).
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("source_url", sa.String(), nullable=True),
        sa.Column("collected_on", sa.Date(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=True),
        # Plain text, constrained by the Pydantic schema — a native enum would
        # make adding a value an ALTER TYPE migration.
        sa.Column("verdict", sa.String(), nullable=True),
        sa.Column("category", sa.String(), nullable=True),
        sa.Column("entry_angle", sa.Text(), nullable=True),
        sa.Column("status", sa.String(), server_default="checked", nullable=False),
        sa.Column("dnc_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dnc_note", sa.String(), nullable=True),
        sa.Column("promoted_organization_id", sa.Uuid(), nullable=True),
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
        sa.CheckConstraint("score BETWEEN 0 AND 10", name="ck_lead_candidates_score"),
        # SET NULL: deleting the organization must not delete the research.
        sa.ForeignKeyConstraint(
            ["promoted_organization_id"], ["organizations.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in (
        "user_id",
        "city",
        "industry",
        "verdict",
        "category",
        "status",
        "promoted_organization_id",
    ):
        op.create_index(
            op.f(f"ix_lead_candidates_{column}"), "lead_candidates", [column], unique=False
        )

    op.create_table(
        "lead_blocks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name_key", sa.String(), nullable=False),
        sa.Column("company_name", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column(
            "blocked_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "name_key", name="uq_lead_blocks_user_name_key"),
    )
    op.create_index(op.f("ix_lead_blocks_user_id"), "lead_blocks", ["user_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_lead_blocks_user_id"), table_name="lead_blocks")
    op.drop_table("lead_blocks")
    for column in (
        "promoted_organization_id",
        "status",
        "category",
        "verdict",
        "industry",
        "city",
        "user_id",
    ):
        op.drop_index(op.f(f"ix_lead_candidates_{column}"), table_name="lead_candidates")
    op.drop_table("lead_candidates")
