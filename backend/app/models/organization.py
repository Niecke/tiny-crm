from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Date, ForeignKey, String, false, func
from sqlalchemy.orm import Mapped, mapped_column

from app.archive import Record
from app.db import Base


class Organization(Record, Base):
    """A company a contact belongs to.

    Replaces the free-text `Contact.company`: two spellings of one customer used
    to be two companies, and nothing could be filed against the company itself.
    """

    __tablename__ = "organizations"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    name: Mapped[str]
    domain: Mapped[str | None]
    # The switchboard and the shared mailbox — info@, office@ — belong to the
    # company, not to any one person there.
    email: Mapped[str | None]
    phone: Mapped[str | None]
    address: Mapped[str | None]
    industry: Mapped[str | None]
    notes: Mapped[str | None]
    # Whether the shared mailbox may be written to unsolicited: §174 TKG
    # covers legal entities too, so office@ is not a free target. The same
    # four fields, default and rule as on Contact; see there.
    first_contact_basis: Mapped[str] = mapped_column(
        String, default="postal_or_in_person_only", server_default="postal_or_in_person_only"
    )
    consent_since: Mapped[date | None] = mapped_column(Date)
    consent_source: Mapped[str | None]
    do_not_contact: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # "Never list this for deletion" (app/retention.py).
    retention_keep: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
