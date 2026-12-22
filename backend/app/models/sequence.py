"""Outreach sequences (#548): a template, and a deal running through one.

A template is configuration, like StageProbability: no archive, no search, no
history. It is `Versioned` only so that two tabs editing it cannot overwrite
each other.

An enrollment copies what it needs from the template when it starts — name,
steps, end action — so editing or deleting the template never changes a
sequence that is already running. Only the current step has a task; finishing
it creates the next one (app/sequences.py).
"""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.audit import Versioned
from app.db import Base

END_ACTIONS = ("none", "lost")
ENROLLMENT_STATUSES = ("active", "completed", "replied", "advanced", "stopped")
END_REASONS = ("manual", "lost", "deal_archived", "do_not_contact")
STEP_STATUSES = ("pending", "open", "done", "skipped", "cancelled")
SKIP_REASONS = ("manual", "previous_skipped", "email_not_allowed")


class SequenceTemplate(Versioned, Base):
    """One user's reusable outreach sequence."""

    __tablename__ = "sequence_templates"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    name: Mapped[str]
    # A list of step objects (app/schemas/sequence.py: SequenceStep). Always
    # edited as a whole, so JSONB rather than a table. In-place changes to the
    # list are not tracked by SQLAlchemy: assign a new list.
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    # One of END_ACTIONS, constrained by the schema like Deal.stage.
    end_action: Mapped[str] = mapped_column(String, default="none", server_default="none")
    end_revisit_days: Mapped[int] = mapped_column(default=180, server_default="180")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SequenceEnrollment(Base):
    """A deal running through a sequence."""

    __tablename__ = "sequence_enrollments"
    __table_args__ = (
        Index("ix_sequence_enrollments_deal_id", "deal_id"),
        # At most one running sequence per deal, enforced by the database too.
        Index(
            "uq_sequence_enrollments_active_deal",
            "deal_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    deal_id: Mapped[UUID] = mapped_column(ForeignKey("deals.id", ondelete="CASCADE"))
    # SET NULL: deleting the template leaves the running copy alone.
    sequence_template_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("sequence_templates.id", ondelete="SET NULL")
    )
    # Copied from the template at the start.
    template_name: Mapped[str]
    end_action: Mapped[str] = mapped_column(String, default="none", server_default="none")
    end_revisit_days: Mapped[int] = mapped_column(default=180, server_default="180")
    # One of ENROLLMENT_STATUSES.
    status: Mapped[str] = mapped_column(String, default="active", server_default="active")
    # One of END_REASONS, set when the sequence ended as `stopped`.
    end_reason: Mapped[str | None] = mapped_column(String)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    steps: Mapped[list["SequenceEnrollmentStep"]] = relationship(
        lazy="selectin",
        order_by="SequenceEnrollmentStep.position",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class SequenceEnrollmentStep(Base):
    """One step of a running sequence, copied from the template."""

    __tablename__ = "sequence_enrollment_steps"
    __table_args__ = (UniqueConstraint("enrollment_id", "position"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    enrollment_id: Mapped[UUID] = mapped_column(
        ForeignKey("sequence_enrollments.id", ondelete="CASCADE")
    )
    # From 1.
    position: Mapped[int]
    offset_days: Mapped[int]
    channel: Mapped[str]
    # The unrendered template, placeholders and all.
    title: Mapped[str]
    note: Mapped[str | None]
    only_if_previous_done: Mapped[bool] = mapped_column(default=False, server_default="false")
    # One of STEP_STATUSES.
    status: Mapped[str] = mapped_column(String, default="pending", server_default="pending")
    # One of SKIP_REASONS, for a step that was skipped.
    skip_reason: Mapped[str | None] = mapped_column(String)
    # SET NULL: erasing the task leaves the record of the step.
    task_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
