"""Importer for lead_generation tool output CSVs (e.g. hot_leads.csv).

Ingests scored company leads into Organization and Deal records with stage='lead',
preserving all research insights, entry angles, and Firmenbuch data.
"""

from __future__ import annotations

import csv
import io
import sys
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record_update, snapshot
from app.db import one_at_a_time
from app.models.deal import Deal
from app.models.organization import Organization
from app.schemas.import_export import DealImportSummary

if TYPE_CHECKING:
    from app.auth.users import User

# Accommodate large CSV cells up to 10 MB without crashing
csv.field_size_limit(min(sys.maxsize, 10 * 1024 * 1024))


def _clean(val: Any) -> str:
    if val is None:
        return ""
    return str(val).strip()


def _format_deal_notes(row: dict[str, str]) -> str:
    lines: list[str] = ["### Lead Generation"]

    score = _clean(row.get("score"))
    verdict = _clean(row.get("verdict"))
    if score or verdict:
        score_desc = (
            f"- **Score**: {score}/10 ({verdict})" if verdict else f"- **Score**: {score}/10"
        )
        lines.append(score_desc)

    category = _clean(row.get("category"))
    if category:
        lines.append(f"- **Category**: {category}")

    entry_angle = _clean(row.get("entry_angle"))
    if entry_angle:
        lines.append(f"- **Entry Angle**: {entry_angle}")

    reason = _clean(row.get("reason"))
    if reason:
        lines.append(f"- **Reason**: {reason}")

    fn = _clean(row.get("fn"))
    if fn:
        lines.append(f"- **Firmenbuch**: {fn}")

    legal_form = _clean(row.get("legal_form"))
    if legal_form:
        lines.append(f"- **Legal Form**: {legal_form}")

    plz = _clean(row.get("plz"))
    if plz:
        lines.append(f"- **PLZ**: {plz}")

    checked_at = _clean(row.get("checked_at"))
    if checked_at:
        lines.append(f"- **Checked At**: {checked_at}")

    contacted_at = _clean(row.get("contacted_at"))
    if contacted_at:
        lines.append(f"- **Contacted At**: {contacted_at}")

    return "\n".join(lines)


def _nothing_imported(errors: list[str], total_rows: int = 0) -> DealImportSummary:
    return DealImportSummary(
        format="lead_generation",
        total_rows=total_rows,
        imported_deals=0,
        created_organizations=0,
        skipped_duplicates=0,
        errors=errors,
    )


class _Companies:
    """The user's organizations by name and by domain, and which already have a deal."""

    def __init__(self, organizations: Iterable[Organization], with_deal: set[UUID]) -> None:
        # Archived first: where two share a name, the live one wins the key.
        ordered = sorted(organizations, key=lambda o: o.archived_at is None)
        self.by_name = {o.name.lower(): o for o in ordered}
        self.by_domain = {o.domain.lower(): o for o in ordered if o.domain}
        self.with_deal = with_deal
        self.created = 0

    def find(self, company: str, domain: str) -> Organization | None:
        org = self.by_name.get(company.lower())
        if org is None and domain:
            org = self.by_domain.get(domain.lower())
        return org

    def remember(self, company: str, org: Organization) -> None:
        """Both keys, every time: a later row may name this company by the
        spelling or the domain that only this row brought along."""
        self.by_name.setdefault(company.lower(), org)
        if org.domain:
            self.by_domain.setdefault(org.domain.lower(), org)


async def _load_companies(session: AsyncSession, user: User) -> _Companies:
    # Archived ones included, so a company that was put away is recognised
    # rather than created again.
    orgs = await session.execute(select(Organization).where(Organization.user_id == user.id))
    # Archived deals count too: archiving a lead is a decision about it, and a
    # re-import must not undo that by creating it afresh.
    with_deal = await session.execute(
        select(Deal.organization_id)
        .where(Deal.user_id == user.id, Deal.organization_id.is_not(None))
        .distinct()
    )
    return _Companies(
        orgs.scalars().all(), {org_id for org_id in with_deal.scalars() if org_id is not None}
    )


def _header_error(reader: csv.DictReader[str]) -> str | None:
    """Why the file cannot be imported at all, or None."""
    try:
        fieldnames = reader.fieldnames
    except csv.Error as exc:
        return f"CSV format error: {exc}"
    if not fieldnames:
        return "Empty or invalid CSV file."
    headers = {h.strip().lower() for h in fieldnames if h}
    if headers.isdisjoint(("company", "company_name")):
        return "Missing required 'company' column in CSV."
    return None


def _company_name(row: dict[str, str]) -> str:
    return row.get("company") or row.get("company_name", "")


def _new_organization(row: dict[str, str], domain: str, user: User) -> Organization:
    labels = (("Firmenbuch", "fn"), ("Rechtsform", "legal_form"), ("PLZ", "plz"))
    notes = " | ".join(f"{label}: {row[key]}" for label, key in labels if row.get(key))
    return Organization(
        name=_company_name(row), domain=domain or None, notes=notes or None, user_id=user.id
    )


async def _resolve_organization(
    session: AsyncSession, user: User, row: dict[str, str], companies: _Companies
) -> Organization | None:
    """The organization a row is about, created if new. None if it was archived."""
    company = _company_name(row)
    domain = row.get("domain") or row.get("website", "")
    org = companies.find(company, domain)

    if org is None:
        org = _new_organization(row, domain, user)
        session.add(org)
        await session.flush()
        companies.created += 1
    elif org.archived_at is not None:
        return None
    elif domain and not org.domain:
        # An edit like any other, so it gets its history entry: a form
        # opened before the import is refused as stale, and the history
        # has to be able to say why.
        before = snapshot(org)
        org.domain = domain
        record_update(session, user, org, before)

    companies.remember(company, org)
    return org


def _new_deal(row: dict[str, str], org: Organization, user: User) -> Deal:
    from app.routers.deals import apply_stage

    title = row.get("entry_angle") or f"{_company_name(row)} Consulting"
    if row.get("entry_angle") and len(title) > 160:
        title = title[:157] + "..."
    deal = Deal(
        title=title,
        organization_id=org.id,
        notes=_format_deal_notes(row),
        user_id=user.id,
        value_type="fixed",
    )
    apply_stage(deal, "lead", None)
    return deal


async def import_lead_generation_deals(
    session: AsyncSession,
    user: User,
    csv_text: str,
) -> DealImportSummary:
    """Ingest CSV formatted by the cc lead_generation tool into Organizations and Deals.

    One deal per company, and only once: a row whose organization already has a
    deal — in any stage, renamed or archived since — is skipped, and so is a row
    for an organization that was archived. The tool rewords its entry angles
    between runs, so the deal title cannot say whether a lead was imported
    before; the company can.
    """
    # newline="" leaves line endings to the csv module, as its documentation
    # asks: a file with bare CRs (old Mac, some Excel exports) is then rows, not
    # one line with "new-line character seen in unquoted field".
    reader = csv.DictReader(io.StringIO(csv_text, newline=""))
    if error := _header_error(reader):
        return _nothing_imported([error])

    # The same file sent from two tabs would otherwise pass each other's
    # duplicate check: both read "not there yet" before either commits.
    await one_at_a_time(session, f"import:{user.id}")

    companies = await _load_companies(session, user)
    total_rows = 0
    imported_deals = 0
    skipped_duplicates = 0
    errors: list[str] = []

    try:
        for row_idx, raw_row in enumerate(reader, start=2):
            if not any(raw_row.values()):
                continue

            row = {k.strip().lower(): _clean(v) for k, v in raw_row.items() if k}
            if not _company_name(row):
                errors.append(f"Row {row_idx}: Missing required company name.")
                continue

            total_rows += 1
            org = await _resolve_organization(session, user, row, companies)
            # One deal per company, and none for one that was put away.
            if org is None or org.id in companies.with_deal:
                skipped_duplicates += 1
                continue

            session.add(_new_deal(row, org, user))
            companies.with_deal.add(org.id)
            imported_deals += 1

        await session.commit()
    except csv.Error as exc:
        # All or nothing. The rows before the broken one were only pending, and
        # reporting them as imported would send the operator looking for deals
        # that do not exist.
        await session.rollback()
        errors.append(f"CSV format error near line {reader.line_num}: {exc}. Nothing was imported.")
        return _nothing_imported(errors, total_rows)

    return DealImportSummary(
        format="lead_generation",
        total_rows=total_rows,
        imported_deals=imported_deals,
        created_organizations=companies.created,
        skipped_duplicates=skipped_duplicates,
        errors=errors,
    )
