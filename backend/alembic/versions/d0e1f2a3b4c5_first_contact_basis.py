"""first contact basis

Records, on contacts and organizations, on what grounds an unsolicited
electronic first approach is lawful (§174 TKG 2021), where any consent came
from and when, and a hard "do not contact" flag (#125).

Expand only. The two NOT NULL columns get server defaults, so the previous
release, which does not know them, can still insert rows; every existing row
reads as postal_or_in_person_only and not do_not_contact — the safe assumption,
which disables its mailto: links until the operator records a basis.

Revision ID: d0e1f2a3b4c5
Revises: 4ad8ea232bbf
Create Date: 2026-12-04 10:00:00.000000

"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d0e1f2a3b4c5"
down_revision: str | Sequence[str] | None = "4ad8ea232bbf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("contacts", "organizations")


def _columns() -> tuple[sa.Column[Any], ...]:
    """Fresh Column objects per table: one cannot be attached to two."""
    return (
        sa.Column(
            "first_contact_basis",
            sa.String(),
            server_default="postal_or_in_person_only",
            nullable=False,
        ),
        sa.Column("consent_since", sa.Date(), nullable=True),
        sa.Column("consent_source", sa.String(), nullable=True),
        sa.Column("do_not_contact", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def upgrade() -> None:
    """Upgrade schema."""
    for table in TABLES:
        for column in _columns():
            op.add_column(table, column)


def downgrade() -> None:
    """Downgrade schema."""
    for table in TABLES:
        for column in reversed(_columns()):
            op.drop_column(table, column.name)
