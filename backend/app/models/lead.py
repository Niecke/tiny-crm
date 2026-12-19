from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.organization import Organization

# Free-form string columns constrained to the known set by the Pydantic schema —
# the same choice as Watch.kind and Capture.status.
LEAD_VERDICTS = ("hot", "warm", "watch", "not_a_fit")
LEAD_CATEGORIES = ("client", "partner")
LEAD_STATUSES = ("checked", "contacted", "dnc")
BLOCK_REASONS = ("objection", "deleted", "other")


class LeadCandidate(Base):
    """A company found by research or a lead-gen agent, not yet a relationship.

    Kept apart from `organizations` on purpose: an organization is somebody you
    deal with, a candidate is somebody you have only read about. Promoting one
    sets `promoted_organization_id`; nothing here creates that link yet.

    Plain `Base`, not `Record`: no archive, version or history until the write
    endpoints exist and decide whether they need them.
    """

    __tablename__ = "lead_candidates"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)

    company_name: Mapped[str]
    address: Mapped[str | None]
    postal_code: Mapped[str | None]
    city: Mapped[str | None] = mapped_column(index=True)
    industry: Mapped[str | None] = mapped_column(index=True)

    # Provenance is mandatory: GDPR Art. 14 requires saying where the data of a
    # person or company came from.
    source: Mapped[str]
    source_url: Mapped[str | None]
    collected_on: Mapped[date] = mapped_column(Date)

    score: Mapped[int | None] = mapped_column(
        CheckConstraint("score BETWEEN 0 AND 10", name="ck_lead_candidates_score")
    )
    # One of LEAD_VERDICTS / LEAD_CATEGORIES.
    verdict: Mapped[str | None] = mapped_column(String, index=True)
    category: Mapped[str | None] = mapped_column(String, index=True)
    entry_angle: Mapped[str | None] = mapped_column(Text)

    # One of LEAD_STATUSES.
    status: Mapped[str] = mapped_column(
        String, default="checked", server_default="checked", index=True
    )
    dnc_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dnc_note: Mapped[str | None]

    # SET NULL: deleting the organization must not delete the research behind it.
    promoted_organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), index=True
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    promoted_organization: Mapped[Organization | None] = relationship(lazy="selectin")

    @property
    def organization_name(self) -> str | None:
        """Denormalised for reads, so a list needs no second request."""
        org = self.promoted_organization
        return org.name if org is not None else None


class LeadBlock(Base):
    """A company that must never become a candidate again.

    Keyed by `app.leads.company_key`, so spelling and legal-form variants of a
    blocked name are blocked too. Not enforced by the database: write paths must
    call `app.leads.is_blocked` first.
    """

    __tablename__ = "lead_blocks"
    __table_args__ = (UniqueConstraint("user_id", "name_key", name="uq_lead_blocks_user_name_key"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    name_key: Mapped[str]
    company_name: Mapped[str]
    # One of BLOCK_REASONS.
    reason: Mapped[str] = mapped_column(String)
    blocked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    note: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
