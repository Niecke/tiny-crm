"""AI research on contacts and organizations (#322).

Bookkeeping, not records a person edits, so both are plain `Base` like
`GoogleAccount`: no search, no archive, no history.

* `research_settings`: one row per user, the LLM and search provider they
  chose, with both keys sealed.
* `research_runs`: one row per "Research with AI" click, so the record page can
  say what became of it.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# A run in one of these states is still going to do something.
ACTIVE_STATUSES = ("queued", "running")


class ResearchSettings(Base):
    __tablename__ = "research_settings"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    api_base_url: Mapped[str] = mapped_column(String)
    model_name: Mapped[str] = mapped_column(String)
    # Fernet-sealed with RESEARCH_ENCRYPTION_KEY (app/research.py). NULL for an
    # endpoint that wants no key, such as a local Ollama.
    api_key_sealed: Mapped[str | None] = mapped_column(String)
    # "none" or "tavily".
    search_provider: Mapped[str] = mapped_column(String, default="none", server_default="none")
    search_api_key_sealed: Mapped[str | None] = mapped_column(String)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # The last use of these settings that failed (#605); both NULL after a good one.
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Safe to show: a ResearchError's text, never a key or a response body.
    last_error: Mapped[str | None] = mapped_column(String)


class ResearchRun(Base):
    __tablename__ = "research_runs"
    __table_args__ = (
        # "The newest run for this record", which the record page polls.
        Index("ix_research_runs_target", "user_id", "target_type", "target_id", "created_at"),
        # One run at a time per record, whatever two requests do side by side.
        Index(
            "uq_research_runs_active",
            "user_id",
            "target_type",
            "target_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    # "contact" or "organization". No foreign key, like AgentProposal.target_id.
    target_type: Mapped[str] = mapped_column(String)
    target_id: Mapped[UUID]
    focus: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="queued", server_default="queued")
    proposal_count: Mapped[int] = mapped_column(default=0, server_default="0")
    # Safe to show: never a key, a prompt or a provider's response body.
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
