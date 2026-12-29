from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.archive import Record
from app.db import Base
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.organization import Organization


class Note(Record, Base):
    """Free text, written in seconds, linked to someone now or later or never.

    Deliberately not an `Interaction(kind="note")`: an interaction has a time
    and a direction and feeds last-contact, keep-in-touch and retention rules,
    none of which a jotted line may move.
    """

    # The table keeps the name of the Inbox it replaced (#623). Copying into a
    # new one would leave a second copy of personal data behind that retention
    # erasure does not see, and would lose what the previous release writes
    # during a rollout.
    __tablename__ = "captures"

    # History is stored under the old name for the same reason: after an image
    # rollback the previous release rejects a row it does not know, and its
    # data export fails. The API says "note" (schemas/audit.py); the release
    # that drops the old columns renames the stored rows.
    audit_name = "capture"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)

    body: Mapped[str] = mapped_column("raw")

    # What the note is about. All optional, and SET NULL like every other link:
    # deleting the person must not delete what was written down.
    contact_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("contacts.id", ondelete="SET NULL"), index=True
    )
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), index=True
    )
    deal_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("deals.id", ondelete="SET NULL"), index=True
    )

    # The Inbox's columns: unused since 0.18, dropped in a later release. Still
    # mapped so `alembic check` stays clean and the previous release keeps
    # working. Nothing reads or writes them.
    name: Mapped[str | None]
    url: Mapped[str | None]
    note: Mapped[str | None]
    source: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="new", server_default="new", index=True)
    triaged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # selectin, not lazy: a list renders what each note is about.
    contact: Mapped[Contact | None] = relationship(lazy="selectin")
    organization: Mapped[Organization | None] = relationship(lazy="selectin")
    deal: Mapped[Deal | None] = relationship(lazy="selectin")

    @property
    def title(self) -> str:
        """The first line: what to call a note in a list."""
        return self.body.split("\n", 1)[0]

    @property
    def contact_name(self) -> str | None:
        """Denormalised for reads, so a list needs no second request."""
        return self.contact.name if self.contact is not None else None

    @property
    def organization_name(self) -> str | None:
        return self.organization.name if self.organization is not None else None

    @property
    def deal_title(self) -> str | None:
        return self.deal.title if self.deal is not None else None
