"""Who the letters are from (#591): the company, and each user's signature.

Configuration, not a record: no archive, no history, no version; the last save
wins. The column names are the `absender` keys of the letter template. No text
is length-limited here, because the seed from LETTER_SENDER copies values that
were never checked; the limits live in the request schemas.
"""

from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, SmallInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CompanySettings(Base):
    """The one company of this installation: a single row with id 1."""

    __tablename__ = "company_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_company_settings_single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    firma: Mapped[str] = mapped_column(String)
    # Who owns the company, for the footer. Not the letter's signer.
    firmeninhaber: Mapped[str | None] = mapped_column(String)
    adresse_zeile1: Mapped[str] = mapped_column(String)
    adresse_zeile2: Mapped[str] = mapped_column(String)
    ort_kurz: Mapped[str] = mapped_column(String)
    web: Mapped[str] = mapped_column(String)
    gisa: Mapped[str] = mapped_column(String)
    fn: Mapped[str] = mapped_column(String)
    gericht: Mapped[str] = mapped_column(String)
    tagline: Mapped[str] = mapped_column(String)
    # Overrides of the Art. 14 privacy notice; NULL is the built-in default.
    datenschutz_url: Mapped[str | None] = mapped_column(String)
    datenschutz_hinweis: Mapped[str | None] = mapped_column(String)
    datenschutz_hinweis_en: Mapped[str | None] = mapped_column(String)


class UserLetterSender(Base):
    """What one user's letters are signed with."""

    __tablename__ = "user_letter_senders"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    inhaber: Mapped[str] = mapped_column(String)
    rolle: Mapped[str] = mapped_column(String)
    email: Mapped[str] = mapped_column(String)
    termin_url: Mapped[str] = mapped_column(String)
