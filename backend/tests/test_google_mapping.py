"""CRM contact ↔ Google Person, and the three-way merge (app/google_mapping.py).

Pure functions, so no database: contacts are built in memory.
"""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from app.google_mapping import (
    FIELDS,
    UPDATE_PERSON_FIELDS,
    Person,
    apply_fields_to_person,
    contact_to_fields,
    empty_fields,
    merge,
    new_person,
    normalise_phone,
    person_to_fields,
    person_update_time,
    split_name,
    update_body,
)
from app.models.contact import Contact
from app.models.organization import Organization


def _contact(**values: object) -> Contact:
    contact = Contact(id=uuid4(), user_id=uuid4(), tags=[], **values)
    return contact


ADA = _contact(
    name="Ada Lovelace",
    job_title="Analyst",
    organization=Organization(name="Analytical Engines Ltd"),
    email="ada@example.com",
    email_secondary="ada@home.example",
    phone="+44 20 1234 5678",
    phone_secondary="+44 7700 900123",
    website="https://ada.example",
    street="12 St James's Square",
    postal_code="SW1Y 4JH",
    city="London",
    country="GB",
    birthday=date(1815, 12, 10),
    preferred_language="en",
    notes="Wrote the first program.",
)

PERSON: Person = {
    "resourceName": "people/c1",
    "etag": "e1",
    "names": [{"unstructuredName": "Grace Hopper", "givenName": "Grace", "familyName": "Hopper"}],
    "organizations": [{"name": "US Navy", "title": "Rear Admiral", "department": "Computing"}],
    "emailAddresses": [
        {"value": "grace@example.com", "type": "work"},
        {"value": "grace@home.example"},
        {"value": "third@example.com"},
    ],
    "phoneNumbers": [{"value": "+1 555 0100"}, {"value": "+1 555 0101"}, {"value": "+1 555 0102"}],
    "urls": [{"value": "https://grace.example"}],
    "addresses": [
        {
            "streetAddress": "1 Navy Way",
            "postalCode": "20001",
            "city": "Washington",
            "countryCode": "us",
            "type": "work",
        }
    ],
    "birthdays": [{"date": {"year": 1906, "month": 12, "day": 9}}],
    "locales": [{"value": "en-US"}],
    "biographies": [{"value": "Found the moth.", "contentType": "TEXT_PLAIN"}],
    "photos": [{"url": "https://lh3.example/photo.jpg"}],
    "relations": [{"person": "Vincent", "type": "spouse"}],
}


# --- Round trips ----------------------------------------------------------------


def test_a_contact_survives_the_trip_through_google() -> None:
    fields = contact_to_fields(ADA)

    assert person_to_fields(new_person(fields)) == fields


def test_a_person_survives_the_trip_through_the_crm() -> None:
    fields = person_to_fields(PERSON)

    assert apply_fields_to_person(PERSON, fields) == PERSON


def test_every_mapped_field_is_read() -> None:
    assert person_to_fields(PERSON) == {
        "name": "Grace Hopper",
        "job_title": "Rear Admiral",
        "organization": "US Navy",
        "email": "grace@example.com",
        "email_secondary": "grace@home.example",
        "phone": "+1 555 0100",
        "phone_secondary": "+1 555 0101",
        "website": "https://grace.example",
        "street": "1 Navy Way",
        "postal_code": "20001",
        "city": "Washington",
        "country": "US",
        "birthday": "1906-12-09",
        "preferred_language": "en",
        "notes": "Found the moth.",
    }
    assert set(contact_to_fields(ADA)) == set(FIELDS)


# --- What Google keeps ------------------------------------------------------------


def test_extra_emails_and_numbers_stay_when_the_first_two_change() -> None:
    person = apply_fields_to_person(
        PERSON, {"email": "new@example.com", "phone_secondary": "+1 555 0199"}
    )

    assert [e["value"] for e in person["emailAddresses"]] == [
        "new@example.com",
        "grace@home.example",
        "third@example.com",
    ]
    # The entry's own type survives the new value.
    assert person["emailAddresses"][0]["type"] == "work"
    assert [p["value"] for p in person["phoneNumbers"]] == [
        "+1 555 0100",
        "+1 555 0199",
        "+1 555 0102",
    ]
    assert person["photos"] == PERSON["photos"]
    assert person["relations"] == PERSON["relations"]
    # And the original is untouched.
    assert PERSON["emailAddresses"][0]["value"] == "grace@example.com"


def test_an_update_names_only_the_mapped_person_fields() -> None:
    body = update_body(apply_fields_to_person(PERSON, {"city": "Arlington"}))

    assert set(body) - {"resourceName", "etag"} <= set(UPDATE_PERSON_FIELDS.split(","))
    assert "photos" not in body and "relations" not in body and "memberships" not in body
    assert body["etag"] == "e1"
    assert "photos" not in UPDATE_PERSON_FIELDS and "memberships" not in UPDATE_PERSON_FIELDS


def test_an_unchanged_field_is_not_rewritten() -> None:
    person = {**PERSON, "organizations": [{"name": "US Navy", "title": "Rear Admiral"}]}

    assert apply_fields_to_person(person, person_to_fields(person)) == person


def test_the_organization_keeps_its_other_keys() -> None:
    person = apply_fields_to_person(PERSON, {"job_title": "Commodore"})

    assert person["organizations"][0] == {
        "name": "US Navy",
        "title": "Commodore",
        "department": "Computing",
    }


def test_a_new_address_drops_the_stale_rendering() -> None:
    person = {
        "addresses": [{"formattedValue": "1 Navy Way, Washington", "streetAddress": "1 Navy Way"}]
    }

    updated = apply_fields_to_person(person, {"street": "2 Navy Way", "country": "US"})

    assert updated["addresses"][0] == {"streetAddress": "2 Navy Way", "countryCode": "US"}


# --- Birthdays, locales, countries --------------------------------------------------


def test_a_birthday_without_a_year_is_skipped_and_kept() -> None:
    person = {"birthdays": [{"date": {"month": 12, "day": 9}}]}

    assert person_to_fields(person)["birthday"] is None
    # The CRM has none either: Google's stays as it is.
    assert apply_fields_to_person(person, {"birthday": None}) == person


def test_a_birthday_from_the_crm_replaces_the_first_one() -> None:
    person = apply_fields_to_person({}, {"birthday": "1990-02-03"})

    assert person["birthdays"] == [{"date": {"year": 1990, "month": 2, "day": 3}}]


def test_the_locale_is_cut_to_its_language() -> None:
    assert person_to_fields({"locales": [{"value": "de-AT"}]})["preferred_language"] == "de"
    assert person_to_fields({"locales": [{"value": "pt_BR"}]})["preferred_language"] == "pt"
    assert person_to_fields({"locales": [{"value": "gsw"}]})["preferred_language"] is None


def test_the_country_code_maps_to_the_country() -> None:
    assert person_to_fields({"addresses": [{"countryCode": "at"}]})["country"] == "AT"
    # Only the name, as some phones store it.
    assert person_to_fields({"addresses": [{"country": "Österreich"}]})["country"] == "AT"
    assert new_person({"country": "DE"})["addresses"] == [{"countryCode": "DE"}]


# --- Names ------------------------------------------------------------------------


def test_names_split_on_the_last_space() -> None:
    assert split_name("Ada King Lovelace") == ("Ada King", "Lovelace")
    assert split_name("Cher") == ("Cher", None)

    person = new_person({"name": "Ada King Lovelace"})
    assert person["names"] == [
        {"unstructuredName": "Ada King Lovelace", "givenName": "Ada King", "familyName": "Lovelace"}
    ]


def test_names_are_joined_when_there_is_no_unstructured_one() -> None:
    person = {"names": [{"givenName": "Grace", "familyName": "Hopper"}]}

    assert person_to_fields(person)["name"] == "Grace Hopper"


def test_a_missing_name_never_clears_googles() -> None:
    assert apply_fields_to_person(PERSON, {"name": None})["names"] == PERSON["names"]


# --- Phones and times -----------------------------------------------------------------


def test_phone_numbers_normalise_for_matching() -> None:
    assert normalise_phone("+43 1 234-5678") == "+4312345678"
    assert normalise_phone("0043 (1) 2345678") == "+4312345678"
    assert normalise_phone("01 2345678") == "012345678"
    assert normalise_phone("  ") is None
    assert normalise_phone(None) is None


def test_the_update_time_is_the_contact_sources() -> None:
    person = {
        "metadata": {
            "sources": [
                {"type": "PROFILE", "updateTime": "2030-01-01T00:00:00Z"},
                {"type": "CONTACT", "updateTime": "2026-12-01T10:00:00.123Z"},
            ]
        }
    }

    assert person_update_time(person) == datetime(2026, 12, 1, 10, 0, 0, 123000, tzinfo=UTC)
    assert person_update_time({}) is None


# --- The merge ----------------------------------------------------------------------

EARLIER = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
LATER = EARLIER + timedelta(hours=1)


def _fields(**values: str | None) -> dict[str, str | None]:
    return {**empty_fields(), "name": "Ada Lovelace", "city": "London", **values}


def _base() -> dict[str, dict[str, str | None]]:
    return {"crm": _fields(), "google": _fields()}


def test_a_crm_change_goes_to_google() -> None:
    result = merge(_base(), _fields(city="Paris"), _fields(), EARLIER, LATER)

    assert result.to_google == {"city": "Paris"}
    assert result.to_crm == {}
    assert result.conflicts == []


def test_a_google_change_goes_to_the_crm() -> None:
    result = merge(_base(), _fields(), _fields(city="Berlin", phone="+43 1"), LATER, EARLIER)

    assert result.to_crm == {"city": "Berlin", "phone": "+43 1"}
    assert result.to_google == {}
    assert result.conflicts == []


def test_a_change_on_both_sides_goes_to_the_newer_and_is_a_conflict() -> None:
    crm, google = _fields(city="Paris"), _fields(city="Berlin")

    google_newer = merge(_base(), crm, google, EARLIER, LATER)
    assert google_newer.to_crm == {"city": "Berlin"}
    assert google_newer.to_google == {}
    assert google_newer.conflicts == ["city"]

    crm_newer = merge(_base(), crm, google, LATER, EARLIER)
    assert crm_newer.to_google == {"city": "Paris"}
    assert crm_newer.to_crm == {}
    assert crm_newer.conflicts == ["city"]


def test_the_same_change_on_both_sides_is_no_conflict() -> None:
    result = merge(_base(), _fields(city="Paris"), _fields(city="Paris"), EARLIER, LATER)

    assert (result.to_crm, result.to_google, result.conflicts) == ({}, {}, [])


def test_an_unchanged_field_is_left_alone() -> None:
    result = merge(_base(), _fields(), _fields(), EARLIER, LATER)

    assert (result.to_crm, result.to_google, result.conflicts) == ({}, {}, [])


def test_what_one_side_cannot_hold_is_not_read_as_a_change() -> None:
    # Google has an organization the CRM does not know; the CRM kept its own.
    base = {"crm": _fields(organization="ACME"), "google": _fields(organization="Initech")}

    result = merge(base, _fields(organization="ACME"), _fields(organization="Initech"), None, None)

    assert (result.to_crm, result.to_google, result.conflicts) == ({}, {}, [])


def test_a_new_pair_fills_gaps_and_keeps_the_crms_values() -> None:
    crm = _fields(city="Paris", email="ada@example.com")
    google = _fields(city="Berlin", phone="+43 1")

    result = merge(None, crm, google, EARLIER, LATER)

    assert result.to_crm == {"phone": "+43 1"}
    assert result.to_google == {"city": "Paris", "email": "ada@example.com"}
    assert result.conflicts == []
