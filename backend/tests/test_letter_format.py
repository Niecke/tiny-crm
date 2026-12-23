"""The letter file format (#535): reading, writing and the prefill of a draft."""

from datetime import date
from types import SimpleNamespace

import pytest

from app.letters import (
    LetterFormatError,
    ParsedLetter,
    draft_from_deal,
    frontmatter_value,
    parse_letter,
    split_address,
    to_markdown,
)

FULL = """---
empfaenger_firma: "Musterfirma GmbH"
empfaenger_ansprechpartner: "z. H. Frau Erika Muster"
empfaenger_adresse: "Musterstraße 12"
empfaenger_plz_ort: "1010 Wien"
betreff: "Zweiter Blick auf die Cloud-Infrastruktur"
datum: "2026-10-07"
sprache: "en"
qr_code: false
qr_url: "https://example.com/call"
erstellt_von: "Max"
---

Sehr geehrte Damen und Herren,

ein **Absatz** mit Text.

Mit besten Grüßen aus Wien,
"""

MINIMAL = """---
empfaenger_firma: "Musterfirma GmbH"
betreff: "Hallo"
datum: "2026-10-07"
qr_code: true
---

Text
"""


def test_a_full_letter_round_trips_byte_for_byte() -> None:
    assert to_markdown(parse_letter(FULL)) == FULL


def test_a_letter_without_optional_keys_round_trips() -> None:
    parsed = parse_letter(MINIMAL)
    assert parsed.recipient_contact is None
    assert parsed.qr_url is None
    assert to_markdown(parsed) == MINIMAL


def test_every_field_is_read() -> None:
    parsed = parse_letter(FULL)
    assert parsed == ParsedLetter(
        recipient_company="Musterfirma GmbH",
        recipient_contact="z. H. Frau Erika Muster",
        recipient_address="Musterstraße 12",
        recipient_city="1010 Wien",
        subject="Zweiter Blick auf die Cloud-Infrastruktur",
        letter_date=date(2026, 10, 7),
        language="en",
        qr_code=False,
        qr_url="https://example.com/call",
        created_by="Max",
        body=(
            "Sehr geehrte Damen und Herren,\n\nein **Absatz** mit Text."
            "\n\nMit besten Grüßen aus Wien,"
        ),
    )


def test_quotes_and_hashes_inside_values_survive() -> None:
    text = MINIMAL.replace('"Hallo"', "\"Ticket #42 und 'Zitat'\"")
    parsed = parse_letter(text)
    assert parsed.subject == "Ticket #42 und 'Zitat'"
    assert to_markdown(parsed) == text


def test_comments_are_dropped_and_the_rest_reads_the_same() -> None:
    text = MINIMAL.replace(
        'datum: "2026-10-07"', '# a comment line\ndatum: "2026-10-07"   # optional'
    )
    parsed = parse_letter(text)
    assert parsed.letter_date == date(2026, 10, 7)
    assert to_markdown(parsed) == MINIMAL


def test_frontmatter_value_matches_the_generator() -> None:
    assert frontmatter_value(' "Graz, am"   # Ort') == "Graz, am"
    assert frontmatter_value(" Graz # Ort") == "Graz"
    assert frontmatter_value(" 'A # B' ") == "A # B"
    assert frontmatter_value(" Ihr Ticket #42") == "Ihr Ticket #42"
    assert frontmatter_value("   # Ort") == ""


def test_a_body_with_horizontal_rules_is_kept() -> None:
    parsed = parse_letter(MINIMAL.replace("Text\n", "Eins\n\n---\n\nZwei\n"))
    assert parsed.body == "Eins\n\n---\n\nZwei"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("Hallo\n", "no frontmatter"),
        ("---\nbetreff: x\n", "no frontmatter"),
        (MINIMAL.replace("betreff:", "betrefff:"), "unknown key"),
        (MINIMAL.replace("qr_code: true", "qr_code: true\nqr_code: false"), "twice"),
        (MINIMAL.replace('empfaenger_firma: "Musterfirma GmbH"\n', ""), "empfaenger_firma"),
        (MINIMAL.replace('"Hallo"', '""'), "betreff"),
        (MINIMAL.replace('datum: "2026-10-07"\n', ""), "datum is missing"),
        (MINIMAL.replace("2026-10-07", "07.10.2026"), "not a date"),
        (MINIMAL.replace("qr_code: true", 'qr_code: true\nsprache: "fr"'), "sprache"),
        (MINIMAL.replace("qr_code: true", "qr_code: vielleicht"), "qr_code"),
        (MINIMAL.replace("qr_code: true", "qr_code: true\nnur ein Wort"), "key: value"),
        (MINIMAL.replace("Text\n", ""), "no text"),
        (MINIMAL.replace('"Hallo"', '"Eins\u2028Zwei"'), "line break"),
        (MINIMAL.replace('"Hallo"', '"' + "x" * 301 + '"'), "longer than"),
        (
            MINIMAL.replace("qr_code: true", 'qr_code: true\nqr_url: "javascript:alert(1)"'),
            "qr_url",
        ),
        (MINIMAL.replace("Text\n", "x" * 20_001 + "\n"), "letter text"),
    ],
)
def test_a_malformed_letter_is_refused_with_a_reason(text: str, message: str) -> None:
    with pytest.raises(LetterFormatError, match=message):
        parse_letter(text)


def test_a_draft_without_a_date_is_written_without_one() -> None:
    letter = SimpleNamespace(
        recipient_company="Acme",
        recipient_contact=None,
        recipient_address="",
        recipient_city=None,
        subject="",
        letter_date=None,
        language=None,
        qr_code=True,
        qr_url=None,
        created_by=None,
        body="  Text  ",
    )
    assert to_markdown(letter) == '---\nempfaenger_firma: "Acme"\nqr_code: true\n---\n\nText\n'


def test_split_address() -> None:
    assert split_address("Hauptstr. 1\n1010 Wien") == ("Hauptstr. 1", "1010 Wien")
    assert split_address("Hauptstr. 1, 1010 Wien") == ("Hauptstr. 1", "1010 Wien")
    assert split_address("Zentrale, Hauptstr. 1, 1010 Wien") == (
        "Zentrale, Hauptstr. 1",
        "1010 Wien",
    )
    assert split_address("Hauptstr. 1") == ("Hauptstr. 1", None)


def _deal(contact: object | None, organization: object | None) -> object:
    return SimpleNamespace(contact=contact, organization=organization)


def test_a_draft_with_nobody_has_only_the_neutral_text() -> None:
    draft = draft_from_deal(_deal(None, None))  # type: ignore[arg-type]
    assert draft["recipient_company"] == ""
    assert draft["recipient_contact"] is None
    assert draft["language"] is None
    assert draft["body"].startswith("Sehr geehrte Damen und Herren,")
    assert draft["body"].endswith("Mit besten Grüßen aus Wien,")
    assert "{" not in draft["body"]
