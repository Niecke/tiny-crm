"""CRM contact ↔ Google Person, and the three-way merge between them (#232).

Pure functions: no database, no network. app/google_sync.py does the I/O.

Both sides are first reduced to the same flat dict of *fields* — the CRM
columns that Google can hold too, every value a string or None — and compared
in that form. A birthday is "YYYY-MM-DD", the organization is its name.

| field                          | Google Person                          |
|--------------------------------|----------------------------------------|
| name                           | names[0] (unstructuredName, else given + family) |
| job_title, organization        | organizations[0].title / .name         |
| email, email_secondary         | emailAddresses[0] / [1]                |
| phone, phone_secondary         | phoneNumbers[0] / [1]                  |
| website                        | urls[0]                                |
| street, postal_code, city, country | addresses[0] (country ↔ countryCode) |
| birthday                       | birthdays[0].date (one without a year reads as none) |
| preferred_language             | locales[0], language subtag only       |
| notes                          | biographies[0]                         |

Writing touches only those entries. Extra emails and numbers, photos,
relations and everything else on the Person stay as Google has them, and an
update names only the mapped person fields (UPDATE_PERSON_FIELDS).
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from app.importers.vcard import _normalize_country
from app.models.contact import Contact

Fields = dict[str, str | None]
Person = dict[str, Any]

FIELDS: tuple[str, ...] = (
    "name",
    "job_title",
    "organization",
    "email",
    "email_secondary",
    "phone",
    "phone_secondary",
    "website",
    "street",
    "postal_code",
    "city",
    "country",
    "birthday",
    "preferred_language",
    "notes",
)

# The person fields the mapping writes — and the only ones an update may name,
# so nothing else on a Google contact is ever overwritten.
UPDATE_PERSON_FIELDS = (
    "names,organizations,emailAddresses,phoneNumbers,urls,addresses,birthdays,locales,biographies"
)
# What a pull reads: the mapped fields, the labels, and when it last changed.
READ_PERSON_FIELDS = f"{UPDATE_PERSON_FIELDS},memberships,metadata"


def _clean(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _country(value: object) -> str | None:
    return _normalize_country(_clean(value))


def _language(value: object) -> str | None:
    """`de-AT` → `de`. Only a two-letter subtag: the column is ISO 639-1."""
    text = _clean(value)
    if text is None:
        return None
    subtag = re.split(r"[-_]", text, maxsplit=1)[0].lower()
    return subtag if re.fullmatch(r"[a-z]{2}", subtag) else None


def normalise_phone(value: str | None) -> str | None:
    """Digits only, with a leading 00 read as +, for matching — never stored.

    "+43 1 234-5678", "0043 1 2345678" and "+4312345678" are one number.
    A national number without its country code is left as it is: guessing
    the country is how two different people become one.
    """
    if not value:
        return None
    text = value.strip()
    plus = text.startswith("+")
    digits = re.sub(r"\D", "", text)
    if not digits:
        return None
    if not plus and digits.startswith("00"):
        digits, plus = digits[2:], True
    return f"+{digits}" if plus else digits


def split_name(name: str) -> tuple[str, str | None]:
    """Given and family name: split on the last space. "Ada" has no family name."""
    given, _, family = name.strip().rpartition(" ")
    if not given:
        return family, None
    return given, family


# --- CRM → fields -------------------------------------------------------------


def contact_to_fields(contact: Contact) -> Fields:
    """The mapped fields of a contact, in the shared form."""
    return {
        "name": _clean(contact.name),
        "job_title": _clean(contact.job_title),
        "organization": _clean(contact.organization_name),
        "email": _clean(contact.email),
        "email_secondary": _clean(contact.email_secondary),
        "phone": _clean(contact.phone),
        "phone_secondary": _clean(contact.phone_secondary),
        "website": _clean(contact.website),
        "street": _clean(contact.street),
        "postal_code": _clean(contact.postal_code),
        "city": _clean(contact.city),
        "country": _country(contact.country),
        "birthday": contact.birthday.isoformat() if contact.birthday else None,
        "preferred_language": _language(contact.preferred_language),
        "notes": _clean(contact.notes),
    }


# --- Person → fields ----------------------------------------------------------


def _entry(person: Person, key: str, index: int = 0) -> dict[str, Any]:
    entries = person.get(key) or []
    return entries[index] if len(entries) > index else {}


def _birthday(entry: dict[str, Any]) -> str | None:
    when = entry.get("date") or {}
    try:
        # A birthday without a year stays in Google; the CRM column needs one.
        return date(int(when["year"]), int(when["month"]), int(when["day"])).isoformat()
    except (KeyError, TypeError, ValueError):
        return None


def _person_name(entry: dict[str, Any]) -> str | None:
    unstructured = _clean(entry.get("unstructuredName"))
    if unstructured:
        return unstructured
    parts = [_clean(entry.get("givenName")), _clean(entry.get("familyName"))]
    return " ".join(p for p in parts if p) or _clean(entry.get("displayName"))


def person_to_fields(person: Person) -> Fields:
    """The mapped fields of a Google contact, in the shared form."""
    organization = _entry(person, "organizations")
    address = _entry(person, "addresses")
    return {
        "name": _person_name(_entry(person, "names")),
        "job_title": _clean(organization.get("title")),
        "organization": _clean(organization.get("name")),
        "email": _clean(_entry(person, "emailAddresses").get("value")),
        "email_secondary": _clean(_entry(person, "emailAddresses", 1).get("value")),
        "phone": _clean(_entry(person, "phoneNumbers").get("value")),
        "phone_secondary": _clean(_entry(person, "phoneNumbers", 1).get("value")),
        "website": _clean(_entry(person, "urls").get("value")),
        "street": _clean(address.get("streetAddress")),
        "postal_code": _clean(address.get("postalCode")),
        "city": _clean(address.get("city")),
        "country": _country(address.get("countryCode")) or _country(address.get("country")),
        "birthday": _birthday(_entry(person, "birthdays")),
        "preferred_language": _language(_entry(person, "locales").get("value")),
        "notes": _clean(_entry(person, "biographies").get("value")),
    }


def person_update_time(person: Person) -> datetime | None:
    """When the contact itself last changed in Google: its CONTACT source."""
    sources = (person.get("metadata") or {}).get("sources") or []
    times = [
        source["updateTime"]
        for source in sources
        if source.get("type") == "CONTACT" and source.get("updateTime")
    ]
    if not times:
        return None
    try:
        return datetime.fromisoformat(max(times).replace("Z", "+00:00"))
    except ValueError:
        return None


def in_group(person: Person, group: str) -> bool:
    """Whether the person carries the contact group (label) `group`."""
    for membership in person.get("memberships") or []:
        group_membership = membership.get("contactGroupMembership") or {}
        if group_membership.get("contactGroupResourceName") == group:
            return True
    return False


def is_deleted(person: Person) -> bool:
    """An incremental pull reports a deleted contact with only this flag set."""
    return bool((person.get("metadata") or {}).get("deleted"))


# --- fields → Person ----------------------------------------------------------


def _set_entry(person: Person, key: str, index: int, values: dict[str, Any]) -> None:
    """Set `values` on entry `index` of `person[key]`, keeping its other keys
    and every other entry. A value of None removes that key; an entry left
    with nothing in it is removed."""
    entries: list[dict[str, Any]] = list(person.get(key) or [])
    if index < len(entries):
        entry = dict(entries[index])
    elif all(v is None for v in values.values()):
        return
    else:
        entry = {}
    for name, value in values.items():
        if value is None:
            entry.pop(name, None)
        else:
            entry[name] = value
    content = {k for k in entry if k not in ("metadata", "type", "formattedType")}
    if index < len(entries):
        if content:
            entries[index] = entry
        else:
            del entries[index]
    elif content:
        # Only ever appended right behind the last entry: index 1 of an empty
        # list lands at 0, which is where it reads back from anyway.
        entries.append(entry)
    person[key] = entries


def apply_fields_to_person(person: Person, fields: Fields) -> Person:
    """A copy of `person` holding `fields`, changed only where they differ.

    A field that already reads back as the target is not touched, which is
    what keeps a birthday without a year (read as None) when the CRM has none
    either. Only entry 0 — or 1 for the second email and number — is ever
    replaced; extra entries stay.
    """
    result = copy.deepcopy(person)
    current = person_to_fields(person)

    def changed(*names: str) -> bool:
        return any(name in fields and fields[name] != current[name] for name in names)

    def target(name: str) -> str | None:
        return fields[name] if name in fields else current[name]

    if changed("name") and target("name") is not None:
        name = target("name") or ""
        given, family = split_name(name)
        _set_entry(
            result,
            "names",
            0,
            {"unstructuredName": name, "givenName": given, "familyName": family},
        )
    if changed("job_title", "organization"):
        _set_entry(
            result,
            "organizations",
            0,
            {"name": target("organization"), "title": target("job_title")},
        )
    if changed("email"):
        _set_entry(result, "emailAddresses", 0, {"value": target("email")})
    if changed("email_secondary"):
        _set_entry(result, "emailAddresses", 1, {"value": target("email_secondary")})
    if changed("phone"):
        _set_entry(result, "phoneNumbers", 0, {"value": target("phone")})
    if changed("phone_secondary"):
        _set_entry(result, "phoneNumbers", 1, {"value": target("phone_secondary")})
    if changed("website"):
        _set_entry(result, "urls", 0, {"value": target("website")})
    if changed("street", "postal_code", "city", "country"):
        _set_entry(
            result,
            "addresses",
            0,
            {
                "streetAddress": target("street"),
                "postalCode": target("postal_code"),
                "city": target("city"),
                "countryCode": target("country"),
                # Google's own rendering and the country's name would go stale
                # beside the new parts.
                "formattedValue": None,
                "country": None,
            },
        )
    if changed("birthday"):
        birthday = target("birthday")
        when = date.fromisoformat(birthday) if birthday else None
        _set_entry(
            result,
            "birthdays",
            0,
            {"date": {"year": when.year, "month": when.month, "day": when.day}, "text": None}
            if when
            else {"date": None, "text": None},
        )
    if changed("preferred_language"):
        _set_entry(result, "locales", 0, {"value": target("preferred_language")})
    if changed("notes"):
        notes = target("notes")
        _set_entry(
            result,
            "biographies",
            0,
            {"value": notes, "contentType": "TEXT_PLAIN" if notes else None},
        )
    return result


def new_person(fields: Fields) -> Person:
    """A Google contact holding `fields`, for creating it."""
    return apply_fields_to_person({}, fields)


def update_body(person: Person) -> Person:
    """What an update sends: the resource name, the etag, the mapped fields."""
    body = {key: person[key] for key in UPDATE_PERSON_FIELDS.split(",") if key in person}
    body["resourceName"] = person["resourceName"]
    body["etag"] = person.get("etag")
    return body


# --- The three-way merge ------------------------------------------------------


@dataclass
class MergeResult:
    to_crm: Fields
    to_google: Fields
    # Field names only: the values are contact data and stay out of the logs.
    conflicts: list[str]


def empty_fields() -> Fields:
    return dict.fromkeys(FIELDS)


def merge(
    base: dict[str, Fields] | None,
    crm: Fields,
    google: Fields,
    crm_updated_at: datetime | None,
    google_updated_at: datetime | None,
) -> MergeResult:
    """What each side has to take from the other, field by field.

    `base` is the link's snapshot, {"crm": ..., "google": ...}: each side as it
    stood after the last sync. A field that differs from its side's base has
    changed there. Changed on one side only, it goes to the other. Changed on
    both to different values, the newer side wins and the field is reported
    as a conflict; changed on both to the same value, nothing is left to do.

    No base — a pair the first sync just matched — fills a gap on either side
    from the other, and settles a real difference for the CRM without calling
    it a conflict: nothing was synced yet that either side could have changed
    since, and the CRM is the record the operator curates.
    """
    crm_base = (base or {}).get("crm") or empty_fields()
    google_base = (base or {}).get("google") or empty_fields()
    to_crm: Fields = {}
    to_google: Fields = {}
    conflicts: list[str] = []
    for field in FIELDS:
        crm_value, google_value = crm.get(field), google.get(field)
        crm_changed = crm_value != crm_base.get(field)
        google_changed = google_value != google_base.get(field)
        if crm_value == google_value:
            continue
        if base is None:
            if crm_value is None:
                to_crm[field] = google_value
            else:
                to_google[field] = crm_value
            continue
        if crm_changed and google_changed:
            conflicts.append(field)
            if _google_is_newer(crm_updated_at, google_updated_at):
                to_crm[field] = google_value
            else:
                to_google[field] = crm_value
        elif google_changed:
            to_crm[field] = google_value
        elif crm_changed:
            to_google[field] = crm_value
    return MergeResult(to_crm, to_google, conflicts)


def _google_is_newer(crm: datetime | None, google: datetime | None) -> bool:
    """Ties and unknowns go to the CRM: it is the record the operator curates."""
    if google is None:
        return False
    if crm is None:
        return True
    return _aware(google) > _aware(crm)


def _aware(moment: datetime) -> datetime:
    # contacts.updated_at is a naive timestamp, written by the database in UTC.
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
