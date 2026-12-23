"""create paperless handovers

A document's copy in Paperless-ngx: the state of the hand-over and the id it
got there. A table of its own so that the worker's writes leave the document's
version and updated_at alone.

Additive only: one new table, nothing the previous release reads or writes.
Nothing to backfill.

Revision ID: a7c2e9f4b1d8
Revises: d9a3c7e15b42
Create Date: 2026-12-22 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7c2e9f4b1d8"
down_revision: str | Sequence[str] | None = "d9a3c7e15b42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "paperless_handovers",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        # Plain text, as lead_candidates.status.
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("task_id", sa.String(), nullable=True),
        sa.Column("paperless_document_id", sa.Integer(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("outdated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("document_id"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("paperless_handovers")
