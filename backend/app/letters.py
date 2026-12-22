"""Letters (#535): the file format, the prefill of a new draft and the lookup of
the interaction that records a sending.

The format is the one of `briefe/vorlage.md` in niecke-it-consulting, which that
repository's generator turns into a PDF: a block of `key: value` lines between
two `---` lines, then the Markdown body. It is read here the way the generator
reads it (`parse_markdown_brief`, `frontmatter_value`), without a YAML library:
one key per line, an optional pair of quotes, an optional trailing `# comment`.

A parsed letter written out again gives the same bytes, so a letter downloaded
from here is a letter the generator reads. Comments inside a file are not kept.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.interaction import (
    Interaction,
    interaction_contacts,
    interaction_deals,
    interaction_organizations,
)
from app.models.letter import LETTER_KEYS, Letter
from app.schemas.letter import BODY_MAX, LINE_MAX

if TYPE_CHECKING:
    from app.models.deal import Deal

LANGUAGES = ("de", "en")

# What a new draft starts with. These are the generator's own defaults, so a
# letter left as it is reads like the ones written by hand so far.
SALUTATION = {"de": "Sehr geehrte Damen und Herren,", "en": "Dear Sir or Madam,"}
CLOSING = {"de": "Mit besten Grüßen aus Wien,", "en": "Best regards,"}
CONTACT_LINE = {"de": "z. H. {name}", "en": "Attn. {name}"}

_KEY_TO_FIELD = dict(LETTER_KEYS)
_REQUIRED_TEXT = ("empfaenger_firma", "betreff")


class LetterFormatError(ValueError):
    """The text is not a letter file; the message says what is wrong with it."""


@dataclass
class ParsedLetter:
    """The content of one letter file, under the names of the `Letter` columns."""

    recipient_company: str
    subject: str
    letter_date: date
    body: str
    recipient_contact: str | None = None
    recipient_address: str | None = None
    recipient_city: str | None = None
    language: str | None = None
    qr_code: bool = True
    qr_url: str | None = None
    created_by: str | None = None


def frontmatter_value(raw: str) -> str:
    """A value without its quotes and without a trailing `# comment`.

    `#` starts a comment only at the start of the value or after whitespace, and
    only when whitespace or the end follows: `Ticket #42` stays whole.
    """
    value = raw.strip()
    quoted = re.fullmatch(r"(['\"])(.*)\1(\s+#.*)?", value)
    if quoted:
        return quoted.group(2)
    return re.sub(r"(^|\s+)#(\s.*)?$", "", value).strip("\"'")


_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(.*)\Z", re.DOTALL)


def parse_letter(text: str) -> ParsedLetter:
    """Read a letter file. Raises `LetterFormatError` for anything the
    generator would silently guess at: the import must not store a letter that
    reads differently here than it does in the PDF."""
    text = text.removeprefix("\ufeff")
    match = _FRONTMATTER.match(text)
    if match is None:
        raise LetterFormatError("no frontmatter: the file must start with a --- block")

    values: dict[str, str] = {}
    for number, line in enumerate(match.group(1).split("\n"), start=2):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            raise LetterFormatError(f"line {number} of the file is not a key: value pair")
        key, raw = line.split(":", 1)
        key = key.strip().lower()
        if key not in _KEY_TO_FIELD:
            raise LetterFormatError(f"unknown key {key!r}")
        if key in values:
            raise LetterFormatError(f"key {key!r} appears twice")
        values[key] = frontmatter_value(raw)

    for key in _REQUIRED_TEXT:
        if not values.get(key):
            raise LetterFormatError(f"{key} is missing or empty")
    if not values.get("datum"):
        raise LetterFormatError("datum is missing or empty")
    try:
        letter_date = date.fromisoformat(values["datum"])
    except ValueError:
        raise LetterFormatError(f"datum {values['datum']!r} is not a date (YYYY-MM-DD)") from None

    language = values.get("sprache") or None
    if language is not None and language not in LANGUAGES:
        raise LetterFormatError(f"sprache {language!r} is not one of {', '.join(LANGUAGES)}")

    qr_code = True
    if "qr_code" in values:
        flag = values["qr_code"].lower()
        if flag not in ("true", "false"):
            raise LetterFormatError(f"qr_code {values['qr_code']!r} is not true or false")
        qr_code = flag == "true"

    body = match.group(2).strip()
    if not body:
        raise LetterFormatError("the letter has no text after the frontmatter")

    for key, value in values.items():
        # The limits the API enforces on a letter written in the editor.
        if len(value) > LINE_MAX:
            raise LetterFormatError(f"{key} is longer than {LINE_MAX} characters")
        if len(value.splitlines()) > 1:
            raise LetterFormatError(f"{key} holds a line break")
    qr_url = values.get("qr_url")
    if qr_url and not qr_url.startswith(("http://", "https://")):
        raise LetterFormatError("qr_url must start with http:// or https://")
    if len(body) > BODY_MAX:
        raise LetterFormatError(f"the letter text is longer than {BODY_MAX} characters")

    return ParsedLetter(
        recipient_company=values["empfaenger_firma"],
        subject=values["betreff"],
        letter_date=letter_date,
        body=body,
        recipient_contact=values.get("empfaenger_ansprechpartner") or None,
        recipient_address=values.get("empfaenger_adresse") or None,
        recipient_city=values.get("empfaenger_plz_ort") or None,
        language=language,
        qr_code=qr_code,
        qr_url=values.get("qr_url") or None,
        created_by=values.get("erstellt_von") or None,
    )


def to_markdown(letter: Any) -> str:
    """The letter as a file in the format above.

    `letter` is anything with the `Letter` column names as attributes. Empty
    optional fields and an unset date are left out, as the generator treats
    them as absent. Strings go in double quotes without escaping: the generator
    strips only the outer pair.
    """
    lines = ["---"]
    for key, field in LETTER_KEYS:
        value = getattr(letter, field)
        if field == "qr_code":
            lines.append(f"{key}: {'true' if value else 'false'}")
        elif field == "letter_date":
            if value is not None:
                lines.append(f'{key}: "{value.isoformat()}"')
        elif field == "recipient_company" or value:
            lines.append(f'{key}: "{value or ""}"')
    lines += ["---", "", letter.body.strip()]
    return "\n".join(lines) + "\n"


def draft_from_deal(deal: Deal) -> dict[str, Any]:
    """The fields of a new draft, filled in from the deal.

    Everything is resolved here and stored as text; no placeholder survives.
    Gender is never guessed: a contact has no salutation field, so the line is
    always the neutral one and the user edits it.
    """

    def one_line(value: str | None) -> str | None:
        # The source fields (Google sync, vCard import) may hold line breaks or
        # be longer than the letter's single-line fields allow.
        return (" ".join(value.split())[:LINE_MAX].strip() or None) if value else None

    contact = deal.contact
    organization = deal.organization
    if organization is None and contact is not None:
        organization = contact.organization
    language = "en" if contact is not None and contact.preferred_language == "en" else None
    lang = language or "de"

    street: str | None = None
    city: str | None = None
    if contact is not None and contact.street:
        street = one_line(contact.street)
        city = one_line(" ".join(p for p in (contact.postal_code, contact.city) if p))
    elif organization is not None and organization.address:
        street, city = split_address(organization.address)
        street, city = one_line(street), one_line(city)

    body = f"{SALUTATION[lang]}\n\n\n\n{CLOSING[lang]}"
    return {
        "recipient_company": (one_line(organization.name) or "")
        if organization is not None
        else "",
        "recipient_contact": (
            one_line(CONTACT_LINE[lang].format(name=one_line(contact.name) or ""))
            if contact is not None
            else None
        ),
        "recipient_address": street,
        "recipient_city": city,
        "language": language,
        "body": body,
    }


def split_address(address: str) -> tuple[str | None, str | None]:
    """A one-field address into street and "postcode city": at its last line
    break, else its last comma. Without either, all of it is the street."""
    text = address.strip()
    for separator in ("\n", ","):
        head, found, tail = text.rpartition(separator)
        if found and head.strip() and tail.strip():
            return " ".join(head.split()), " ".join(tail.split())
    return (text or None), None


def local_day_bounds(day: date) -> tuple[datetime, datetime]:
    """The start of `day` and of the next one in the operator's time zone."""
    zone = ZoneInfo(settings.briefing_timezone)
    start = datetime.combine(day, time.min, tzinfo=zone)
    return start, datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)


async def find_letter_interaction(
    session: AsyncSession,
    user_id: UUID,
    day: date,
    *,
    deal_ids: Collection[UUID] = (),
    organization_ids: Collection[UUID] = (),
    contact_ids: Collection[UUID] = (),
) -> Interaction | None:
    """A live, done, outbound `letter` interaction on the local `day`, linked to
    one of the given deals, organizations or contacts, that no letter has yet.

    What "Mark as sent" reuses instead of logging the same letter twice, and
    what the import links a letter to."""
    links = []
    for ids, table, column in (
        (deal_ids, interaction_deals, "deal_id"),
        (organization_ids, interaction_organizations, "organization_id"),
        (contact_ids, interaction_contacts, "contact_id"),
    ):
        if ids:
            links.append(
                exists().where(
                    table.c.interaction_id == Interaction.id, table.c[column].in_(list(ids))
                )
            )
    if not links:
        return None
    start, end = local_day_bounds(day)
    found: Interaction | None = await session.scalar(
        select(Interaction)
        .where(
            Interaction.user_id == user_id,
            Interaction.archived_at.is_(None),
            Interaction.kind == "letter",
            Interaction.direction == "outbound",
            Interaction.done.is_(True),
            Interaction.occurred_at >= start,
            Interaction.occurred_at < end,
            or_(*links),
            ~exists().where(Letter.interaction_id == Interaction.id),
        )
        .order_by(Interaction.occurred_at, Interaction.id)
        .limit(1)
    )
    return found
