"""index filter columns

The contact list's remaining filters (source, country, works_with_freelancers)
and the task list scoped to one contact, which filters on contact_id and orders
by due_date (T31, #139).

Expand only: four new indexes, which the previous release ignores. Plain
CREATE INDEX, not CONCURRENTLY: the tables are single-user-sized, so the write
lock while each builds is brief.

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-05 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9d0e1f2a3b4"
down_revision: str | Sequence[str] | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONTACT_COLUMNS = ("source", "country", "works_with_freelancers")


def upgrade() -> None:
    """Upgrade schema."""
    for column in CONTACT_COLUMNS:
        op.create_index(op.f(f"ix_contacts_{column}"), "contacts", [column], unique=False)
    op.create_index("ix_tasks_contact_due", "tasks", ["contact_id", "due_date"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_tasks_contact_due", table_name="tasks")
    for column in reversed(CONTACT_COLUMNS):
        op.drop_index(op.f(f"ix_contacts_{column}"), table_name="contacts")
