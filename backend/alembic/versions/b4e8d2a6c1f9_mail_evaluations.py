"""mail evaluations

AI evaluation of filed mails (#549). See app/models/mail_evaluation.py.

Expand only: a new table and a nullable column, both of which the previous
release ignores. Nothing to backfill. A proposal with `source = "mail-ai"` is
one the previous release cannot read; see deploy/README.md before rolling back.

Revision ID: b4e8d2a6c1f9
Revises: a7c3e9b1d5f2
Create Date: 2026-12-29 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b4e8d2a6c1f9"
down_revision: str | Sequence[str] | None = "a7c3e9b1d5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "mail_evaluations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("inbound_mail_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("unusable_answers", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_eur", sa.Numeric(12, 6), server_default="0", nullable=False),
        sa.Column("proposal_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("charged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["inbound_mail_id"], ["inbound_mails.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("inbound_mail_id"),
    )
    op.create_index(op.f("ix_mail_evaluations_user_id"), "mail_evaluations", ["user_id"])
    op.add_column("agent_proposals", sa.Column("interaction_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "agent_proposals_interaction_id_fkey",
        "agent_proposals",
        "interactions",
        ["interaction_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        op.f("ix_agent_proposals_interaction_id"), "agent_proposals", ["interaction_id"]
    )


def downgrade() -> None:
    """Downgrade schema.

    The "mail-ai" proposals go: the previous release cannot read them.
    """
    op.execute("DELETE FROM agent_proposals WHERE source = 'mail-ai'")
    op.drop_index(op.f("ix_agent_proposals_interaction_id"), table_name="agent_proposals")
    op.drop_constraint("agent_proposals_interaction_id_fkey", "agent_proposals", type_="foreignkey")
    op.drop_column("agent_proposals", "interaction_id")
    op.drop_index(op.f("ix_mail_evaluations_user_id"), table_name="mail_evaluations")
    op.drop_table("mail_evaluations")
