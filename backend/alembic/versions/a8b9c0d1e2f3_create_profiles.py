"""create profiles and link tasks to them

Platform profiles and agency listings (#110): where the operator is listed,
with which status, rate and availability, and when it was last reviewed. Each
profile has one recurring review task, linked through the new
`tasks.profile_id`.

Nothing to backfill: there was nowhere a profile could previously have lived.
Expand only: a new table and a nullable column, both of which the previous
release ignores. The table gets its search index here too, the same
expression `app/models/search.py` builds for `/search` (see q7r8s9t0u1v2).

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

# The profile's search document, part by part, in the order the model lists
# them — copied from app/models/search.py so the index matches its query.
SEARCH_DOCUMENT = " || ' ' || ".join(
    f"coalesce({column}, '')"
    for column in ("name", "profile_url", "login", "availability", "notes")
)


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        # Plain text, constrained to the known values by the Pydantic schema —
        # a native enum would make adding a type an ALTER TYPE migration.
        sa.Column("type", sa.String(), server_default="agency", nullable=False),
        sa.Column("status", sa.String(), server_default="registered", nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("contact_id", sa.Uuid(), nullable=True),
        sa.Column("profile_url", sa.String(), nullable=True),
        sa.Column("login", sa.String(), nullable=True),
        sa.Column("day_rate", sa.Numeric(14, 2), nullable=True),
        sa.Column("currency", sa.String(length=3), server_default="EUR", nullable=False),
        sa.Column("availability", sa.String(), nullable=True),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column("last_reviewed_on", sa.Date(), nullable=True),
        sa.Column("last_contact_on", sa.Date(), nullable=True),
        # The review cadence, same rule set as tasks.recurrence_rule.
        sa.Column("recurrence_rule", sa.String(), nullable=False),
        sa.Column("recurrence_interval", sa.Integer(), server_default="1", nullable=False),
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
        # Every record table is archivable and versioned (app/archive.py).
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        # SET NULL: losing the agency or the recruiter must not lose the listing.
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["contact_id"], ["contacts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_profiles_user_id"), "profiles", ["user_id"], unique=False)
    op.create_index(op.f("ix_profiles_type"), "profiles", ["type"], unique=False)
    op.create_index(op.f("ix_profiles_status"), "profiles", ["status"], unique=False)
    op.create_index(
        op.f("ix_profiles_organization_id"), "profiles", ["organization_id"], unique=False
    )
    op.create_index(op.f("ix_profiles_contact_id"), "profiles", ["contact_id"], unique=False)
    # The column the list sorts on.
    op.create_index(
        op.f("ix_profiles_last_reviewed_on"), "profiles", ["last_reviewed_on"], unique=False
    )

    op.execute(
        f"CREATE INDEX ix_profiles_search ON profiles USING gin (({SEARCH_DOCUMENT}) gin_trgm_ops)"
    )

    # SET NULL: erasing a profile leaves the record of having reviewed it.
    op.add_column("tasks", sa.Column("profile_id", sa.Uuid(), nullable=True))
    op.create_index(op.f("ix_tasks_profile_id"), "tasks", ["profile_id"], unique=False)
    op.create_foreign_key(
        "fk_tasks_profile_id_profiles",
        "tasks",
        "profiles",
        ["profile_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("fk_tasks_profile_id_profiles", "tasks", type_="foreignkey")
    op.drop_index(op.f("ix_tasks_profile_id"), table_name="tasks")
    op.drop_column("tasks", "profile_id")

    op.execute("DROP INDEX IF EXISTS ix_profiles_search")
    op.drop_index(op.f("ix_profiles_last_reviewed_on"), table_name="profiles")
    op.drop_index(op.f("ix_profiles_contact_id"), table_name="profiles")
    op.drop_index(op.f("ix_profiles_organization_id"), table_name="profiles")
    op.drop_index(op.f("ix_profiles_status"), table_name="profiles")
    op.drop_index(op.f("ix_profiles_type"), table_name="profiles")
    op.drop_index(op.f("ix_profiles_user_id"), table_name="profiles")
    op.drop_table("profiles")
