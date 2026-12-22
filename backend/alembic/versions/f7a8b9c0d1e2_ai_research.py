"""ai research

The settings and runs of AI research on contacts and organizations (#322), and
where a proposal came from, and from which run.

Expand only: the previous release neither reads nor writes the two new tables,
and its inserts into `agent_proposals` get the server default for `source`
and NULL for `research_run_id`.
Nothing to backfill: every existing proposal came from an agent.

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
Create Date: 2026-12-22 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f7a8b9c0d1e2"
down_revision: str | Sequence[str] | None = "e6f7a8b9c0d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "research_settings",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("api_base_url", sa.String(), nullable=False),
        sa.Column("model_name", sa.String(), nullable=False),
        sa.Column("api_key_sealed", sa.String(), nullable=True),
        sa.Column("search_provider", sa.String(), server_default="none", nullable=False),
        sa.Column("search_api_key_sealed", sa.String(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "research_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("focus", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="queued", nullable=False),
        sa.Column("proposal_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_research_runs_target",
        "research_runs",
        ["user_id", "target_type", "target_id", "created_at"],
    )
    op.create_index(
        "uq_research_runs_active",
        "research_runs",
        ["user_id", "target_type", "target_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.add_column(
        "agent_proposals",
        sa.Column("source", sa.String(), server_default="agent", nullable=False),
    )
    op.add_column("agent_proposals", sa.Column("research_run_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("agent_proposals", "research_run_id")
    op.drop_column("agent_proposals", "source")
    op.drop_index("uq_research_runs_active", table_name="research_runs")
    op.drop_index("ix_research_runs_target", table_name="research_runs")
    op.drop_table("research_runs")
    op.drop_table("research_settings")
