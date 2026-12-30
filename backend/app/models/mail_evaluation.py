"""The AI evaluation of a filed mail (#549). The work is in app/jobs/mail_ai.py.

Bookkeeping like `ResearchRun`, not a record a person edits: no search, no
archive, no history. No mail content is kept here.
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MailEvaluation(Base):
    __tablename__ = "mail_evaluations"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    # Unique: a mail is evaluated once, whatever runs twice.
    inbound_mail_id: Mapped[UUID] = mapped_column(
        ForeignKey("inbound_mails.id", ondelete="CASCADE"), unique=True
    )
    # "pending", "done", "skipped" or "failed".
    status: Mapped[str] = mapped_column(String, default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    unusable_answers: Mapped[int] = mapped_column(default=0, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The model last asked.
    model: Mapped[str | None] = mapped_column(String)
    # No longer written, like `charged_at`: the cost of each request is a row of
    # `ai_usage` (#701). To be dropped in a later release.
    input_tokens: Mapped[int] = mapped_column(default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(default=0, server_default="0")
    cost_eur: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=0, server_default="0")
    proposal_count: Mapped[int] = mapped_column(default=0, server_default="0")
    charged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A fixed text, safe to show.
    error: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
