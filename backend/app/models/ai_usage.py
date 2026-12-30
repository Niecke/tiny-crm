"""One request to a language model: what it cost and how it ended (#701).

Written by app/ai_usage.py. Bookkeeping like `ResearchRun`, not a record a
person edits: no search, no archive, no history. No prompt, answer, key or
error text is kept here.
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AiUsage(Base):
    __tablename__ = "ai_usage"
    __table_args__ = (
        CheckConstraint("status IN ('ok', 'error', 'timeout')", name="ck_ai_usage_status"),
        Index("ix_ai_usage_user_id_created_at", "user_id", "created_at"),
        Index("ix_ai_usage_created_at", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # NULL: a system job, or the user was deleted. The installation's totals stay.
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # "business_card", "research", "research_test" or "mail_evaluation".
    feature: Mapped[str] = mapped_column(String)
    # "anthropic", or the host of the base URL that was called.
    provider: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)
    # All input, the cached part included; output includes the reasoning. NULL
    # is "not reported", which is not 0.
    input_tokens: Mapped[int | None]
    cached_input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    reasoning_tokens: Mapped[int | None]
    # At the price of the day of the request; NULL without a price or tokens.
    cost_eur: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    status: Mapped[str] = mapped_column(String)
    duration_ms: Mapped[int]
    # What it was for. No foreign key, like AgentProposal.target_id.
    ref_type: Mapped[str | None] = mapped_column(String)
    ref_id: Mapped[UUID | None]
