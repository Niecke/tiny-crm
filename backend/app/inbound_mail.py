"""Filing a sent mail as an interaction (#463).

The user puts their private inbox address (app/auth/mail_inbox.py) in BCC;
Brevo's inbound parsing receives it and posts it to the webhook
(app/routers/inbound_mail.py), which hands each mail to `file_mail`. The
payload: https://developers.brevo.com/docs/inbound-parse-webhooks

Nothing here logs an address, a token, a subject or a body.
"""

import hashlib
import json
import logging
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import live
from app.auth.mail_inbox import InboundMail, MailInbox, hash_inbox_token
from app.auth.users import User
from app.config import settings
from app.email_match import normalize_email, same_email
from app.models.contact import Contact
from app.routers.interactions import apply_create
from app.schemas.interaction import InteractionCreate

logger = logging.getLogger(__name__)

MAX_NOTES = 50_000
TRUNCATED = "\n\n[truncated]"
NO_SUBJECT = "(no subject)"


def _storable(value: str) -> str:
    """`value` without what Postgres cannot store: NUL characters and unpaired
    surrogates. Left in, such a mail would fail every time it is redelivered."""
    return value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


Text = Annotated[str, AfterValidator(_storable)]


class Mailbox(BaseModel):
    address: Text | None = Field(default=None, alias="Address")


class BrevoItem(BaseModel):
    """What is read of one parsed mail; every other field is ignored."""

    message_id: Text | None = Field(default=None, alias="MessageId")
    sender: Mailbox = Field(alias="From")
    to: list[Mailbox] | None = Field(default=None, alias="To")
    cc: list[Mailbox] | None = Field(default=None, alias="Cc")
    # The envelope (RCPT TO), where a BCC'd address shows up. Brevo's field
    # table says mailboxes, its sample payload says plain strings.
    recipients: list[Text | Mailbox] = Field(alias="Recipients")
    sent_at: Text | None = Field(default=None, alias="SentAtDate")
    subject: Text | None = Field(default=None, alias="Subject")
    text_body: Text | None = Field(default=None, alias="RawTextBody")
    markdown_body: Text | None = Field(default=None, alias="ExtractedMarkdownMessage")


def _addresses(mailboxes: list[Mailbox] | None) -> list[str]:
    """The normalized addresses, in order, each once."""
    found = (normalize_email(box.address or "") for box in mailboxes or [])
    return list(dict.fromkeys(address for address in found if address))


def _on_inbox_domain(address: str) -> bool:
    domain = normalize_email(settings.inbound_mail_domain or "")
    return address.rpartition("@")[2] == domain


def _token_hashes(mail: BrevoItem) -> list[str]:
    """The hashed local part of every envelope recipient on the inbox domain."""
    hashes = []
    for recipient in mail.recipients:
        raw = recipient if isinstance(recipient, str) else recipient.address or ""
        address = normalize_email(raw)
        local, at, _domain = address.rpartition("@")
        if at and local and _on_inbox_domain(address):
            hashes.append(hash_inbox_token(local))
    return hashes


def _message_key(mail: BrevoItem) -> str:
    """What makes two deliveries the same mail: its Message-ID, else what it says."""
    message_id = (mail.message_id or "").strip()
    identity = (
        ["id", message_id]
        if message_id
        else [
            "content",
            _addresses([mail.sender]),
            mail.sent_at,
            mail.subject,
            _addresses(mail.to),
            _addresses(mail.cc),
        ]
    )
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _occurred_at(sent_at: str | None) -> datetime:
    """The Date header; now when it is missing, unreadable or in the future,
    where the entry would show as a planned one."""
    now = datetime.now(UTC)
    try:
        when = parsedate_to_datetime(sent_at or "")
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        when = when.astimezone(UTC)
    except (ValueError, TypeError, OverflowError, IndexError):
        return now
    return min(when, now)


def _notes(mail: BrevoItem) -> str | None:
    """The text of the mail, never its HTML."""
    for body in (mail.markdown_body, mail.text_body):
        if body and body.strip():
            if len(body) > MAX_NOTES:
                return body[: MAX_NOTES - len(TRUNCATED)] + TRUNCATED
            return body
    return None


async def _matching_contacts(
    session: AsyncSession, user_id: UUID, addresses: list[str]
) -> list[UUID]:
    """The user's live contacts holding one of `addresses`, in recipient order."""
    found: dict[UUID, None] = {}
    for address in addresses:
        rows = await session.scalars(
            select(Contact.id)
            .where(
                Contact.user_id == user_id,
                live(Contact),
                or_(
                    same_email(Contact.email, address),
                    same_email(Contact.email_secondary, address),
                ),
            )
            .order_by(Contact.id)
        )
        found.update(dict.fromkeys(rows))
    return list(found)


async def _file_for(session: AsyncSession, inbox: MailInbox, user: User, mail: BrevoItem) -> None:
    own = {normalize_email(user.email), *inbox.senders}
    sender = normalize_email(mail.sender.address or "")
    if sender not in own:
        logger.warning("Inbound mail for user %s skipped: not one of their senders", user.id)
        return
    await session.execute(
        update(MailInbox).where(MailInbox.user_id == user.id).values(last_used_at=func.now())
    )
    # Claimed first: a second delivery, even a concurrent one, finds the row
    # and files nothing. Both go in one transaction.
    record_id = await session.scalar(
        insert(InboundMail)
        .values(user_id=user.id, message_key=_message_key(mail))
        .on_conflict_do_nothing(index_elements=["user_id", "message_key"])
        .returning(InboundMail.id)
    )
    if record_id is None:
        logger.info("Inbound mail for user %s skipped: already filed", user.id)
        return
    recipients = [
        address
        for address in dict.fromkeys(_addresses(mail.to) + _addresses(mail.cc))
        if address not in own and not _on_inbox_domain(address)
    ]
    # The same shape and path as POST /interactions/ (#131).
    interaction = await apply_create(
        session,
        InteractionCreate(
            kind="email",
            direction="outbound",
            done=True,
            subject=(mail.subject or "").strip() or NO_SUBJECT,
            notes=_notes(mail),
            occurred_at=_occurred_at(mail.sent_at),
            contact_ids=await _matching_contacts(session, user.id, recipients),
        ),
        user,
    )
    await session.execute(
        update(InboundMail).where(InboundMail.id == record_id).values(interaction_id=interaction.id)
    )
    logger.info(
        "Inbound mail filed for user %s with %d contact(s)", user.id, len(interaction.contacts)
    )


async def file_mail(session: AsyncSession, mail: BrevoItem) -> None:
    """File `mail` for every inbox among its envelope recipients. No commit."""
    hashes = _token_hashes(mail)
    inboxes = (
        await session.execute(
            select(MailInbox, User)
            .join(User, MailInbox.user_id == User.id)
            .where(MailInbox.token_hash.in_(hashes))
            .order_by(MailInbox.user_id)
        )
    ).all()
    if not inboxes:
        logger.info("Inbound mail skipped: no inbox among its recipients")
    for inbox, user in inboxes:
        if not user.is_active:
            logger.info("Inbound mail for user %s skipped: account inactive", user.id)
            continue
        await _file_for(session, inbox, user, mail)
