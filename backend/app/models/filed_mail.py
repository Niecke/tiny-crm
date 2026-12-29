"""Which mails have been filed, and the table of the removed mail inbox."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class InboundMail(Base):
    """A mail that has been filed, so that it is never filed a second time:
    one read from Gmail (app/mail_filing.py), or one Brevo delivered before
    #622 replaced it.

    Holds no mail content. It outlives its interaction: deleting that must not
    let a later run bring it back.
    """

    __tablename__ = "inbound_mails"
    __table_args__ = (UniqueConstraint("user_id", "message_key"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    # SHA-256 hex of the Message-ID, see app/mail_filing.py.
    message_key: Mapped[str] = mapped_column(String(64))
    interaction_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("interactions.id", ondelete="SET NULL"), index=True
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MailInbox(Base):
    """Nothing uses this: the next release drops `mail_inboxes`. Until then the
    previous release still reads it, and the model has to match the schema."""

    __tablename__ = "mail_inboxes"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    senders: Mapped[list[str]] = mapped_column(ARRAY(String), default=list, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    forwarding_code: Mapped[str | None] = mapped_column(String(16))
    forwarding_link: Mapped[str | None] = mapped_column(String(2048))
    forwarding_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
