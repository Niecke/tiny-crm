"""Sending a mail to a contact through the user's own Gmail account (#625).

The mail is filed in the transaction that sends it: the interaction is written
first, so whatever can refuse it does so while nothing has gone out, and rolled
back if Google does not confirm the send. The claim in `inbound_mails`, by the
Gmail message id, keeps the mail sync from filing it a second time.

Nothing here logs an address, a subject or a text.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from email import policy
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import sequences
from app.archive import require_live
from app.auth.users import User
from app.db import one_at_a_time
from app.email_match import normalize_email
from app.gmail_client import GmailClient
from app.google_client import GoogleAuthError, PeopleClient
from app.google_sync import unseal
from app.mail_filing import filing_lock, gmail_key
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.filed_mail import InboundMail
from app.models.google import GoogleAccount
from app.models.interaction import Interaction
from app.routers.interactions import apply_create
from app.schemas.contact_mail import ContactMailCreate
from app.schemas.interaction import InteractionCreate

logger = logging.getLogger(__name__)


class SentNotFiled(RuntimeError):
    """The mail went out, but saving its interaction failed."""


def _sending_off() -> HTTPException:
    return HTTPException(
        status_code=409, detail="Turn on sending mail under Account → Google first"
    )


async def _require_still_on(session: AsyncSession, account_id: UUID) -> None:
    """Refuse if sending was turned off, or Google disconnected, since the
    request began. The row stays locked until the transaction ends, so either
    of those waits for a mail that is going out."""
    still_on = await session.scalar(
        select(GoogleAccount.mail_sending)
        .where(GoogleAccount.id == account_id)
        .with_for_update(read=True)
    )
    if not still_on:
        raise _sending_off()


def _address(address: str, name: str = "") -> Address:
    # A non-ASCII domain would go out as an encoded word, which is no address.
    if not address.isascii():
        raise ValueError("not ASCII")
    # An encoded word is decoded, and can turn one address into two.
    if "=?" in address:
        raise ValueError("encoded word")
    parsed = Address(display_name=name, addr_spec=address)
    if parsed.addr_spec != address:
        raise ValueError("would not be sent as written")
    return parsed


def build_message(sender_name: str, sender: str, to: str, subject: str, text: str) -> bytes:
    """The RFC 2822 message. Gmail adds the Message-ID. Raises ValueError or
    MessageError for an address that is none, such as two in one field."""
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = _address(sender, " ".join(sender_name.split()))
    message["To"] = _address(to)
    message["Subject"] = subject
    message["Date"] = datetime.now(UTC)
    message.set_content(text)
    return message.as_bytes()


def _own_address(contact: Contact, to: str) -> str:
    """The contact's stored address that is `to`."""
    wanted = normalize_email(to)
    for stored in (contact.email, contact.email_secondary):
        if stored and normalize_email(stored) == wanted:
            return stored.strip()
    raise HTTPException(status_code=422, detail="This is not an address of the contact")


def _require_may_email(contact: Contact) -> None:
    organization = contact.organization
    if sequences.email_allowed(contact, organization):
        return
    do_not_contact = contact.do_not_contact or (
        organization is not None and organization.do_not_contact
    )
    reason = (
        "Do not contact" if do_not_contact else "There is no basis for contacting them by email"
    )
    raise HTTPException(status_code=409, detail=reason)


async def send_to_contact(
    session: AsyncSession,
    user: User,
    contact: Contact,
    body: ContactMailCreate,
    people: PeopleClient,
    gmail: GmailClient,
) -> Interaction:
    """Send `body` to `contact`, which the caller has checked to be the user's,
    and file it; commits. Raises GoogleError when the mail certainly or, as
    SendUncertain, possibly did not go out."""
    # A rollback expires the objects; the log line must not load them again.
    user_id: UUID = user.id
    account = await session.scalar(select(GoogleAccount).where(GoogleAccount.user_id == user_id))
    if account is None or not account.mail_sending:
        raise _sending_off()
    require_live(contact, "Contact")
    _require_may_email(contact)
    to = _own_address(contact, body.to)
    if body.deal_id is not None:
        deal = await session.get(Deal, body.deal_id)
        if deal is None or deal.user_id != user_id:
            raise HTTPException(status_code=404, detail="Deal not found")
        require_live(deal, "Deal")
        if deal.anonymized_at is not None:
            raise HTTPException(status_code=409, detail="Deal is anonymized")
        # The deal's organization need not be the contact's.
        if deal.organization is not None and deal.organization.do_not_contact:
            raise HTTPException(status_code=409, detail="Do not contact")
    # The header would be sent decoded, and the interaction hold something else.
    if "=?" in body.subject:
        raise HTTPException(status_code=422, detail='The subject cannot contain "=?"')
    try:
        raw = build_message(user.name or "", account.email, to, body.subject, body.text)
    except (ValueError, MessageError, IndexError):
        raise HTTPException(status_code=422, detail="This is not a valid email address") from None

    refresh_token = unseal(account.refresh_token_sealed)
    if refresh_token is None:
        raise GoogleAuthError(
            "The stored Google authorization cannot be read (was "
            "GOOGLE_TOKEN_ENCRYPTION_KEY changed?) — reconnect Google"
        )
    access = await people.refresh(refresh_token)

    # Before any row is written: the mail sync takes it before it writes.
    await one_at_a_time(session, filing_lock(user_id))
    try:
        interaction = await apply_create(
            session,
            InteractionCreate(
                kind="email",
                direction="outbound",
                done=True,
                subject=body.subject,
                notes=body.text,
                occurred_at=datetime.now(UTC),
                contact_ids=[contact.id],
                deal_ids=[body.deal_id] if body.deal_id is not None else [],
                follow_up_days=body.follow_up_days,
            ),
            user,
        )
        # Read again: the calls and the wait above take time. Locked last, after
        # the rows the interaction writes.
        await _require_still_on(session, account.id)
        message_id = await gmail.send(access, raw)
    except BaseException:
        await session.rollback()
        raise
    try:
        session.add(
            InboundMail(
                user_id=user_id,
                message_key=gmail_key(message_id),
                interaction_id=interaction.id,
            )
        )
        await session.commit()
    except Exception as exc:
        # No traceback: the statement's parameters hold the mail.
        logger.error("A mail of user %s was sent but not filed: %s", user_id, type(exc).__name__)
        await session.rollback()
        raise SentNotFiled from None
    return interaction
