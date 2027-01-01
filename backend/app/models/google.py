"""Google Contacts sync state (#232). The sync itself is app/google_sync.py.

Three tables, all bookkeeping — nothing here is a record a person edits:

* `google_accounts`: one connected Google account per user, with its sealed
  refresh token and where the last sync left off.
* `google_contact_links`: which CRM contact is which Google contact, and the
  values both sides agreed on at the last sync — the base of the three-way
  merge. One link is one live contact: it goes with the contact (CASCADE).
* `google_pending_deletes`: a Google contact whose CRM contact was erased. The
  contact row is gone by the time the sync runs, so the delete waits here.
"""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class GoogleAccount(Base):
    """The Google account a user connected, and the state of its sync."""

    __tablename__ = "google_accounts"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), unique=True)
    # The Google account's own address, shown on the account page and compared
    # on a reconnect: links made with another account do not carry over.
    email: Mapped[str] = mapped_column(String)
    # Fernet-sealed with GOOGLE_TOKEN_ENCRYPTION_KEY (app/google_sync.py).
    refresh_token_sealed: Mapped[str] = mapped_column(String)
    # The People API's incremental-sync cursor. NULL means the next pull reads
    # every contact.
    sync_token: Mapped[str | None] = mapped_column(String)
    # contactGroups/… of the sync label.
    label_resource_name: Mapped[str] = mapped_column(String)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Why the last run failed, without any contact data; NULL after a good run.
    last_error: Mapped[str | None] = mapped_column(String)
    # When `last_error` was set (#605).
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set once the owner has seen a dry run and confirmed it. No sync writes
    # anything before that.
    matching_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Fields both sides changed since the last sync, summed over every run.
    conflict_count: Mapped[int] = mapped_column(server_default="0", default=0)
    # The user turned sending mail on and Google granted it (#625).
    mail_sending: Mapped[bool] = mapped_column(server_default="false", default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GoogleContactLink(Base):
    """One CRM contact paired with one Google contact."""

    __tablename__ = "google_contact_links"
    # Per user: two users may connect the same Google account.
    __table_args__ = (UniqueConstraint("user_id", "resource_name"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    contact_id: Mapped[UUID] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"), unique=True
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    # Which Google account the pair belongs to. Disconnecting keeps the links,
    # so reconnecting the same account does not duplicate every contact; a
    # different account drops them.
    account_email: Mapped[str] = mapped_column(String)
    # people/c…
    resource_name: Mapped[str] = mapped_column(String)
    etag: Mapped[str | None] = mapped_column(String)
    # The mapped fields as each side held them after the last sync:
    # {"crm": {...}, "google": {...}}. Two halves rather than one, because a
    # side cannot always hold what the other has — an organization the CRM does
    # not know, a birthday without a year — and the merge must not read that
    # gap as a change. See app/google_mapping.py.
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GooglePendingDelete(Base):
    """A Google contact to delete on the next sync: its CRM contact was erased."""

    __tablename__ = "google_pending_deletes"
    __table_args__ = (UniqueConstraint("user_id", "resource_name"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    # The account the contact lives in; a reconnect to another drops the row.
    account_email: Mapped[str] = mapped_column(String)
    resource_name: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
