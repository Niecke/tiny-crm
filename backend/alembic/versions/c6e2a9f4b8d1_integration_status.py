"""integration status: outcomes, worker reports, failure times

The last outcome of each integration, what each worker pool reports about
itself, and when a user's Google sync or AI research last failed (#605).

Additive only: two new tables and three nullable columns, nothing the previous
release reads or has to write. Nothing to backfill.

Revision ID: c6e2a9f4b8d1
Revises: c7e2a9d4f1b6
Create Date: 2026-12-26 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c6e2a9f4b8d1"
down_revision: str | Sequence[str] | None = "c7e2a9d4f1b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "integration_outcomes",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("last_ok_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=300), nullable=True),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_table(
        "worker_pool_reports",
        sa.Column("pool", sa.String(), nullable=False),
        sa.Column("queues", postgresql.ARRAY(sa.String()), nullable=False),
        sa.Column("concurrency", sa.Integer(), nullable=False),
        sa.Column("missing", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("pool"),
    )
    op.add_column(
        "google_accounts", sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "research_settings", sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("research_settings", sa.Column("last_error", sa.String(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("research_settings", "last_error")
    op.drop_column("research_settings", "last_failed_at")
    op.drop_column("google_accounts", "last_failed_at")
    op.drop_table("worker_pool_reports")
    op.drop_table("integration_outcomes")
