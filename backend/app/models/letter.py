from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, String, Text, func, text, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.audit import Versioned
from app.db import Base
from app.models.deal import Deal

# The frontmatter keys of a letter file, in the order they are written
# (`briefe/vorlage.md` of niecke-it-consulting), and the column each one fills.
LETTER_KEYS = (
    ("empfaenger_firma", "recipient_company"),
    ("empfaenger_ansprechpartner", "recipient_contact"),
    ("empfaenger_adresse", "recipient_address"),
    ("empfaenger_plz_ort", "recipient_city"),
    ("betreff", "subject"),
    ("datum", "letter_date"),
    ("sprache", "language"),
    ("qr_code", "qr_code"),
    ("qr_url", "qr_url"),
    ("erstellt_von", "created_by"),
)


class Letter(Versioned, Base):
    """A letter written on a deal (#535): Markdown with the fields of a letter file.

    Typed columns instead of one text blob, because the form, the import and the
    PDF all need the single fields. Variables such as the company or the
    salutation are resolved when the draft is created and stored as plain text;
    a letter never holds a placeholder.

    `Versioned` only, not `Record`: a letter is part of its deal, with no
    archive, search or change history of its own, and it goes with the deal.
    A letter with `sent_on` set is frozen.
    """

    __tablename__ = "letters"
    __table_args__ = (
        # The import's dedup key: the same file with the same date is found
        # again. Partial: letters written here have no file.
        Index(
            "uq_letters_user_source",
            "user_id",
            "source_file",
            "letter_date",
            unique=True,
            postgresql_where=text("source_file IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    # CASCADE: the letters are part of the deal and are erased with it.
    deal_id: Mapped[UUID] = mapped_column(ForeignKey("deals.id", ondelete="CASCADE"), index=True)

    recipient_company: Mapped[str] = mapped_column(String, default="", server_default="")
    recipient_contact: Mapped[str | None]
    recipient_address: Mapped[str | None]
    # Postcode and city in one line, as the letter prints it.
    recipient_city: Mapped[str | None]
    subject: Mapped[str] = mapped_column(String, default="", server_default="")
    # NULL is "the day it is printed", as in the generator.
    letter_date: Mapped[date | None] = mapped_column(Date)
    # "de" or "en"; NULL is German. Constrained by the schema.
    language: Mapped[str | None] = mapped_column(String(2))
    qr_code: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    qr_url: Mapped[str | None]
    created_by: Mapped[str | None]
    body: Mapped[str] = mapped_column(Text, default="", server_default="")

    # Set means sent, and read-only.
    sent_on: Mapped[date | None] = mapped_column(Date)
    # The `letter` interaction that records the sending. SET NULL: deleting the
    # entry from the log must not delete what was sent. Unique, so one
    # interaction belongs to one letter.
    interaction_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("interactions.id", ondelete="SET NULL"), unique=True
    )
    # The base name of the file a letter was imported from.
    source_file: Mapped[str | None]

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # selectin: every LetterRead carries the deal's title.
    deal: Mapped[Deal] = relationship(lazy="selectin")

    @property
    def deal_title(self) -> str:
        return self.deal.title

    @property
    def is_sent(self) -> bool:
        return self.sent_on is not None
