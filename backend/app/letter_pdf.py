"""Letters as PDF (#536): the letter data and the render in a child process.

The look is the DIN 5008 letter of niecke-it-consulting (`templates/letter/`).
Letter text is data only. It is parsed as Markdown here, in Python, into a small
tree of allowed nodes (paragraph, heading, lists, quote, code, and text, code,
strong, emphasis, line break, link); the template draws exactly those and never
calls `eval`. Raw HTML, images and reference links are switched off in the
parser, so they print as the text typed. A link survives only with a web, mail
or phone scheme. Nothing a letter says can run Typst code, read a file or load
a URL.

The compiler runs in a separate process (`letter_render_child.py`) with an
empty environment, a CPU and memory limit and a wall-clock limit, one at a time
per API process.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import string
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.token import Token

from app.config import LetterSender

logger = logging.getLogger(__name__)

CHILD_SCRIPT = Path(__file__).resolve().parent / "letter_render_child.py"
RENDER_TIMEOUT_SECONDS = 15.0
# How long a request waits for its turn before it is told to try again.
QUEUE_TIMEOUT_SECONDS = 15.0

# What a letter may hold. The form allows less; imported letters may not.
MAX_BODY_CHARS = 20_000
MAX_BLOCKS = 300
MAX_NESTING = 6
# Bold, italic and links inside each other. Typst reads about 128 levels of JSON
# and each level costs two, so this stays far below.
MAX_INLINE_NESTING = 10
# A longer link target is dropped (its text stays): Typst refuses about 8 000.
MAX_LINK_CHARS = 2_000

LINK_SCHEMES = ("http:", "https:", "mailto:", "tel:")

# The language of the letter (`Letter.language`, NULL is German) → its default
# closing, the date line and the month names. Written out, not `strftime`,
# which follows the locale of the server.
CLOSING = {"de": "Mit besten Grüßen aus Wien,", "en": "Best regards,"}
MONTHS_EN = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


@dataclass(frozen=True)
class PrivacyOverrides:
    """What the company settings put in place of the default privacy notice."""

    url: str | None = None
    text_de: str | None = None
    text_en: str | None = None


def _literal(value: str) -> str:
    """`value` as Markdown that prints it as written."""
    return re.sub(f"([{re.escape(string.punctuation)}])", r"\\\1", value)


def privacy_notice(
    sender: LetterSender, language: str, overrides: PrivacyOverrides = PrivacyOverrides()
) -> str:
    """The Art. 14 GDPR notice at the foot of a letter, as Markdown. A text of
    the company's own is printed as written. The privacy page the default text
    links to is the configured one, else `/datenschutz` on the sender's website."""
    custom = overrides.text_en if language == "en" else overrides.text_de
    if custom:
        return custom
    web = sender.web.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
    url = overrides.url or f"https://{web}/datenschutz"
    email = _literal(sender.email)
    company = (sender.firma, sender.adresse_zeile1, sender.adresse_zeile2)
    controller = ", ".join([*map(_literal, company), email])
    # The right to object is a bold sentence of its own: Art. 21(4) wants it
    # apart from the other information.
    if language == "en":
        return (
            f"**Privacy notice (Art. 14 GDPR):** Controller: {controller}. "
            "Your contact details (name, role, business address) come from public sources "
            "(e.g. the company register, the WKO company directory, website imprints) and are "
            "processed for postal advertising to businesses on the basis of our legitimate "
            "interest (Art. 6(1)(f) GDPR). They are deleted 2 years after the last contact. "
            "**You may object to this processing at any time** (Art. 21 GDPR), informally by "
            f"e-mail to {email}. You also have the right of access, rectification, "
            "erasure and restriction, and the right to lodge a complaint with the Austrian Data "
            f"Protection Authority (Datenschutzbehörde, dsb.gv.at). More: <{url}>"
        )
    return (
        f"**Datenschutzhinweis (Art. 14 DSGVO):** Verantwortlich: {controller}. "
        "Ihre Kontaktdaten (Name, Funktion, Firmenanschrift) stammen aus öffentlichen Quellen "
        "(z. B. Firmenbuch, WKO-Firmenverzeichnis, Impressum) und werden auf Grundlage unseres "
        "berechtigten Interesses (Art. 6 Abs. 1 lit. f DSGVO) für Briefwerbung an Unternehmen "
        "verarbeitet und 2 Jahre nach dem letzten Kontakt gelöscht. "
        "**Sie können dieser Verarbeitung jederzeit widersprechen** (Art. 21 DSGVO), formlos an "
        f"{email}. Sie haben außerdem das Recht auf Auskunft, Berichtigung, Löschung und "
        "Einschränkung sowie auf Beschwerde bei der Datenschutzbehörde (dsb.gv.at). "
        f"Mehr: <{url}>"
    )


# A last paragraph that starts or ends with one of these is the closing. Not
# anywhere in it: "I sincerely hope ..." is body text.
CLOSING_MARKERS = (
    "mit besten grüßen",
    "mit freundlichen grüßen",
    "freundliche grüße",
    "beste grüße",
    "best regards",
    "kind regards",
    "sincerely",
    "warm regards",
)

Node = dict[str, Any]


class LetterTooComplex(ValueError):
    """The letter is longer or more nested than a letter should be."""


class LetterRenderError(RuntimeError):
    """The compiler was busy, timed out, crashed or did not produce a PDF."""

    def __init__(self, message: str, *, timeout: bool = False, busy: bool = False) -> None:
        super().__init__(message)
        self.timeout = timeout
        self.busy = busy


# ── Markdown → tree ─────────────────────────────────────────────────────────


def _parser() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False})
    # image: `![x](file)` prints as `!` and an ordinary link; nothing is loaded.
    # reference: `[a]: url` lines stay text. html_*: tags print as typed.
    md.disable(["image", "html_block", "html_inline", "reference"])
    return md


_MD = _parser()


class _Walker:
    def __init__(self) -> None:
        self.blocks = 0

    def count(self) -> None:
        self.blocks += 1
        if self.blocks > MAX_BLOCKS:
            raise LetterTooComplex(f"The letter has more than {MAX_BLOCKS} paragraphs and items")

    def blocks_of(self, tokens: list[Token], depth: int) -> list[Node]:
        """The block nodes of a flat token list (one nesting level at a time)."""
        out: list[Node] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            end = self._close(tokens, i)
            inner = tokens[i + 1 : end]
            if tok.type == "paragraph_open":
                self.count()
                out.append({"t": "p", "c": self.inline(inner[0].children or [])})
            elif tok.type == "heading_open":
                self.count()
                out.append({"t": "h", "c": self.inline(inner[0].children or [])})
            elif tok.type in ("bullet_list_open", "ordered_list_open"):
                if depth + 1 > MAX_NESTING:
                    raise LetterTooComplex(f"The letter nests lists more than {MAX_NESTING} deep")
                items = []
                for item in self._children(tokens, i, end, "list_item_open"):
                    self.count()
                    items.append(self.blocks_of(item, depth + 1))
                if tok.type == "bullet_list_open":
                    out.append({"t": "ul", "items": items})
                else:
                    # 0 is a valid start; only a missing one means 1.
                    first = tok.attrGet("start")
                    start = 1 if first is None else int(first)
                    out.append({"t": "ol", "start": start, "items": items})
            elif tok.type == "blockquote_open":
                if depth + 1 > MAX_NESTING:
                    raise LetterTooComplex(f"The letter nests quotes more than {MAX_NESTING} deep")
                self.count()
                out.append({"t": "quote", "c": self.blocks_of(inner, depth + 1)})
            elif tok.type in ("fence", "code_block"):
                self.count()
                out.append({"t": "code", "v": tok.content.rstrip("\n")})
                end = i  # leaf token: no closing token
            elif tok.type == "hr":
                end = i
            i = end + 1
        return out

    @staticmethod
    def _close(tokens: list[Token], i: int) -> int:
        """The index of the token that closes the one at `i` (itself for a leaf)."""
        tok = tokens[i]
        if tok.nesting != 1:
            return i
        level = 0
        for j in range(i, len(tokens)):
            level += tokens[j].nesting
            if level == 0:
                return j
        return len(tokens) - 1

    def _children(
        self, tokens: list[Token], start: int, end: int, open_type: str
    ) -> list[list[Token]]:
        """The token lists of the direct children of the container at `start`."""
        items: list[list[Token]] = []
        j = start + 1
        while j < end:
            close = self._close(tokens, j)
            if tokens[j].type == open_type:
                items.append(tokens[j + 1 : close])
            j = close + 1
        return items

    def inline(self, tokens: list[Token]) -> list[Node]:
        """The inline nodes of one paragraph."""
        out: list[Node] = []
        stack: list[tuple[Node, list[Node]]] = []
        cur = out
        for tok in tokens:
            if tok.type == "text":
                cur.append({"t": "text", "v": tok.content})
            elif tok.type == "code_inline":
                cur.append({"t": "code", "v": tok.content})
            elif tok.type in ("softbreak", "hardbreak"):
                # A soft break is a space in a paragraph, as in HTML.
                # It stays marked: it still ends a line of the text.
                cur.append(
                    {"t": "br"}
                    if tok.type == "hardbreak"
                    else {"t": "text", "v": " ", "soft": True}
                )
            elif tok.type in ("strong_open", "em_open", "link_open"):
                node: Node = {"t": {"strong_open": "strong", "em_open": "em"}.get(tok.type, "link")}
                if tok.type == "link_open":
                    node["href"] = tok.attrGet("href") or ""
                node["c"] = []
                if len(stack) >= MAX_INLINE_NESTING:
                    raise LetterTooComplex(
                        f"The letter nests bold, italic and links deeper than {MAX_INLINE_NESTING}"
                    )
                stack.append((node, cur))
                cur = node["c"]
            elif tok.type in ("strong_close", "em_close", "link_close") and stack:
                node, parent = stack.pop()
                cur = parent
                if node["t"] == "link" and (
                    not str(node["href"]).lower().startswith(LINK_SCHEMES)
                    or len(str(node["href"])) > MAX_LINK_CHARS
                ):
                    parent.extend(node["c"])  # keep the text, drop the link
                elif node["t"] == "link" and not node["c"]:
                    continue
                else:
                    parent.append(node)
            # Anything else (images, html) is switched off in the parser.
        return out


def parse_markdown(text: str) -> list[Node]:
    """The block nodes of a letter text. Raises `LetterTooComplex`."""
    if len(text) > MAX_BODY_CHARS:
        raise LetterTooComplex(f"The letter text is longer than {MAX_BODY_CHARS} characters")
    tokens = _MD.parse(text)
    return _Walker().blocks_of(tokens, 0)


def _plain(nodes: list[Node]) -> str:
    out = []
    for n in nodes:
        if n["t"] in ("text", "code"):
            out.append(n["v"])
        elif n["t"] == "br":
            out.append(" ")
        else:
            out.append(_plain(n.get("c", [])))
    return "".join(out)


def has_text(nodes: list[Node]) -> bool:
    """Whether these block or inline nodes print anything but blank space."""
    return any(
        (n["t"] in ("text", "code") and n["v"].strip() != "")
        or has_text(n.get("c", []))
        or any(has_text(item) for item in n.get("items", []))
        for n in nodes
    )


def _text_node(value: str) -> list[Node]:
    return [{"t": "text", "v": value}]


def _without_last_line(nodes: list[Node], line: str) -> list[Node]:
    """`nodes` without their last line if that line is `line`, else unchanged."""
    for i in range(len(nodes) - 1, -1, -1):
        if nodes[i]["t"] == "br" or nodes[i].get("soft"):
            if _plain(nodes[i + 1 :]).strip().lower() == line.strip().lower():
                return nodes[:i]
            break
    return nodes


def _is_closing(text: str) -> bool:
    text = text.strip().lower().rstrip(" ,.!")
    return text.startswith(CLOSING_MARKERS) or text.endswith(CLOSING_MARKERS)


# ── Letter → data ───────────────────────────────────────────────────────────


def date_line(day: date, language: str) -> str:
    if language == "en":
        return f"Vienna, {MONTHS_EN[day.month - 1]} {day.day:02d}, {day.year}"
    return f"Wien, am {day.day:02d}.{day.month:02d}.{day.year}"


def letter_data(
    letter: Any,
    sender: LetterSender,
    today: date,
    overrides: PrivacyOverrides = PrivacyOverrides(),
) -> dict[str, Any]:
    """The data the template draws, from anything with the `Letter` columns as
    attributes. Follows `erzeuge_brief_pdf` of the existing generator.

    Raises `LetterTooComplex`.
    """
    language = "en" if letter.language == "en" else "de"
    day = letter.letter_date or today

    lines = [
        line
        for line in (
            letter.recipient_company,
            letter.recipient_contact,
            letter.recipient_address,
            letter.recipient_city,
        )
        if line and line.strip()
    ]
    # The template reads line 0.
    if not lines:
        lines = [" "]

    blocks = parse_markdown(letter.body or "")
    # A trailing line that is the sender's own name is drawn by the closing block.
    if (
        blocks
        and blocks[-1]["t"] == "p"
        and _plain(blocks[-1]["c"]).strip().lower() == sender.inhaber.strip().lower()
    ):
        blocks.pop()
    closing: Node = {"t": "p", "c": _text_node(CLOSING[language])}
    if blocks and blocks[-1]["t"] == "p":
        # The name may be a line of the closing paragraph itself.
        blocks[-1]["c"] = _without_last_line(blocks[-1]["c"], sender.inhaber)
        if _is_closing(_plain(blocks[-1]["c"])):
            closing = blocks.pop()

    # An imported letter was sent before, without the notice: its PDF must not
    # claim otherwise. Its duplicate has no `source_file` and gets it.
    notice = (
        None if letter.source_file else parse_markdown(privacy_notice(sender, language, overrides))
    )

    qr_url = (letter.qr_url or sender.termin_url) if letter.qr_code else None
    return {
        "absender": sender.model_dump(),
        "empfaenger": lines,
        "datum": date_line(day, language),
        "betreff": letter.subject or " ",
        "absaetze": blocks,
        "gruss": closing,
        "qr_url": qr_url or None,
        "datenschutz": notice,
    }


# ── Render ──────────────────────────────────────────────────────────────────

# The API is one uvicorn process per pod, so one render at a time here means
# one at a time per pod. Created on first use, inside the running loop.
_render_slot: asyncio.Semaphore | None = None


def _slot() -> asyncio.Semaphore:
    global _render_slot
    if _render_slot is None:
        _render_slot = asyncio.Semaphore(1)
    return _render_slot


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()


async def render_letter(data: dict[str, Any], *, timeout: float | None = None) -> bytes:
    """The PDF of `letter_data`. Raises `LetterRenderError`."""
    payload = json.dumps(data).encode()
    limit = RENDER_TIMEOUT_SECONDS if timeout is None else timeout
    slot = _slot()
    try:
        async with asyncio.timeout(QUEUE_TIMEOUT_SECONDS):
            await slot.acquire()
    except TimeoutError:
        raise LetterRenderError(
            "Other PDFs are still being rendered, try again in a moment", busy=True
        ) from None
    try:
        # env={}: the child has neither the database URL nor any key. -I: it
        # ignores the user site and the working directory too.
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(CHILD_SCRIPT),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={},
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(payload), timeout=limit)
        except TimeoutError:
            await _stop(proc)
            logger.error("letter render timed out after %ss", limit)
            raise LetterRenderError("The PDF took too long to render", timeout=True) from None
        except BaseException:
            # Also a cancelled request: never leave the child running.
            await _stop(proc)
            raise
    finally:
        slot.release()
    if proc.returncode != 0 or not stdout.startswith(b"%PDF-"):
        # The exit code and the last line of stderr (a traceback ends with the
        # error), never the letter text.
        lines = stderr.decode("utf-8", "replace").strip().splitlines()
        logger.error(
            "letter render failed: exit code %s, stderr %r",
            proc.returncode,
            lines[-1][:300] if lines else "",
        )
        raise LetterRenderError("The PDF could not be rendered")
    return stdout
