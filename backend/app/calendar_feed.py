"""Interactions as an iCalendar feed (RFC 5545), for app/routers/calendar.py (#132).

Written by hand rather than with a library: the feed is a small, fixed subset —
one VCALENDAR of plain VEVENTs, every time in UTC so no VTIMEZONE is needed —
and app/importers/vcard.py already escapes and folds the same way.

The rules it keeps (RFC 5545):
  * lines end in CRLF (§3.1);
  * a line longer than 75 octets is folded: CRLF plus one space, and the space
    counts toward the next line's 75 (§3.1). Folding counts octets, never splits
    a multibyte character;
  * TEXT escapes backslash, semicolon, comma and newline (§3.3.11);
  * a VEVENT carries UID and DTSTAMP (§3.6.1), the calendar PRODID and VERSION
    (§3.6).
"""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from app.models.interaction import Interaction

# Events without a duration still need an end. Calendars draw a zero-length
# event as a sliver or not at all.
DEFAULT_DURATION = timedelta(minutes=30)
MAX_LINE_OCTETS = 75

KIND_LABELS = {
    "call": "Call",
    "meeting": "Meeting",
    "event": "Event",
    "email": "Email",
    "note": "Note",
    "other": "Other",
}


def _escape(text: str) -> str:
    """Escape a TEXT value (RFC 5545 §3.3.11)."""
    return (
        text.replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


def _fold(line: str) -> str:
    """Fold `line` into pieces of at most 75 octets, joined by CRLF + space."""
    if len(line.encode("utf-8")) <= MAX_LINE_OCTETS:
        return line
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > MAX_LINE_OCTETS:
            parts.append("".join(current))
            # The continuation's leading space is one of its 75 octets.
            current, size = [" "], 1
        current.append(char)
        size += width
    parts.append("".join(current))
    return "\r\n".join(parts)


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _description(interaction: Interaction) -> str:
    sections: list[str] = []
    contacts = ", ".join(contact.name for contact in interaction.contacts)
    if contacts:
        sections.append(f"Contacts: {contacts}")
    organizations = ", ".join(org.name for org in interaction.organizations)
    if organizations:
        sections.append(f"Organizations: {organizations}")
    if interaction.notes:
        if sections:
            sections.append("")
        sections.append(interaction.notes)
    return "\n".join(sections)


def _event(interaction: Interaction) -> list[str]:
    start = interaction.occurred_at
    duration = (
        timedelta(minutes=interaction.duration_minutes)
        if interaction.duration_minutes
        else DEFAULT_DURATION
    )
    kind = KIND_LABELS.get(interaction.kind, interaction.kind.capitalize())
    lines = [
        "BEGIN:VEVENT",
        f"UID:{interaction.id}@tinycrm",
        f"DTSTAMP:{_utc(interaction.updated_at)}",
        f"DTSTART:{_utc(start)}",
        f"DTEND:{_utc(start + duration)}",
        f"SUMMARY:{_escape(f'{kind}: {interaction.subject}')}",
    ]
    description = _description(interaction)
    if description:
        lines.append(f"DESCRIPTION:{_escape(description)}")
    lines.append("END:VEVENT")
    return lines


def render_feed(interactions: Iterable[Interaction]) -> str:
    """One VCALENDAR with a VEVENT per interaction, CRLF-terminated."""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//tinyCRM//Calendar feed//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:tinyCRM",
    ]
    for interaction in interactions:
        lines.extend(_event(interaction))
    lines.append("END:VCALENDAR")
    return "".join(_fold(line) + "\r\n" for line in lines)
