"""keep in touch

An interval on a contact after which it is due on the keep-in-touch list, a
snooze date and the day the list's "stop" was used (#551).

Expand only: three nullable columns, no backfill. The previous release does not
know them and does not need them; NULL is "off" everywhere.

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
Create Date: 2026-12-21 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e6f7a8b9c0d1"
down_revision: str | Sequence[str] | None = "d5e6f7a8b9c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = (
    ("keep_in_touch_days", sa.Integer()),
    ("keep_in_touch_snoozed_until", sa.Date()),
    ("keep_in_touch_stopped_on", sa.Date()),
)


def upgrade() -> None:
    """Upgrade schema."""
    for name, type_ in COLUMNS:
        op.add_column("contacts", sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    for name, _ in reversed(COLUMNS):
        op.drop_column("contacts", name)
