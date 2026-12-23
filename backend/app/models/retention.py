"""Outreach data waiting for the operator's approval to be deleted (#596).

`app.retention` decides what is due; a row here only records that it was found
and whether the deletion was approved. It names no one: ids and dates.

Plain `Base`, not `Record`, like `AgentProposal`: a queue entry, not a record a
person edits.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class RetentionMark(Base):
    """One party due for deletion: an organization with everything attached, a
    contact without an organization, or a deal with neither."""

    __tablename__ = "retention_marks"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(organization_id, contact_id, deal_id) = 1",
            name="ck_retention_marks_one_party",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), unique=True
    )
    contact_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), unique=True
    )
    deal_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("deals.id", ondelete="CASCADE"), unique=True
    )
    marked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set when the operator approved the deletion; the erase job reads it.
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Why the last erase failed, in a fixed sentence without any personal data.
    error: Mapped[str | None] = mapped_column(String)
