"""Letters as PDF (#536): the letter data, the Markdown tree and the render.

The text of a letter is data only. These tests read the finished PDF with
pymupdf: what is typed is printed as typed, and nothing in it runs. All
companies, people and sender data are invented.
"""

import asyncio
import sys
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pymupdf
import pytest

from app import letter_pdf
from app.config import LetterSender
from app.letter_pdf import (
    LetterRenderError,
    LetterTooComplex,
    PrivacyOverrides,
    letter_data,
    parse_markdown,
    privacy_notice,
    render_letter,
)

SENDER = LetterSender(
    firma="Beispiel GmbH",
    firmeninhaber="Erika Mustermann",
    inhaber="Erika Mustermann",
    adresse_zeile1="Musterweg 1",
    adresse_zeile2="1010 Wien",
    ort_kurz="1010 Wien",
    email="office@beispiel.example",
    web="beispiel.example",
    gisa="00000000",
    fn="FN 000000 a",
    gericht="Handelsgericht Wien",
    tagline="Beratung und Software",
    rolle="Geschäftsführung",
    termin_url="https://beispiel.example/termin",
)
TODAY = date(2026, 12, 21)


def make_letter(**fields: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "recipient_company": "Muster AG",
        "recipient_contact": "z. H. Max Beispiel",
        "recipient_address": "Hauptplatz 5",
        "recipient_city": "8010 Graz",
        "subject": "Zweiter Blick",
        "letter_date": date(2026, 12, 20),
        "language": "de",
        "qr_code": True,
        "qr_url": None,
        "source_file": None,
        "body": (
            "Sehr geehrte Damen und Herren,\n\nHier ist der Text.\n\nMit besten Grüßen aus Wien,"
        ),
    }
    values.update(fields)
    return SimpleNamespace(**values)


@pytest.fixture(autouse=True)
def _fresh_render_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    # A contended semaphore stays bound to its event loop; each test has its own.
    monkeypatch.setattr(letter_pdf, "_render_slot", None)


async def pdf_of(letter: SimpleNamespace) -> pymupdf.Document:
    data = letter_data(letter, SENDER, TODAY)
    return pymupdf.open(stream=await render_letter(data), filetype="pdf")


def text_of(doc: pymupdf.Document) -> str:
    return "\n".join(doc[i].get_text() for i in range(len(doc)))


# --- A normal letter -----------------------------------------------------------------


async def test_a_letter_has_every_part_on_one_page() -> None:
    doc = await pdf_of(make_letter())
    text = text_of(doc)
    assert len(doc) == 1
    for expected in (
        "Beispiel GmbH · Musterweg 1 · 1010 Wien",  # return line
        "Beratung und Software",  # letterhead
        "Muster AG",
        "z. H. Max Beispiel",
        "8010 Graz",
        "Wien, am 20.12.2026",
        "Zweiter Blick",
        "Hier ist der Text.",
        "Mit besten Grüßen aus Wien,",
        "Erika Mustermann",
        "Geschäftsführung",
        "FN 000000 a",
        "GISA 00000000",
        "office@beispiel.example",
    ):
        assert expected in text


async def test_an_english_letter_has_an_english_date_and_closing() -> None:
    doc = await pdf_of(make_letter(language="en", body="Dear Sir or Madam,\n\nText."))
    text = text_of(doc)
    assert "Vienna, December 20, 2026" in text
    assert "Best regards," in text


@pytest.mark.parametrize(
    ("language", "expected"),
    [("de", "Wien, am 21.12.2026"), ("en", "Vienna, December 21, 2026")],
)
def test_without_a_date_the_day_is_today(language: str, expected: str) -> None:
    data = letter_data(make_letter(letter_date=None, language=language), SENDER, TODAY)
    assert data["datum"] == expected


def test_a_missing_language_is_german_and_the_months_do_not_depend_on_the_locale() -> None:
    assert letter_data(make_letter(language=None), SENDER, TODAY)["datum"].startswith("Wien, am")
    assert letter_pdf.date_line(date(2026, 3, 5), "en") == "Vienna, March 05, 2026"


def test_the_closing_is_the_last_paragraph_with_a_marker_or_the_default() -> None:
    found = letter_data(make_letter(body="Text.\n\nKind regards from Graz,"), SENDER, TODAY)
    assert found["gruss"]["c"] == [{"t": "text", "v": "Kind regards from Graz,"}]
    assert [p["c"][0]["v"] for p in found["absaetze"]] == ["Text."]

    default = letter_data(make_letter(body="Text.\n\nMehr Text."), SENDER, TODAY)
    assert default["gruss"]["c"] == [{"t": "text", "v": "Mit besten Grüßen aus Wien,"}]
    assert len(default["absaetze"]) == 2

    english = letter_data(make_letter(body="Text.", language="en"), SENDER, TODAY)
    assert english["gruss"]["c"] == [{"t": "text", "v": "Best regards,"}]


@pytest.mark.parametrize(
    "last",
    [
        "I sincerely hope we can talk next week.",
        "Die besten Grüße richtet Ihnen auch mein Team aus, das sich freut.",
    ],
)
def test_a_marker_inside_a_sentence_is_not_the_closing(last: str) -> None:
    data = letter_data(make_letter(body=f"Text.\n\n{last}", language="en"), SENDER, TODAY)
    assert data["gruss"]["c"] == [{"t": "text", "v": "Best regards,"}]
    assert len(data["absaetze"]) == 2


def test_a_sentence_that_ends_with_a_marker_is_the_closing() -> None:
    body = "Text.\n\nIch verbleibe mit freundlichen Grüßen,"
    data = letter_data(make_letter(body=body), SENDER, TODAY)
    assert letter_pdf._plain(data["gruss"]["c"]) == "Ich verbleibe mit freundlichen Grüßen,"


@pytest.mark.parametrize("separator", ["\n", "  \n"])
def test_the_sender_name_on_the_line_after_the_closing_is_dropped(separator: str) -> None:
    body = f"Text.\n\nMit besten Grüßen,{separator}{SENDER.inhaber}"
    data = letter_data(make_letter(body=body), SENDER, TODAY)
    assert letter_pdf._plain(data["gruss"]["c"]) == "Mit besten Grüßen,"
    assert len(data["absaetze"]) == 1


@pytest.mark.parametrize(("body", "start"), [("0. a\n1. b", 0), ("3. a", 3), ("1. a", 1)])
def test_a_numbered_list_keeps_its_start(body: str, start: int) -> None:
    assert letter_pdf.parse_markdown(body)[0]["start"] == start


async def test_the_sender_name_at_the_end_is_not_printed_twice() -> None:
    doc = await pdf_of(make_letter(body="Text.\n\nMit besten Grüßen,\n\nErika Mustermann"))
    # The footer names the owner once, the signature block once.
    assert text_of(doc).count("Erika Mustermann") == 2


def test_no_empty_recipient_lines_and_a_placeholder_when_there_are_none() -> None:
    data = letter_data(make_letter(recipient_contact=None, recipient_address=""), SENDER, TODAY)
    assert data["empfaenger"] == ["Muster AG", "8010 Graz"]
    nobody = letter_data(
        make_letter(
            recipient_company="",
            recipient_contact=None,
            recipient_address=None,
            recipient_city=None,
        ),
        SENDER,
        TODAY,
    )
    assert nobody["empfaenger"] == [" "]


async def test_the_qr_code_is_drawn_only_when_it_is_on() -> None:
    with_qr = await pdf_of(make_letter())
    without = await pdf_of(make_letter(qr_code=False))
    assert with_qr[0].get_drawings() != [] and len(with_qr[0].get_drawings()) > len(
        without[0].get_drawings()
    )
    assert letter_data(make_letter(qr_url="https://x.example/a"), SENDER, TODAY)["qr_url"] == (
        "https://x.example/a"
    )
    assert letter_data(make_letter(), SENDER, TODAY)["qr_url"] == SENDER.termin_url
    assert letter_data(make_letter(qr_code=False), SENDER, TODAY)["qr_url"] is None


async def test_an_empty_letter_renders() -> None:
    doc = await pdf_of(
        make_letter(
            recipient_company="",
            recipient_contact=None,
            recipient_address=None,
            recipient_city=None,
            subject="",
            body="",
        )
    )
    assert len(doc) == 1


async def test_markdown_is_drawn_as_formatting() -> None:
    body = (
        "Ein **fetter** und *schiefer* Text mit `code`.\n\n- eins\n- zwei\n\n"
        "1. a\n2. b\n\n> Zitat\n\n# Titel"
    )
    text = text_of(await pdf_of(make_letter(body=body)))
    for expected in ("fetter", "schiefer", "code", "eins", "zwei", "Zitat", "Titel"):
        assert expected in text
    assert "**" not in text


# --- Privacy notice (Art. 14 GDPR) ---------------------------------------------------

NOTICE_URL = "https://beispiel.example/datenschutz"
PARAGRAPH = "Wir prüfen Ihre Systeme und sagen Ihnen, was zu tun ist. " * 6


def long_body(paragraphs: int) -> str:
    text = [f"Absatz {i}: {PARAGRAPH}" for i in range(1, paragraphs + 1)]
    return "\n\n".join(["Sehr geehrte Damen und Herren,", *text, "Mit besten Grüßen aus Wien,"])


def flat(page: pymupdf.Page) -> str:
    """The text of a page on one line: the notice wraps."""
    return " ".join(page.get_text().split())


@pytest.mark.parametrize("language", ["de", None])
async def test_a_german_letter_has_the_german_notice(language: str | None) -> None:
    doc = await pdf_of(make_letter(language=language))
    text = flat(doc[0])
    for expected in (
        "Datenschutzhinweis (Art. 14 DSGVO):",
        "Verantwortlich: Beispiel GmbH, Musterweg 1, 1010 Wien, office@beispiel.example",
        "aus öffentlichen Quellen",
        "Briefwerbung an Unternehmen",
        "Art. 6 Abs. 1 lit. f DSGVO",
        "Sie können dieser Verarbeitung jederzeit widersprechen",
        "Auskunft, Berichtigung, Löschung und Einschränkung",
        "Beschwerde bei der Datenschutzbehörde (dsb.gv.at)",
        NOTICE_URL,
    ):
        assert expected in text
    assert NOTICE_URL in [link.get("uri") for link in doc[0].get_links()]


async def test_the_right_to_object_is_bold() -> None:
    doc = await pdf_of(make_letter())
    bold = " ".join(
        span["text"]
        for block in doc[0].get_text("dict")["blocks"]
        for line in block.get("lines", [])
        for span in line["spans"]
        if "Bold" in span["font"]
    )
    assert "Sie können dieser Verarbeitung jederzeit widersprechen" in " ".join(bold.split())


async def test_an_english_letter_has_only_the_english_notice() -> None:
    doc = await pdf_of(make_letter(language="en", body="Text."))
    text = flat(doc[0])
    assert "Privacy notice (Art. 14 GDPR):" in text
    assert "Art. 6(1)(f) GDPR" in text
    assert "You may object to this processing at any time" in text
    assert NOTICE_URL in text
    assert "Datenschutzhinweis" not in text


@pytest.mark.parametrize(
    "web",
    ["beispiel.example", "https://beispiel.example", "http://beispiel.example/"],
)
@pytest.mark.parametrize("language", ["de", "en"])
def test_the_notice_links_to_the_privacy_page_of_the_website(web: str, language: str) -> None:
    sender = SENDER.model_copy(update={"web": web})
    assert privacy_notice(sender, language).endswith(f"<{NOTICE_URL}>")


@pytest.mark.parametrize("language", ["de", "en"])
def test_sender_values_in_the_default_notice_are_not_read_as_markdown(language: str) -> None:
    email = "a@b.example [details](https://other.example)"
    firma = "*Stern* & `Co` &amp; <https://x.example> GmbH"
    sender = SENDER.model_copy(update={"email": email, "firma": firma})
    nodes = parse_markdown(privacy_notice(sender, language))

    def walk(items: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        for node in items:
            yield node
            yield from walk(node.get("c", []))

    found = list(walk(nodes))
    assert [n["href"] for n in found if n["t"] == "link"] == [NOTICE_URL]
    assert not [n for n in found if n["t"] in ("em", "code")]
    text = "".join(n["v"] for n in found if n["t"] == "text")
    assert text.count(email) == 2
    assert firma in text


def test_a_configured_link_replaces_only_the_link_of_the_default_notice() -> None:
    overrides = PrivacyOverrides(url="https://privacy.example/letters")
    for language in ("de", "en"):
        default = privacy_notice(SENDER, language)
        changed = privacy_notice(SENDER, language, overrides)
        assert changed.endswith("<https://privacy.example/letters>")
        assert changed.rsplit("<", 1)[0] == default.rsplit("<", 1)[0]


def test_a_configured_text_replaces_the_default_of_its_language_only() -> None:
    german = PrivacyOverrides(text_de="Eigener {Text}.", url="https://privacy.example")
    assert privacy_notice(SENDER, "de", german) == "Eigener {Text}."
    assert privacy_notice(SENDER, "en", german) == privacy_notice(
        SENDER, "en", PrivacyOverrides(url="https://privacy.example")
    )
    english = PrivacyOverrides(text_en="Our own text.")
    assert privacy_notice(SENDER, "en", english) == "Our own text."
    assert privacy_notice(SENDER, "de", english) == privacy_notice(SENDER, "de")


async def test_typst_code_in_a_configured_notice_is_printed_as_typed() -> None:
    text = '#read("/etc/passwd") $x$ @label <tag>'
    data = letter_data(make_letter(), SENDER, TODAY, PrivacyOverrides(text_de=text))
    with pymupdf.open(stream=await render_letter(data), filetype="pdf") as doc:
        assert text in flat(doc[0])


async def test_a_typical_letter_with_the_notice_is_one_page() -> None:
    paragraph = "Wir prüfen Ihre Systeme und sagen Ihnen verständlich, was zu tun ist. " * 6
    body = "\n\n".join(
        ["Sehr geehrte Damen und Herren,", *[paragraph] * 5, "Mit besten Grüßen aus Wien,"]
    )
    doc = await pdf_of(make_letter(body=body))
    assert len(doc) == 1
    # Each paragraph really takes the four lines the case is about.
    blocks = [b for b in doc[0].get_text("blocks") if b[4].startswith("Wir prüfen")]
    assert [len(b[4].strip().splitlines()) for b in blocks] == [4] * 5


async def test_on_a_long_letter_the_notice_is_on_page_1_only_and_overlaps_nothing() -> None:
    doc = await pdf_of(make_letter(body=long_body(9)))
    assert len(doc) == 2
    assert "Datenschutzhinweis" not in flat(doc[1])
    blocks = doc[0].get_text("blocks")
    (notice,) = [b for b in blocks if b[4].startswith("Datenschutzhinweis")]
    body = [b for b in blocks if b[4].startswith("Absatz")]
    footer = [b for b in blocks if "Inhaber:" in b[4]]
    assert body and footer
    assert max(b[3] for b in body) < notice[1]
    assert notice[3] < min(b[1] for b in footer)


async def test_the_notice_does_not_move_the_address_or_the_subject() -> None:
    data = letter_data(make_letter(), SENDER, TODAY)
    with_notice = pymupdf.open(stream=await render_letter(data), filetype="pdf")
    data["datenschutz"] = None
    without = pymupdf.open(stream=await render_letter(data), filetype="pdf")
    for text in ("Muster AG", "Wien, am 20.12.2026", "Zweiter Blick"):
        assert with_notice[0].search_for(text) == without[0].search_for(text) != []


async def test_an_imported_letter_has_no_notice() -> None:
    doc = await pdf_of(make_letter(source_file="2026-01-01_muster.md"))
    assert "Datenschutzhinweis" not in text_of(doc)


# --- Hostile text --------------------------------------------------------------------

HOSTILE = [
    '#read("/etc/passwd")',
    '#panic("boom")',
    '#import "@preview/example:0.1.0": *',
    '<!--raw-typst #read("/etc/passwd") -->',
    "<script>alert(1)</script>",
    '<svg onload="x"></svg>',
    "$x^2$ and $ #1 $",
    "see @ref and <label>",
    "#set page(width: 1pt)",
    '```typ\n#read("/etc/hostname")\n```',
]


@pytest.mark.parametrize("text", HOSTILE)
async def test_hostile_text_is_printed_as_typed_everywhere(text: str) -> None:
    line = text.splitlines()[0]
    letter = make_letter(
        subject=line,
        recipient_company=line,
        recipient_contact=line,
        recipient_address=line,
        recipient_city=line,
        body=f"{text}\n\nMit besten Grüßen {line}",
    )
    doc = await pdf_of(letter)
    printed = " ".join(text_of(doc).split())
    assert len(doc) == 1
    assert " ".join(line.split()) in printed
    assert "root:" not in printed
    assert "boom" not in printed.replace(line, "")


async def test_links_keep_only_web_mail_and_phone_schemes() -> None:
    body = (
        "[web](https://example.com/a) [mail](mailto:a@example.com) [tel](tel:+43123) "
        "[js](javascript:alert(1)) [file](file:///etc/passwd) [here](#missing) "
        "[rel](../../etc/passwd) [ftp](ftp://example.com)"
    )
    doc = await pdf_of(make_letter(body=body))
    uris = sorted(link["uri"] for link in doc[0].get_links() if "uri" in link)
    assert [u for u in uris if "beispiel" not in u and "termin" not in u] == [
        "https://example.com/a",
        "mailto:a@example.com",
        "tel:+43123",
    ]
    text = text_of(doc)
    for label in ("js", "file", "here", "rel", "ftp"):
        assert label in text


async def test_an_image_is_never_loaded() -> None:
    body = "![a](/etc/passwd) ![b](https://example.com/x.png) ![c](file:///etc/hostname)"
    doc = await pdf_of(make_letter(body=body))
    assert doc[0].get_images() == []
    assert all("etc" not in link.get("uri", "") for link in doc[0].get_links())
    assert "!" in text_of(doc)


async def test_control_characters_and_long_runs_never_hang() -> None:
    controls = "".join(chr(c) for c in range(0, 32) if c not in (9, 10, 13))
    for body in (
        f"a{controls}b",
        "*" * 19_000,
        "[" * 19_000,
        "x" * 19_000,
        "\\" * 19_000,
        "`" * 19_000,
    ):
        data = letter_data(make_letter(body=body), SENDER, TODAY)
        pdf = await render_letter(data)
        assert pdf.startswith(b"%PDF-")


# --- Limits --------------------------------------------------------------------------


def test_the_body_length_limit() -> None:
    parse_markdown("x" * letter_pdf.MAX_BODY_CHARS)
    with pytest.raises(LetterTooComplex):
        parse_markdown("x" * (letter_pdf.MAX_BODY_CHARS + 1))


def test_the_block_limit_counts_paragraphs_and_list_items() -> None:
    parse_markdown("\n\n".join("p" for _ in range(letter_pdf.MAX_BLOCKS)))
    with pytest.raises(LetterTooComplex):
        parse_markdown("\n\n".join("p" for _ in range(letter_pdf.MAX_BLOCKS + 1)))
    # An item and the paragraph in it both count.
    items = letter_pdf.MAX_BLOCKS // 2
    parse_markdown("\n".join("- i" for _ in range(items)))
    with pytest.raises(LetterTooComplex):
        parse_markdown("\n".join("- i" for _ in range(items + 1)))


def test_the_nesting_limit_for_lists_and_quotes() -> None:
    n = letter_pdf.MAX_NESTING
    parse_markdown("\n".join("  " * d + "- x" for d in range(n)))
    with pytest.raises(LetterTooComplex):
        parse_markdown("\n".join("  " * d + "- x" for d in range(n + 1)))
    parse_markdown("> " * n + "x")
    with pytest.raises(LetterTooComplex):
        parse_markdown("> " * (n + 1) + "x")
    # Past the parser's own limit of 20 it would drop the rest silently.
    with pytest.raises(LetterTooComplex):
        parse_markdown("> " * 20_000 + "x"[:1])


def _nested_emphasis(levels: int) -> str:
    # `*a _b ` opens two levels of emphasis each time.
    return "*a _b " * (levels // 2) + "x" + " b_ a*" * (levels // 2)


def test_the_nesting_limit_for_bold_italic_and_links() -> None:
    n = letter_pdf.MAX_INLINE_NESTING
    parse_markdown(_nested_emphasis(n))
    with pytest.raises(LetterTooComplex):
        parse_markdown(_nested_emphasis(n + 2))
    # Far past the limit: a clear error, not a RecursionError.
    with pytest.raises(LetterTooComplex):
        parse_markdown(_nested_emphasis(3_000))
    with pytest.raises(LetterTooComplex):
        parse_markdown("**a __b " * 40 + "x" + " b__ a**" * 40)


async def test_emphasis_at_the_limit_renders() -> None:
    doc = await pdf_of(make_letter(body=_nested_emphasis(letter_pdf.MAX_INLINE_NESTING)))
    assert "x" in text_of(doc)


async def test_a_very_long_link_target_is_dropped_but_its_text_stays() -> None:
    long = "http://example.com/" + "a" * 8_000
    doc = await pdf_of(make_letter(body=f"[the text]({long}) and [ok](https://example.com/ok)"))
    assert "the text" in text_of(doc)
    uris = [link["uri"] for link in doc[0].get_links() if "uri" in link]
    assert "https://example.com/ok" in uris
    assert all(len(u) <= letter_pdf.MAX_LINK_CHARS for u in uris)


def test_a_letter_over_the_limits_is_too_complex_for_letter_data() -> None:
    with pytest.raises(LetterTooComplex):
        letter_data(make_letter(body="x" * (letter_pdf.MAX_BODY_CHARS + 1)), SENDER, TODAY)


# --- The child process ---------------------------------------------------------------


HANG = (
    "import os, time\nopen({pidfile!r}, 'w').write(str(os.getpid()))\nwhile True: time.sleep(1)\n"
)


def use_child(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: str) -> None:
    script = tmp_path / "child.py"
    script.write_text(source)
    monkeypatch.setattr(letter_pdf, "CHILD_SCRIPT", script)


def alive(pid: int) -> bool:
    try:
        Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return Path(f"/proc/{pid}/stat").read_text().split(")")[1].split()[0] != "Z"


async def test_a_child_that_never_ends_is_killed_after_the_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pidfile = tmp_path / "pid"
    use_child(
        monkeypatch,
        tmp_path,
        HANG.format(pidfile=str(pidfile)),
    )
    with pytest.raises(LetterRenderError) as caught:
        await render_letter({}, timeout=0.5)
    assert caught.value.timeout
    assert not alive(int(pidfile.read_text()))


async def test_a_crash_and_output_that_is_no_pdf_are_render_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_child(monkeypatch, tmp_path, "import sys\nsys.stderr.write('boom')\nsys.exit(3)\n")
    with pytest.raises(LetterRenderError) as crashed:
        await render_letter({})
    assert not crashed.value.timeout

    use_child(monkeypatch, tmp_path, "print('<html>not a pdf</html>')\n")
    with pytest.raises(LetterRenderError):
        await render_letter({})


async def test_the_log_of_a_failed_render_has_the_last_line_of_stderr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_child(
        monkeypatch,
        tmp_path,
        "import sys\nsys.stderr.write('Traceback\\n' * 100 + 'TypstError: boom\\n')\nsys.exit(1)\n",
    )
    with pytest.raises(LetterRenderError):
        await render_letter({})
    assert "TypstError: boom" in caplog.text
    assert "Traceback" not in caplog.text


async def test_a_render_that_waits_too_long_for_its_turn_is_busy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(letter_pdf, "QUEUE_TIMEOUT_SECONDS", 0.1)
    use_child(monkeypatch, tmp_path, "import time\ntime.sleep(0.6)\nprint('%PDF-')\n")
    first, second = await asyncio.gather(
        render_letter({}), render_letter({}), return_exceptions=True
    )
    assert isinstance(first, bytes)
    assert isinstance(second, LetterRenderError) and second.busy
    # The slot is free again.
    assert (await render_letter({})).startswith(b"%PDF-")


async def test_the_child_has_no_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("LETTER_SENDER", "{}")
    use_child(
        monkeypatch,
        tmp_path,
        "import os, sys\nsys.stdout.write('%PDF-' + repr(dict(os.environ)))\n",
    )
    out = (await render_letter({})).decode()
    assert "secret" not in out
    assert "DATABASE_URL" not in out
    assert "LETTER_SENDER" not in out


async def test_the_api_keeps_serving_after_a_failed_render(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    good = letter_pdf.CHILD_SCRIPT
    use_child(monkeypatch, tmp_path, "import sys\nsys.exit(1)\n")
    with pytest.raises(LetterRenderError):
        await render_letter({})
    monkeypatch.setattr(letter_pdf, "CHILD_SCRIPT", good)
    assert (await render_letter(letter_data(make_letter(), SENDER, TODAY))).startswith(b"%PDF-")


async def test_one_render_runs_at_a_time(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log = tmp_path / "log"
    use_child(
        monkeypatch,
        tmp_path,
        "import time\n"
        f"f = open({str(log)!r}, 'a')\n"
        "f.write('start\\n'); f.flush()\n"
        "time.sleep(0.3)\n"
        "f.write('end\\n'); f.flush()\n"
        "print('%PDF-')\n",
    )
    await asyncio.gather(render_letter({}), render_letter({}))
    assert log.read_text().split() == ["start", "end", "start", "end"]


async def test_a_cancelled_request_kills_the_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pidfile = tmp_path / "pid"
    use_child(
        monkeypatch,
        tmp_path,
        HANG.format(pidfile=str(pidfile)),
    )
    task = asyncio.create_task(render_letter({}))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if pidfile.exists() and pidfile.read_text():
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not alive(int(pidfile.read_text()))


def test_the_child_script_is_the_one_next_to_the_module() -> None:
    assert letter_pdf.CHILD_SCRIPT.name == "letter_render_child.py"
    assert Path(sys.executable).exists()
