"""deal tender fields

A public tender (Ausschreibung) is a deal with a hard submission deadline, a
procedure and a bid/no-bid verdict (#129). Folded into `deals` rather than a
table of its own: it shares the pipeline, the contacts and the documents.

Expand only. Every column is new and nullable, except `deal_kind`, whose
constant server default fills the existing rows as `direct` without a
backfill (a metadata-only change on Postgres 11+). The previous release does
not know these columns and never writes them, so it keeps running.

Revision ID: d0e1f2a3b4c5
Revises: a8b9c0d1e2f3
Create Date: 2026-12-04 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d0e1f2a3b4c5"
down_revision: str | Sequence[str] | None = "a8b9c0d1e2f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "deals",
        sa.Column("deal_kind", sa.String(), server_default="direct", nullable=False),
    )
    op.add_column("deals", sa.Column("cpv_type", sa.String(), nullable=True))
    op.add_column("deals", sa.Column("procedure", sa.String(), nullable=True))
    op.add_column(
        "deals", sa.Column("submission_deadline", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("deals", sa.Column("sme_suitable", sa.Boolean(), nullable=True))
    op.add_column("deals", sa.Column("consortium_allowed", sa.Boolean(), nullable=True))
    op.add_column("deals", sa.Column("multi_role", sa.Boolean(), nullable=True))
    op.add_column("deals", sa.Column("fit", sa.String(), nullable=True))
    op.add_column("deals", sa.Column("fit_reason", sa.String(), nullable=True))
    op.create_index(op.f("ix_deals_deal_kind"), "deals", ["deal_kind"], unique=False)
    op.create_index(
        op.f("ix_deals_submission_deadline"), "deals", ["submission_deadline"], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_deals_submission_deadline"), table_name="deals")
    op.drop_index(op.f("ix_deals_deal_kind"), table_name="deals")
    for column in (
        "fit_reason",
        "fit",
        "multi_role",
        "consortium_allowed",
        "sme_suitable",
        "submission_deadline",
        "procedure",
        "cpv_type",
        "deal_kind",
    ):
        op.drop_column("deals", column)
