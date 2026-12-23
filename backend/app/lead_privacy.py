"""Keep names of natural persons out of lead candidates' research text (GDPR.md).

A lead candidate is a company. Its free text (`entry_angle`, which holds the
research report) may state facts about the company, not name the people behind
it: until a letter goes out the person has not been informed, and Art. 14(3)(a)
GDPR allows one month to do that. So the import strips names before they are
stored, and `python -m app.cli redact-lead-reports` cleans what is stored.

This is a deterministic filter and a best effort, not a name recogniser. German
nouns are capitalised too, so a bare "Neue Website" cannot be told from a name.
It removes what is anchored by a cue: a title (Herr, Frau, Dr., Mag. ...), a role
(Geschäftsführer, Inhaber, CEO ...) next to a name, and personal profile links
and e-mail addresses. The operator reviews the dry run before applying it, and
GDPR.md says what the filter does not catch.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lead import LeadCandidate

REMOVED = "[name removed]"
REMOVED_LINK = "[personal link removed]"
REMOVED_MAIL = "[e-mail removed]"

_ROLES = (
    r"Gesch(?:ä|ae)ftsf(?:ü|ue)hrer(?:in)?|Gesellschafter(?:in)?|Inhaber(?:in)?|"
    r"Eigent(?:ü|ue)mer(?:in)?|Prokurist(?:in)?|Vorst(?:a|ä)nd(?:in)?|Vorstand|"
    r"Ansprechpartner(?:in)?|Kontaktperson|Betriebsleiter(?:in)?|Gr(?:ü|ue)nder(?:in)?|"
    r"Leiter(?:in)?|Obmann|Obfrau|"
    r"CEO|CTO|CFO|COO|CIO|CISO|Founder|Co-Founder|Owner|Managing Director|"
    r"Director|Head of [A-Z][\w&-]*|Contact person|Contact|Kontakt"
)
_NAME_PART = r"[A-ZÄÖÜ][a-zäöüßéèáíóúç'’]+"
# Name parts, titles, list entries, the role bracket and e-mail parts are repeated a
# bounded number of times; runs of letters or blanks stay open. The text is untrusted:
# time any new open repetition against a crafted input, as it can stall the request.
_NAME = rf"{_NAME_PART}(?:-{_NAME_PART}){{0,4}}"
_PARTICLE = r"(?:von|van|de|di|da|zu|der|el)"
_PERSON = rf"{_NAME}(?:[ \t]+{_PARTICLE})?(?:[ \t]+{_NAME}){{1,2}}"
_HONORIFIC = r"(?:Herrn?|Frau|Hr|Fr|Mr|Mrs|Ms)\.?"
_DEGREE = r"(?:(?:Dr|Mag|DI|Ing|Prof|MBA|MSc|FH|Dipl)\.?(?:-Ing\.?)?[ \t]+)"
_TITLE = rf"(?:{_DEGREE}|{_HONORIFIC}[ \t]+)"
# Whether a person starts here, in the fewest words that make one: much cheaper to
# look ahead for than `_PERSON`, and true in the same places.
_PERSON_AHEAD = rf"{_NAME}(?:[ \t]+{_PARTICLE})?[ \t]+{_NAME_PART}"


def _people(max_titles: int) -> str:
    """One person or a list of them, after up to `max_titles` leading titles."""
    # "Mag" reads as a title or as a name. The lookaheads leave one reading: a leading
    # title is a title whenever a full name still follows it. Without them a list of
    # titled names backtracks exponentially. So does "Aaund Aaund ..." unless "und" and
    # "and" need blanks around them: without, they end a name or separate two.
    return (
        rf"{_TITLE}{{0,{max_titles}}}(?!{_TITLE}{_PERSON_AHEAD}){_PERSON}"
        rf"(?:(?:[ \t]*[,&][ \t]*|[ \t]+(?:und|and)[ \t]+){_DEGREE}{{0,6}}"
        rf"(?!{_DEGREE}{_PERSON_AHEAD}){_PERSON}){{0,20}}"
    )


# "Herr Max Muster", "Frau Dr. Erika Muster", "Dr. Max Muster"
# After an honorific a single surname is enough ("Frau Meier").
_SURNAME = rf"(?:{_NAME}[ \t]+{_PARTICLE}[ \t]+)?{_NAME}(?:[ \t]+{_NAME})?"
_TITLED = re.compile(
    rf"\b(?:{_HONORIFIC}[ \t]+{_DEGREE}{{0,6}}{_SURNAME}|{_DEGREE}{{1,6}}{_PERSON})"
)
# "Geschäftsführer: Max Muster", "CEO is Max Muster", "Inhaberin Erika Muster"
_ROLE_THEN_NAME = re.compile(
    rf"(?P<role>\b(?:{_ROLES})\b(?:[ \t]*\([^)\n]{{0,200}}\))?"
    rf"(?:[ \t]*[:–—-][ \t]*|[ \t]+(?:ist|is|sind|are|war|was)[ \t]+|[ \t]+))"
    rf"(?P<name>{_people(6)})"
)
# "Max Muster, Geschäftsführer", "Max Muster (CEO)"
# Fewer leading titles here: this pattern is tried at every word, so each one costs
# time. No name is lost to it, as a match can start at a later title; with more than
# three, the first ones stay in the text.
_NAME_THEN_ROLE = re.compile(
    rf"(?P<name>{_people(3)})(?P<role>[ \t]*(?:,|\(|[–—-])[ \t]*(?:{_ROLES})\b)"
)
_PROFILE_LINK = re.compile(
    r"https?://(?:[\w-]+\.)?(?:linkedin\.com/(?:in|pub)/|xing\.com/(?:profile|pub)/|"
    r"facebook\.com/(?!pages/)|instagram\.com/|twitter\.com/|x\.com/)[^\s)>\]]*",
    re.IGNORECASE,
)
# Local part and label lengths are the limits of RFC 5321 and RFC 1035. No
# lookbehind on purpose: an address glued to a longer run still loses its last 64.
_EMAIL = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")
# Mailboxes of a company, not of a person.
_GENERIC_LOCAL = frozenset(
    {
        "info", "office", "kontakt", "contact", "mail", "hello", "hallo", "service", "support",
        "sales", "vertrieb", "buero", "büro", "team", "post", "anfrage", "admin", "jobs",
        "karriere", "bewerbung", "empfang", "marketing", "presse", "press", "datenschutz",
    }
)  # fmt: skip

_Repl = str | Callable[[re.Match[str]], str]


def _mail(match: re.Match[str]) -> str:
    local = match.group(0).split("@", 1)[0].casefold()
    return match.group(0) if local in _GENERIC_LOCAL else REMOVED_MAIL


def redact_person_names(text: str) -> tuple[str, int]:
    """`text` without the names, personal links and personal e-mail addresses it
    names, and how many such places were changed."""
    changed = 0

    def run(pattern: re.Pattern[str], repl: _Repl, value: str) -> str:
        nonlocal changed
        result, n = pattern.subn(repl, value)
        changed += n
        return result

    def keep_role(m: re.Match[str]) -> str:
        return m.group("role") + REMOVED

    def keep_tail(m: re.Match[str]) -> str:
        return REMOVED + m.group("role")

    out = run(_PROFILE_LINK, REMOVED_LINK, text)
    before_mail = out
    out = _EMAIL.sub(_mail, out)
    changed += out.count(REMOVED_MAIL) - before_mail.count(REMOVED_MAIL)
    out = run(_ROLE_THEN_NAME, keep_role, out)
    out = run(_NAME_THEN_ROLE, keep_tail, out)
    out = run(_TITLED, REMOVED, out)
    return out, changed


@dataclass
class RedactionReport:
    candidates: int = 0
    places: int = 0
    # (company, the changed lines as they read afterwards), for the dry run.
    examples: list[tuple[str, list[str]]] = field(default_factory=list)

    def lines(self, *, apply: bool) -> list[str]:
        out = [
            f"{'Cleaned' if apply else 'Would clean'} {self.places} place(s) "
            f"in {self.candidates} report(s)."
        ]
        for company, changed in self.examples:
            out.append(f"  {company}")
            out.extend(f"    {line}" for line in changed)
        if not apply:
            out.append("Dry run: nothing was written. Run again with --apply.")
        return out


async def redact_lead_reports(
    session: AsyncSession, user_id: UUID, *, apply: bool
) -> RedactionReport:
    """Strip names from the stored reports of one user's candidates. Commits
    only with `apply`; the dry run leaves the session unchanged."""
    report = RedactionReport()
    for candidate in await session.scalars(
        select(LeadCandidate)
        .where(LeadCandidate.user_id == user_id, LeadCandidate.entry_angle.is_not(None))
        .order_by(LeadCandidate.company_name, LeadCandidate.id)
    ):
        assert candidate.entry_angle is not None
        cleaned, places = redact_person_names(candidate.entry_angle)
        if not places:
            continue
        report.candidates += 1
        report.places += places
        old_lines = set(candidate.entry_angle.splitlines())
        report.examples.append(
            (
                candidate.company_name,
                [line for line in cleaned.splitlines() if line not in old_lines],
            )
        )
        if apply:
            candidate.entry_angle = cleaned
    if apply:
        await session.commit()
    return report
