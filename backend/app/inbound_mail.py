"""Filing a mail as an interaction (#463, #602).

Mail reaches the user's private inbox address (app/auth/mail_inbox.py) by
BCC (sent mail) or by Gmail forwarding (incoming mail); Brevo's inbound
parsing receives it and posts it to the webhook (app/routers/inbound_mail.py),
which hands each mail to `file_mail`. The payload:
https://developers.brevo.com/docs/inbound-parse-webhooks

Who sent it decides what happens:

* Gmail's forwarding confirmation: its code and link are kept on the inbox
  for the account page, nothing is filed;
* one of the user's own addresses: filed as outbound;
* a live contact of the user: filed as inbound, unless the mail says it is
  automatic (out of office, newsletter, mailing list);
* anyone else: dropped, nothing is stored.

Nothing here logs an address, a token, a subject, a body, a code or a link.
"""

import hashlib
import json
import logging
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Annotated, Any, Literal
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

# Who Gmail's "confirm forwarding" mail comes from, and what is read of it. Only
# the confirm link (vf-) is matched, never the cancel link (uf-). A "](" ends
# the link: there a Markdown link's text stops and its target starts.
FORWARDING_SENDER = "forwarding-noreply@google.com"
_SUBJECT_CODE = re.compile(r"\(#([0-9]{6,12})\)")
_TEXT_CODE = re.compile(r"confirmation code:\s*([0-9]{6,12})(?![0-9])", re.IGNORECASE)
_CONFIRM_LINK = re.compile(
    r"https://(?:mail|mail-settings)\.google\.com/mail/vf-"
    r"(?:(?!\]\()[A-Za-z0-9\-._~%!$&*+,;=:@/?#\[\]])+"
)
# A "." or ".." path segment, also percent-encoded: a browser resolves it, and
# the link would open another page than it shows, such as the cancel link.
_DOT_SEGMENT = re.compile(r"/\.|%2e", re.IGNORECASE)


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
    # Name to value, or to a list of values when a header repeats.
    headers: dict[str, Any] | None = Field(default=None, alias="Headers")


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


def _is_automatic(mail: BrevoItem) -> bool:
    """Whether the headers name an auto-reply, a newsletter or a list mail,
    which must not count as a reply from a contact."""
    for name, value in (mail.headers or {}).items():
        header = name.strip().lower()
        if header in ("x-autoreply", "x-autorespond", "list-id"):
            return True
        values = value if isinstance(value, list) else [value]
        words = [str(v).partition(";")[0].strip().lower() for v in values]
        if header == "auto-submitted" and any(word != "no" for word in words):
            return True
        if header == "precedence" and {"auto_reply", "bulk", "list"} & set(words):
            return True
    return False


def _confirmation(mail: BrevoItem) -> tuple[str | None, str | None]:
    """The code and the confirm link of Gmail's forwarding confirmation."""
    bodies = [mail.text_body or "", mail.markdown_body or ""]
    code = _SUBJECT_CODE.search(mail.subject or "")
    for body in bodies:
        code = code or _TEXT_CODE.search(body)
    link = None
    for body in bodies:
        if found := _CONFIRM_LINK.search(body):
            link = found[0].rstrip(".,;:")
            break
    if link and (len(link) > MailInbox.forwarding_link.type.length or _DOT_SEGMENT.search(link)):
        link = None
    return code[1] if code else None, link


async def _store_confirmation(session: AsyncSession, user_id: UUID, mail: BrevoItem) -> None:
    """Keep the latest confirmation; a redelivery just writes it again."""
    code, link = _confirmation(mail)
    if code is None and link is None:
        logger.warning("Forwarding confirmation for user %s not readable", user_id)
        return
    await session.execute(
        update(MailInbox)
        .where(MailInbox.user_id == user_id)
        .values(forwarding_code=code, forwarding_link=link, forwarding_received_at=func.now())
    )
    logger.info("Forwarding confirmation stored for user %s", user_id)


async def _file_for(session: AsyncSession, inbox: MailInbox, user: User, mail: BrevoItem) -> None:
    own = {normalize_email(user.email), *inbox.senders}
    sender = normalize_email(mail.sender.address or "")
    if sender == FORWARDING_SENDER:
        await _store_confirmation(session, user.id, mail)
        return
    direction: Literal["inbound", "outbound"]
    if sender in own:
        direction = "outbound"
        recipients = [
            address
            for address in dict.fromkeys(_addresses(mail.to) + _addresses(mail.cc))
            if address not in own and not _on_inbox_domain(address)
        ]
        contact_ids = await _matching_contacts(session, user.id, recipients)
    else:
        # Dropped before anything is written: no trace of who sent it.
        if _is_automatic(mail):
            logger.info("Inbound mail for user %s skipped: automatic mail", user.id)
            return
        direction = "inbound"
        contact_ids = await _matching_contacts(session, user.id, [sender]) if sender else []
        if not contact_ids:
            logger.info("Inbound mail for user %s skipped: unknown sender", user.id)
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
    # The same shape and path as POST /interactions/ (#131).
    interaction = await apply_create(
        session,
        InteractionCreate(
            kind="email",
            direction=direction,
            done=True,
            subject=(mail.subject or "").strip() or NO_SUBJECT,
            notes=_notes(mail),
            occurred_at=_occurred_at(mail.sent_at),
            contact_ids=contact_ids,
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
