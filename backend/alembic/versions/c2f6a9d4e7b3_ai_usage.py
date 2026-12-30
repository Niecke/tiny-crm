"""ai usage

One row per request to a language model (#701). See app/models/ai_usage.py.

Expand only: a new table, which the previous release ignores. What mail
evaluations have cost so far is copied in, so the monthly cap, which now reads
this table, keeps counting it. Their old token and cost columns stay, unused.

Revision ID: c2f6a9d4e7b3
Revises: b4e8d2a6c1f9
Create Date: 2026-12-30 12:00:00.000000

"""

from collections.abc import Sequence
from urllib.parse import urlsplit

import sqlalchemy as sa

from alembic import op
from app.config import settings

# revision identifiers, used by Alembic.
revision: str = "c2f6a9d4e7b3"
down_revision: str | Sequence[str] | None = "b4e8d2a6c1f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "ai_usage",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("feature", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("cached_input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_eur", sa.Numeric(12, 6), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("ref_type", sa.String(), nullable=True),
        sa.Column("ref_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint("status IN ('ok', 'error', 'timeout')", name="ck_ai_usage_status"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ai_usage_user_id_created_at", "ai_usage", ["user_id", "created_at"])
    op.create_index("ix_ai_usage_created_at", "ai_usage", ["created_at"])
    # One row per evaluation, its attempts added up: they were not kept apart.
    # How long they took was not kept at all.
    op.execute(
        sa.text(
            """
            INSERT INTO ai_usage (
                id, user_id, created_at, feature, provider, model, input_tokens,
                output_tokens, cost_eur, status, duration_ms, ref_type, ref_id
            )
            SELECT
                e.id, e.user_id, coalesce(e.charged_at, e.created_at), 'mail_evaluation',
                :provider, coalesce(e.model, :model), e.input_tokens, e.output_tokens,
                e.cost_eur,
                CASE WHEN e.unusable_answers > 0 AND e.status <> 'done' THEN 'error' ELSE 'ok' END,
                0, CASE WHEN m.interaction_id IS NOT NULL THEN 'interaction' END,
                m.interaction_id
            FROM mail_evaluations e
            JOIN inbound_mails m ON m.id = e.inbound_mail_id
            WHERE e.input_tokens > 0 OR e.output_tokens > 0
            """
        ).bindparams(
            provider=urlsplit(settings.mail_ai_base_url).hostname or "unknown",
            model=settings.mail_ai_model,
        )
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_ai_usage_created_at", table_name="ai_usage")
    op.drop_index("ix_ai_usage_user_id_created_at", table_name="ai_usage")
    op.drop_table("ai_usage")
