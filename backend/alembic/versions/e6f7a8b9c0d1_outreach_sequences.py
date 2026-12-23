"""outreach sequences

Configurable outreach sequences (#548): templates per user, and the enrollments
of deals in them with a copy of each step. See app/models/sequence.py.

Every existing user gets the default template, so the feature works on the
first visit. The default is a literal copy of app/sequences.py: migrations must
not import app code (tests/test_sequences.py checks the two are equal).

Expand only: three new tables, which the previous release ignores. A user it
creates meanwhile gets no default template and can add one by hand.

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
Create Date: 2026-12-21 10:00:00.000000

"""

import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e6f7a8b9c0d1"
down_revision: str | Sequence[str] | None = "d5e6f7a8b9c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_NAME = "Letter + LinkedIn"
DEFAULT_END_ACTION = "lost"
DEFAULT_REVISIT_DAYS = 180
DEFAULT_STEPS = [
    {
        "offset_days": 0,
        "channel": "letter",
        "title": "Send letter to {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
    {
        "offset_days": 10,
        "channel": "linkedin_request",
        "title": "Send LinkedIn request to {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
    {
        "offset_days": 3,
        "channel": "linkedin_message",
        "title": "Send LinkedIn message to {contact}",
        "note": None,
        "only_if_previous_done": True,
    },
    {
        "offset_days": 15,
        "channel": "letter",
        "title": "Send second letter with new content to {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
    {
        "offset_days": 17,
        "channel": "linkedin_message",
        "title": "Send LinkedIn message to {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
    {
        "offset_days": 45,
        "channel": "other",
        "title": "Final touch with {contact}",
        "note": None,
        "only_if_previous_done": False,
    },
]


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "sequence_templates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("steps", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("end_action", sa.String(), server_default="none", nullable=False),
        sa.Column("end_revisit_days", sa.Integer(), server_default="180", nullable=False),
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
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_sequence_templates_user_id"), "sequence_templates", ["user_id"], unique=False
    )

    op.create_table(
        "sequence_enrollments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("deal_id", sa.Uuid(), nullable=False),
        sa.Column("sequence_template_id", sa.Uuid(), nullable=True),
        sa.Column("template_name", sa.String(), nullable=False),
        sa.Column("end_action", sa.String(), server_default="none", nullable=False),
        sa.Column("end_revisit_days", sa.Integer(), server_default="180", nullable=False),
        sa.Column("status", sa.String(), server_default="active", nullable=False),
        sa.Column("end_reason", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["deal_id"], ["deals.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["sequence_template_id"], ["sequence_templates.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_sequence_enrollments_user_id"), "sequence_enrollments", ["user_id"], unique=False
    )
    op.create_index("ix_sequence_enrollments_deal_id", "sequence_enrollments", ["deal_id"])
    op.create_index(
        "uq_sequence_enrollments_active_deal",
        "sequence_enrollments",
        ["deal_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "sequence_enrollment_steps",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("enrollment_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("offset_days", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("only_if_previous_done", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("status", sa.String(), server_default="pending", nullable=False),
        sa.Column("skip_reason", sa.String(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["enrollment_id"], ["sequence_enrollments.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("enrollment_id", "position"),
    )
    op.create_index(
        op.f("ix_sequence_enrollment_steps_task_id"),
        "sequence_enrollment_steps",
        ["task_id"],
        unique=False,
    )

    # The default template for every account that exists now.
    connection = op.get_bind()
    templates = sa.table(
        "sequence_templates",
        sa.column("id", sa.Uuid()),
        sa.column("user_id", sa.Uuid()),
        sa.column("name", sa.String()),
        sa.column("steps", postgresql.JSONB()),
        sa.column("end_action", sa.String()),
        sa.column("end_revisit_days", sa.Integer()),
    )
    user_ids = connection.execute(sa.text('SELECT id FROM "user"')).scalars().all()
    if user_ids:
        op.bulk_insert(
            templates,
            [
                {
                    "id": uuid.uuid4(),
                    "user_id": user_id,
                    "name": DEFAULT_NAME,
                    "steps": DEFAULT_STEPS,
                    "end_action": DEFAULT_END_ACTION,
                    "end_revisit_days": DEFAULT_REVISIT_DAYS,
                }
                for user_id in user_ids
            ],
        )


def downgrade() -> None:
    """Downgrade schema.

    Templates and every running sequence are gone. The tasks they created stay
    as plain tasks.
    """
    op.drop_table("sequence_enrollment_steps")
    op.drop_table("sequence_enrollments")
    op.drop_table("sequence_templates")
