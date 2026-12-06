from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.archive import Record
from app.db import Base
from app.models.contact import Contact
from app.models.organization import Organization
from app.recurrence import RecurrenceRule, advance

# What kind of listing this is. Free-form column constrained to the known set by
# the Pydantic schema — same choice as Watch.kind and Deal.stage.
PROFILE_TYPES = ("agency", "job_board", "directory", "social", "partner_program")

# Where the listing stands on the platform. "deleted" records that the profile
# was removed *there*; erasing the CRM record is a separate, archive-first act.
PROFILE_STATUSES = (
    "registered",
    "cv_submitted",
    "framework_contract",
    "active_in_project",
    "paused",
    "outdated",
    "deleted",
)


class Profile(Record, Base):
    """A profile on a platform or a listing with an agency (#110).

    Where the operator is listed, with which rate and availability, and when
    that was last checked. Unlike a Watch, the review *is* a Task: a profile has
    exactly one review series, one open task at a time, so it does not bury the
    real follow-ups the way one task per watched source would.
    """

    __tablename__ = "profiles"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    name: Mapped[str]
    # One of PROFILE_TYPES.
    type: Mapped[str] = mapped_column(String, default="agency", server_default="agency", index=True)
    # One of PROFILE_STATUSES.
    status: Mapped[str] = mapped_column(
        String, default="registered", server_default="registered", index=True
    )

    # The agency as a company, and the recruiter there. SET NULL, like every
    # other link: losing the company must not lose the listing.
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), index=True
    )
    contact_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), index=True
    )

    profile_url: Mapped[str | None]
    # The email or username used to log in. Never a password: the CRM is not a
    # password manager, and the issue rules it out.
    login: Mapped[str | None]

    # What this platform currently states, so differences between agencies show
    # at a glance. Precision matches app.schemas.common.Money.
    day_rate: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3), default="EUR", server_default="EUR")
    # Free text on purpose: "from 01/2027, part-time, remote/Vienna" is what
    # the platforms themselves ask for.
    availability: Mapped[str | None]
    notes: Mapped[str | None]

    # Stamped when the review task is ticked done, or entered by hand for a
    # profile reviewed before it was filed. The list sorts on it.
    last_reviewed_on: Mapped[date | None] = mapped_column(Date, index=True)
    # Entered by hand for now; deriving it from interactions is a follow-up.
    last_contact_on: Mapped[date | None] = mapped_column(Date)

    # The review cadence, same rule set as tasks and watches.
    recurrence_rule: Mapped[str]
    recurrence_interval: Mapped[int] = mapped_column(default=1, server_default="1")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    organization: Mapped[Organization | None] = relationship(lazy="selectin")
    contact: Mapped[Contact | None] = relationship(lazy="selectin")

    @property
    def organization_name(self) -> str | None:
        """Denormalised for reads, so a profile list needs no second request."""
        return self.organization.name if self.organization is not None else None

    @property
    def contact_name(self) -> str | None:
        return self.contact.name if self.contact is not None else None

    @property
    def review_due_on(self) -> date:
        """When the next review is due: one cadence step after the last one.

        A profile never reviewed counts from the day it was filed, so a fresh
        listing is not overdue on day one.
        """
        anchor = self.last_reviewed_on
        if anchor is None:
            created = self.created_at or datetime.now(UTC)
            anchor = created.astimezone(UTC).date()
        moment = datetime(anchor.year, anchor.month, anchor.day, tzinfo=UTC)
        return advance(
            moment, cast(RecurrenceRule, self.recurrence_rule), self.recurrence_interval
        ).date()

    @property
    def overdue(self) -> bool:
        return self.review_due_on < datetime.now(UTC).date()
