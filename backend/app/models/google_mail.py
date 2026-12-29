"""Gmail reading state (#622). The run itself is app/gmail_sync.py.

Bookkeeping only, like the tables of the contacts sync: nothing here is a
record a person edits, and no mail content is kept.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class GoogleMailSync(Base):
    """A user whose mail is read. The row exists only while reading is on."""

    __tablename__ = "google_mail_syncs"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    # Disconnecting Google, or connecting another account, turns reading off.
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("google_accounts.id", ondelete="CASCADE"), unique=True
    )
    # Gmail's history cursor; NULL until the first run.
    history_id: Mapped[str | None] = mapped_column(String)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Why the last run failed, without any mail data; NULL after a good run.
    last_error: Mapped[str | None] = mapped_column(String)
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GoogleMailBackfill(Base):
    """A contact's address whose earlier mail has been filed."""

    __tablename__ = "google_mail_backfills"

    contact_id: Mapped[UUID] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), primary_key=True
    )
    # Normalized (app/email_match.py).
    address: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("google_mail_syncs.user_id", ondelete="CASCADE"), index=True
    )
    finished_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
