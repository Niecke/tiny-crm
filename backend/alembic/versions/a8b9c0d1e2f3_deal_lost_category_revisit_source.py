"""lost category, revisit date and source on deals

Three nullable columns on `deals` (#118): `lost_category` (a closed set next to
the free-text `lost_reason`), `revisit_at` (when to look at a lost deal again)
and `source` (the same set as `contacts.source`).

Additive only, with no server default and no backfill: the previous release
never reads or writes them, so it keeps running while this one rolls out.
Existing lost deals keep a NULL category — guessing one from the free text
would invent data.

Revision ID: a8b9c0d1e2f3
Revises: b8c9d0e1f2a3
Create Date: 2026-12-04 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8b9c0d1e2f3"
down_revision: str | Sequence[str] | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_COLUMNS = (
    ("lost_category", sa.String()),
    ("revisit_at", sa.Date()),
    ("source", sa.String()),
)
# The briefing filters on revisit_at; win rate by source groups on source.
INDEXED = ("revisit_at", "source")


def upgrade() -> None:
    for column, column_type in NEW_COLUMNS:
        op.add_column("deals", sa.Column(column, column_type, nullable=True))
    for column in INDEXED:
        op.create_index(op.f(f"ix_deals_{column}"), "deals", [column], unique=False)


def downgrade() -> None:
    for column in INDEXED:
        op.drop_index(op.f(f"ix_deals_{column}"), table_name="deals")
    for column, _ in NEW_COLUMNS:
        op.drop_column("deals", column)
