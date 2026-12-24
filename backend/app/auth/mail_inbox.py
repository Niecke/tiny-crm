"""The mail inbox (#463): one private address per user to BCC sent mail to,
and to have Gmail forward incoming mail to (#602).

  <token>@<INBOUND_MAIL_DOMAIN>

* one random token per user, stored only as its SHA-256. Hex, not
  `token_urlsafe`: mail systems may change the case of an address, so the
  token is matched case-insensitively. 32 characters fit the 64-octet limit
  of a local part (RFC 5321 §4.5.3.1.1);
* accepted by the inbound webhook (app/inbound_mail.py) alone, where it
  names whose interactions a mail is filed under. It reads nothing;
* lives until replaced. "Replace address" replaces it, "Turn off" deletes
  it, and a password *reset* deletes it (app/auth/users.py);
* also holds the latest Gmail forwarding confirmation, which goes with the
  row when the address is replaced or turned off.
"""

import hashlib
import secrets
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, delete, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MailInbox(Base):
    """A user's inbox address. Deleted, not flagged, when turned off."""

    __tablename__ = "mail_inboxes"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    # SHA-256 hex of the lower-cased token; the token is never stored.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # The user's other own addresses, lower-cased. The account email always
    # counts and is not listed here.
    senders: Mapped[list[str]] = mapped_column(ARRAY(String), default=list, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Gmail's latest "confirm forwarding" mail; shown for a day.
    forwarding_code: Mapped[str | None] = mapped_column(String(16))
    forwarding_link: Mapped[str | None] = mapped_column(String(2048))
    forwarding_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InboundMail(Base):
    """A mail that has been filed, so that a second delivery files nothing.

    Holds no mail content. It outlives its interaction: deleting that must not
    let a redelivery bring it back.
    """

    __tablename__ = "inbound_mails"
    __table_args__ = (UniqueConstraint("user_id", "message_key"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    # SHA-256 hex, see app/inbound_mail.py.
    message_key: Mapped[str] = mapped_column(String(64))
    interaction_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("interactions.id", ondelete="SET NULL"), index=True
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


def new_inbox_token() -> str:
    return secrets.token_hex(16)


def hash_inbox_token(raw: str) -> str:
    return hashlib.sha256(raw.lower().encode()).hexdigest()


async def delete_inbox(db: AsyncSession, user_id: UUID) -> None:
    """Turn the inbox of `user_id` off; mail to its address is dropped from now on."""
    await db.execute(delete(MailInbox).where(MailInbox.user_id == user_id))
    await db.commit()
