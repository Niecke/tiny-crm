"""One-time import of the separate lead-gen SQLite database into `lead_candidates` (#532).

`read_leads` reads the file (read-only, before Postgres is touched);
`import_leads` matches each company against what the user already has, inserts
the new ones and carries over "contacted" and "do not contact". The dry run is
the same code as the real run, rolled back, so its counts are the real ones.

Idempotent: a company is found again by Firmenbuch number, else by
`company_key` of its name (postcodes must agree when both sides have one), and
then only its status can go up (checked < contacted < dnc) and empty dates are
filled. Nothing else of an existing candidate is touched, so edits made in
tinyCRM survive a second run.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import one_at_a_time
from app.lead_privacy import redact_person_names
from app.leads import company_key, is_blocked, normalize_fn
from app.models.lead import LEAD_CATEGORIES, LEAD_VERDICTS, LeadBlock, LeadCandidate

SOURCE = "lead-gen database"
DNC_NOTE = (
    "Do not contact in the lead-gen database. The date is approximate: the source "
    "stores none, so it is the last update of the company's row."
)
BLOCK_NOTE = "Do not contact, imported from the lead-gen database"

_STATUS_RANK = {"checked": 0, "contacted": 1, "dnc": 2}

_REQUIRED = {
    "companies": {
        "id",
        "name",
        "fn",
        "domain",
        "plz",
        "status",
        "do_not_contact",
        "contacted_at",
        "created_at",
        "updated_at",
    },
    "checks": {
        "id",
        "company_id",
        "category",
        "score",
        "verdict",
        "entry_angle",
        "reason",
        "report_md",
        "sources_json",
    },
}

_QUERY = """
SELECT c.id, c.name, c.fn, c.domain, c.plz, c.status, c.do_not_contact,
       c.contacted_at, c.created_at, c.updated_at,
       ch.id AS check_id, ch.category, ch.score, ch.verdict, ch.entry_angle,
       ch.reason, ch.report_md, ch.sources_json
FROM companies c
LEFT JOIN checks ch ON ch.id = (SELECT MAX(id) FROM checks WHERE company_id = c.id)
ORDER BY c.id
"""


class LeadDatabaseError(Exception):
    """The file is not a readable lead-gen database."""


@dataclass
class SourceLead:
    name: str
    firmenbuch_number: str | None
    domain: str | None
    postal_code: str | None
    collected_on: date | None
    has_check: bool
    score: int | None
    verdict: str | None
    category: str | None
    entry_angle: str | None
    source_url: str | None
    status: str
    contacted_at: datetime | None
    dnc_at: datetime | None
    warnings: list[str] = field(default_factory=list)


@dataclass
class LeadImportReport:
    read: int = 0
    inserted: int = 0
    already_present: int = 0
    status_raised: int = 0
    skipped_blocked: int = 0
    blocks_added: int = 0
    without_check: int = 0
    inserted_by_status: Counter[str] = field(default_factory=Counter)
    inserted_by_verdict: Counter[str] = field(default_factory=Counter)
    contacted: list[str] = field(default_factory=list)
    dnc: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def lines(self, *, apply: bool) -> list[str]:
        out = [
            f"Rows read: {self.read}",
            f"{'Inserted' if apply else 'To insert'}: {self.inserted}",
            f"Already present: {self.already_present}",
            f"Status raised: {self.status_raised}",
            f"Skipped as blocked: {self.skipped_blocked}",
            f"Blocks {'added' if apply else 'to add'}: {self.blocks_added}",
            f"Rows without a check: {self.without_check}",
            "By status: " + _counts(self.inserted_by_status),
            "By verdict: " + _counts(self.inserted_by_verdict),
        ]
        if self.contacted:
            out.append("Contacted: " + "; ".join(self.contacted))
        if self.dnc:
            out.append("Do not contact: " + "; ".join(self.dnc))
        out.extend(f"Warning: {w}" for w in self.warnings)
        out.append("Applied." if apply else "Dry run: nothing written. Repeat with --apply.")
        return out


def _counts(counter: Counter[str]) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counter.items())) or "none"


def _timestamp(raw: object) -> datetime | None:
    """A source timestamp ("YYYY-MM-DD HH:MM:SS", SQLite CURRENT_TIMESTAMP) as UTC."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _text(raw: object) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _first_url(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    try:
        items = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(items, list):
        return None
    for item in items:
        url = item.get("url") if isinstance(item, dict) else item
        if isinstance(url, str) and url.strip().lower().startswith(("http://", "https://")):
            return url.strip()
    return None


def _entry_angle(row: sqlite3.Row) -> str | None:
    text = _report_text(row)
    # A candidate is a company: names of people stay out until a letter has
    # informed them (GDPR.md).
    return redact_person_names(text)[0] if text else None


def _report_text(row: sqlite3.Row) -> str | None:
    if report := _text(row["report_md"]):
        return report
    parts = []
    if angle := _text(row["entry_angle"]):
        parts.append(f"**Entry angle:** {angle}")
    if reason := _text(row["reason"]):
        parts.append(f"**Reason:** {reason}")
    return "\n\n".join(parts) or None


def _source_lead(row: sqlite3.Row) -> SourceLead:
    name = str(row["name"]).strip()
    warnings: list[str] = []
    has_check = row["check_id"] is not None

    score: int | None = None
    if row["score"] is not None:
        if isinstance(row["score"], int) and 0 <= row["score"] <= 10:
            score = row["score"]
        else:
            warnings.append(f"{name}: score {row['score']!r} is not 0-10, imported empty")

    verdict: str | None = None
    if raw := _text(row["verdict"]):
        verdict = raw.lower().replace(" ", "_")
        if verdict not in LEAD_VERDICTS:
            warnings.append(f"{name}: unknown verdict {raw!r}, imported empty")
            verdict = None

    category: str | None = None
    if raw := _text(row["category"]):
        lowered = raw.lower()
        if lowered in LEAD_CATEGORIES:
            category = lowered
        elif lowered != "not a fit":
            warnings.append(f"{name}: unknown category {raw!r}, imported empty")

    contacted_at = _timestamp(row["contacted_at"])
    updated = _timestamp(row["updated_at"])
    created = _timestamp(row["created_at"])
    if row["do_not_contact"]:
        status = "dnc"
    elif contacted_at is not None or row["status"] == "contacted":
        status = "contacted"
    else:
        status = "checked"

    raw_fn = _text(row["fn"])
    firmenbuch_number = normalize_fn(raw_fn)
    if raw_fn and firmenbuch_number is None:
        warnings.append(f"{name}: unreadable Firmenbuch number {raw_fn!r}, imported empty")

    return SourceLead(
        name=name,
        firmenbuch_number=firmenbuch_number,
        domain=_text(row["domain"]),
        postal_code=_text(row["plz"]),
        collected_on=created.date() if created else None,
        has_check=has_check,
        score=score,
        verdict=verdict,
        category=category,
        entry_angle=_entry_angle(row) if has_check else None,
        source_url=_first_url(row["sources_json"]),
        status=status,
        contacted_at=contacted_at,
        dnc_at=(updated or created) if status == "dnc" else None,
        warnings=warnings,
    )


def read_leads(path: Path) -> list[SourceLead]:
    """Every company of the lead-gen database with its newest check, read-only."""
    if not path.is_file():
        raise LeadDatabaseError(f"{path} is not a file")
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise LeadDatabaseError(f"cannot open {path}: {exc}") from None
    conn.row_factory = sqlite3.Row
    try:
        try:
            # Also catches a truncated copy, e.g. a cut-off pipe.
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise LeadDatabaseError(f"{path} is damaged (integrity check failed)")
            for table, needed in _REQUIRED.items():
                have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
                if not have:
                    raise LeadDatabaseError(
                        f"{path} is not a lead-gen database: it has no table {table}"
                    )
                if missing := sorted(needed - have):
                    raise LeadDatabaseError(
                        f"{path} is not a lead-gen database: {table} lacks {', '.join(missing)}"
                    )
            return [_source_lead(row) for row in conn.execute(_QUERY)]
        except sqlite3.Error as exc:
            raise LeadDatabaseError(f"{path} is not a readable SQLite database: {exc}") from None
    finally:
        conn.close()


def _postcodes_agree(a: str | None, b: str | None) -> bool:
    return a is None or b is None or a == b


class _Index:
    """The user's candidates by Firmenbuch number and by name key."""

    def __init__(self, candidates: list[LeadCandidate]) -> None:
        self.by_fn: dict[str, LeadCandidate] = {}
        self.by_key: dict[str, list[LeadCandidate]] = {}
        for candidate in candidates:
            self.add(candidate)

    def add(self, candidate: LeadCandidate) -> None:
        if candidate.firmenbuch_number:
            self.by_fn[candidate.firmenbuch_number] = candidate
        self.by_key.setdefault(company_key(candidate.company_name), []).append(candidate)

    def find(self, lead: SourceLead) -> LeadCandidate | None:
        if lead.firmenbuch_number and (hit := self.by_fn.get(lead.firmenbuch_number)):
            return hit
        for candidate in self.by_key.get(company_key(lead.name), []):
            if (
                lead.firmenbuch_number
                and candidate.firmenbuch_number
                and lead.firmenbuch_number != candidate.firmenbuch_number
            ):
                continue
            if _postcodes_agree(lead.postal_code, candidate.postal_code):
                return candidate
        return None


def _raise_status(candidate: LeadCandidate, lead: SourceLead) -> bool:
    """Raise the status and fill empty dates; never lower or overwrite. True if raised."""
    raised = _STATUS_RANK[lead.status] > _STATUS_RANK[candidate.status]
    if raised:
        candidate.status = lead.status
    if candidate.contacted_at is None and lead.contacted_at is not None:
        candidate.contacted_at = lead.contacted_at
    if lead.status == "dnc" and candidate.status == "dnc":
        if candidate.dnc_at is None:
            candidate.dnc_at = lead.dnc_at
        if candidate.dnc_note is None:
            candidate.dnc_note = DNC_NOTE
    return raised


async def import_leads(
    session: AsyncSession, user_id: UUID, leads: list[SourceLead], *, apply: bool
) -> LeadImportReport:
    """Import `leads` for `user_id`; commit if `apply`, else roll everything back."""
    report = LeadImportReport(read=len(leads))
    try:
        await one_at_a_time(session, f"import-leads:{user_id}")
        index = _Index(
            list(
                await session.scalars(select(LeadCandidate).where(LeadCandidate.user_id == user_id))
            )
        )
        for lead in leads:
            report.warnings.extend(lead.warnings)
            if not lead.name:
                report.warnings.append("a row without a company name was skipped")
                continue
            if not lead.has_check:
                report.without_check += 1
            if lead.status == "contacted":
                report.contacted.append(lead.name)
            elif lead.status == "dnc":
                report.dnc.append(lead.name)

            candidate = index.find(lead)
            if candidate is not None:
                report.already_present += 1
                if _raise_status(candidate, lead):
                    report.status_raised += 1
            elif await is_blocked(session, user_id, lead.name):
                report.skipped_blocked += 1
                continue
            else:
                candidate = LeadCandidate(
                    user_id=user_id,
                    company_name=lead.name,
                    postal_code=lead.postal_code,
                    firmenbuch_number=lead.firmenbuch_number,
                    domain=lead.domain,
                    source=SOURCE,
                    source_url=lead.source_url,
                    collected_on=lead.collected_on or datetime.now(UTC).date(),
                    score=lead.score,
                    verdict=lead.verdict,
                    category=lead.category,
                    entry_angle=lead.entry_angle,
                    status=lead.status,
                    contacted_at=lead.contacted_at,
                    dnc_at=lead.dnc_at,
                    dnc_note=DNC_NOTE if lead.status == "dnc" else None,
                )
                session.add(candidate)
                index.add(candidate)
                report.inserted += 1
                report.inserted_by_status[lead.status] += 1
                report.inserted_by_verdict[lead.verdict or "none"] += 1

            if lead.status == "dnc" and not await is_blocked(session, user_id, lead.name):
                session.add(
                    LeadBlock(
                        user_id=user_id,
                        name_key=company_key(lead.name),
                        company_name=lead.name,
                        reason="other",
                        blocked_at=lead.dnc_at or datetime.now(UTC),
                        note=BLOCK_NOTE,
                    )
                )
                report.blocks_added += 1

        await session.flush()
    except BaseException:
        await session.rollback()
        raise
    if apply:
        await session.commit()
    else:
        await session.rollback()
    return report
