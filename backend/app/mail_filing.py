"""Filing a mail read from Gmail as an interaction (#463, #602, #622).

`file_message` decides from the headers alone, and asks Google for the body
only when the mail is to be filed:

* drafts, spam, trash, chats and automatic mail (out of office, newsletter,
  mailing list) are skipped;
* with the SENT label, which a forged From cannot give a mail: outbound, linked
  to every live contact in To, Cc or Bcc;
* otherwise inbound, linked to every live contact holding the From address;
* a mail that matches no contact stores nothing.

A mail is filed once per user, by its Message-ID (`inbound_mails`), which also
covers the mails Brevo delivered before.

Nothing here logs an address, a subject or a body.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime
from email.errors import MessageError
from email.header import decode_header, make_header
from email.utils import getaddresses
from html.parser import HTMLParser
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import sequences
from app.archive import live
from app.audit import record_update, snapshot
from app.auth.users import User
from app.email_match import normalize_email, same_email
from app.gmail_client import GmailClient
from app.models.contact import Contact
from app.models.filed_mail import InboundMail
from app.models.interaction import Interaction
from app.routers.interactions import apply_create
from app.schemas.interaction import InteractionCreate

logger = logging.getLogger(__name__)

MAX_NOTES = 50_000
TRUNCATED = "\n\n[truncated]"
NO_SUBJECT = "(no subject)"

SKIPPED_LABELS = frozenset({"DRAFT", "SPAM", "TRASH", "CHAT"})

# (lower-cased name, value), in the order of the mail; a name may repeat.
Headers = list[tuple[str, str]]


def _storable(value: str) -> str:
    """`value` without what Postgres cannot store: NUL characters and unpaired
    surrogates. Left in, such a mail would fail on every run."""
    return value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


# --- Headers ------------------------------------------------------------------


def _headers(part: dict[str, Any]) -> Headers:
    return [
        (str(h.get("name", "")).strip().lower(), str(h.get("value", "")))
        for h in part.get("headers") or []
    ]


def _first(headers: Headers, name: str) -> str:
    return next((value for header, value in headers if header == name), "")


def _addresses(headers: Headers, *names: str) -> list[str]:
    """The normalized addresses in those headers, in order, each once."""
    found = (
        normalize_email(_storable(address))
        for name, value in headers
        if name in names
        for address in _parsed(name, value)
    )
    return list(dict.fromkeys(address for address in found if "@" in address))


# The `<address>` a header ends with.
_TRAILING_ADDRESS = re.compile(r"<([^<>\s]+@[^<>\s]+)>\s*\Z")


def _parsed(name: str, value: str) -> list[str]:
    """The addresses in one header; none if it cannot be parsed. Anyone can send
    such a header (deeply nested comments or groups), and raising would stop
    every later run at this mail.

    The strict parser gives up on a whole header over one unquoted display name
    such as `[ACME] Bob`. Recipients are then read leniently: an extra token has
    to be a contact's address to matter. For From, where leniency would let a
    display name pass as the sender, only the trailing `<address>` counts."""
    try:
        found = [address for _, address in getaddresses([value])]
        if any("@" in address for address in found):
            return found
        if name == "from":
            trailing = _TRAILING_ADDRESS.search(value)
            return [trailing[1]] if trailing else []
        return [address for _, address in getaddresses([value], strict=False)]
    except (RecursionError, IndexError, ValueError, MessageError):
        return []


def _decoded(value: str) -> str:
    """A header with its RFC 2047 words decoded, if any are left in it."""
    if "=?" not in value:
        return value
    try:
        return str(make_header(decode_header(value)))
    except (LookupError, ValueError, MessageError):
        return value


def _is_automatic(headers: Headers) -> bool:
    """Whether the headers name an auto-reply, a newsletter or a list mail,
    which must not count as a reply from a contact."""
    for header, value in headers:
        if header in ("x-autoreply", "x-autorespond", "list-id"):
            return True
        word = value.partition(";")[0].strip().lower()
        if header == "auto-submitted" and word != "no":
            return True
        if header == "precedence" and word in ("auto_reply", "bulk", "list"):
            return True
    return False


# --- Text ---------------------------------------------------------------------

_BLOCK_TAGS = frozenset(
    "address article aside blockquote br dd div dl dt footer h1 h2 h3 h4 h5 h6 header hr li "
    "main nav ol p pre section table tr ul".split()
)
_SKIPPED_TAGS = frozenset({"script", "style", "title"})


class _PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping = max(self._skipping - 1, 0)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            # Line breaks in the source are not line breaks on the screen.
            self.parts.append(re.sub(r"\s+", " ", data))


def _html_to_text(html: str) -> str:
    parser = _PlainText()
    parser.feed(html)
    parser.close()
    # Split and joined, not matched by a pattern around the line breaks: that
    # takes quadratic time on a long run of spaces.
    text = "\n".join(" ".join(line.split()) for line in "".join(parser.parts).split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _leaves(part: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The parts of the mail itself, depth first; not those of a mail attached
    to it. No recursion: anyone can send a mail nested deeper than that goes."""
    waiting = [part]
    while waiting:
        part = waiting.pop()
        yield part
        if part.get("mimeType") != "message/rfc822":
            waiting.extend(reversed(part.get("parts") or []))


# Fetches the data of a part by its attachment id.
Fetch = Callable[[str], Awaitable[str | None]]


def _decode(part: dict[str, Any], data: str) -> str:
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        content_type = _first(_headers(part), "content-type")
        charset = re.search(r'charset\s*=\s*"?([A-Za-z0-9._:-]+)', content_type, re.IGNORECASE)
        try:
            return raw.decode(charset[1] if charset else "utf-8", errors="replace")
        # ValueError: codecs such as idna refuse errors="replace".
        except (LookupError, ValueError):
            return raw.decode("utf-8", errors="replace")


async def _body(payload: dict[str, Any], mime_type: str, fetch: Fetch) -> str | None:
    """The text of the first such part that is not an attachment."""
    for part in _leaves(payload):
        if part.get("mimeType") != mime_type or part.get("filename"):
            continue
        disposition = _first(_headers(part), "content-disposition")
        if disposition.strip().lower().startswith("attachment"):
            continue
        body = part.get("body") or {}
        data = body.get("data")
        # A large body has no data here, only an id to fetch it by.
        if not data and body.get("attachmentId"):
            data = await fetch(str(body["attachmentId"]))
        if data:
            return _decode(part, str(data))
    return None


async def _notes(payload: dict[str, Any], fetch: Fetch) -> str | None:
    """The text of the mail, never its HTML."""
    text = await _body(payload, "text/plain", fetch)
    if not (text and text.strip()):
        html = await _body(payload, "text/html", fetch)
        text = _html_to_text(html) if html else None
    if not (text and text.strip()):
        return None
    text = _storable(text)
    if len(text) > MAX_NOTES:
        return text[: MAX_NOTES - len(TRUNCATED)] + TRUNCATED
    return text


# --- Filing -------------------------------------------------------------------


def _occurred_at(internal_date: object) -> datetime:
    """When Gmail got the mail; now when that is unreadable or in the future,
    where the entry would show as a planned one."""
    now = datetime.now(UTC)
    try:
        when = datetime.fromtimestamp(int(str(internal_date)) / 1000, UTC)
    except (ValueError, OverflowError, OSError):
        return now
    return min(when, now)


def _hash(identity: list[str]) -> str:
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _message_keys(headers: Headers, gmail_id: str) -> list[str]:
    """The key this mail is claimed under, then those it may be filed under
    already: Brevo may have given the Message-ID without its angle brackets."""
    message_id = _storable(_first(headers, "message-id")).strip()
    if not message_id:
        return [_hash(["gmail", gmail_id])]
    keys = [_hash(["id", message_id])]
    if message_id.startswith("<") and message_id.endswith(">"):
        keys.append(_hash(["id", message_id[1:-1]]))
    return keys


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


async def _link(session: AsyncSession, user: User, record: InboundMail, contact_id: UUID) -> None:
    """Add `contact_id` to the interaction of a mail filed earlier, if that
    still exists and is live."""
    if record.interaction_id is None:
        return
    interaction = await session.get(Interaction, record.interaction_id)
    if interaction is None or interaction.archived_at is not None:
        return
    if any(c.id == contact_id for c in interaction.contacts):
        return
    contact = await session.get(Contact, contact_id)
    assert contact is not None, "it matched a moment ago"
    before = snapshot(interaction)
    interaction.contacts = [*interaction.contacts, contact]
    record_update(session, user, interaction, before)
    await session.flush()
    # As any change of an interaction's links does (routers/interactions.py).
    await sequences.stop_for_reply(session, user, interaction)


async def file_message(
    session: AsyncSession,
    user: User,
    own: set[str],
    client: GmailClient,
    access: str,
    message_id: str,
    *,
    contact: UUID | None = None,
) -> bool:
    """File the Gmail message `message_id`; True if that made an interaction.

    `own` are the user's own addresses, normalized. `contact` is given by the
    back-fill: a mail filed already gets linked to that contact as well. No
    commit; the claim and the interaction belong to one transaction.
    """
    meta = await client.headers(access, message_id)
    if meta is None:
        return False
    labels = set(meta.get("labelIds") or [])
    headers = _headers(meta.get("payload") or {})
    if labels & SKIPPED_LABELS or _is_automatic(headers):
        return False
    direction: Literal["inbound", "outbound"]
    if "SENT" in labels:
        direction = "outbound"
        addresses = [a for a in _addresses(headers, "to", "cc", "bcc") if a not in own]
    else:
        direction = "inbound"
        addresses = _addresses(headers, "from")
        if own.intersection(addresses):
            # Own address without SENT: forged, or nothing to learn from.
            return False
    contact_ids = await _matching_contacts(session, user.id, addresses)
    if not contact_ids:
        return False

    keys = _message_keys(headers, message_id)
    filed = select(InboundMail).where(
        InboundMail.user_id == user.id, InboundMail.message_key.in_(keys)
    )
    record = await session.scalar(filed.limit(1))
    if record is None:
        full = await client.message(access, message_id)
        if full is None:
            return False

        async def fetch(attachment_id: str) -> str | None:
            return await client.attachment(access, message_id, attachment_id)

        notes = await _notes(full.get("payload") or {}, fetch)
        # Claimed first: a concurrent run finds the row and files nothing.
        record_id = await session.scalar(
            insert(InboundMail)
            .values(user_id=user.id, message_key=keys[0])
            .on_conflict_do_nothing(index_elements=["user_id", "message_key"])
            .returning(InboundMail.id)
        )
        if record_id is not None:
            subject = _storable(_decoded(_first(headers, "subject"))).strip()
            # The same shape and path as POST /interactions/ (#131).
            interaction = await apply_create(
                session,
                InteractionCreate(
                    kind="email",
                    direction=direction,
                    done=True,
                    subject=subject or NO_SUBJECT,
                    notes=notes,
                    occurred_at=_occurred_at(full.get("internalDate")),
                    contact_ids=contact_ids,
                ),
                user,
            )
            await session.execute(
                update(InboundMail)
                .where(InboundMail.id == record_id)
                .values(interaction_id=interaction.id)
            )
            logger.info(
                "Mail filed for user %s with %d contact(s)", user.id, len(interaction.contacts)
            )
            return True
        record = await session.scalar(filed.limit(1))
    if record is not None and contact is not None and contact in contact_ids:
        await _link(session, user, record, contact)
    return False
