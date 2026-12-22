"""Link the lead candidates that are already organizations (`link-leads`).

Leads that were written to before promote existed have an organization and a
deal, but no link. `link_existing` finds, for each unlinked candidate, the
organization it is, by the same three reasons as the lead page (Firmenbuch
number, name key, domain), and links only when that is certain: exactly one live
organization matches and nothing speaks against it. Everything else is listed
with its reason, never guessed at.

The dry run is the same code as the real run, rolled back, so its report is the
real one. Idempotent: a linked lead is no longer unlinked, so a second run links
nothing.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import live
from app.db import one_at_a_time
from app.leads import (
    company_key,
    domain_key,
    lead_lock_key,
    link_lead,
    normalize_fn,
    organization_fn,
)
from app.models.lead import LeadBlock, LeadCandidate
from app.models.organization import Organization

_REASONS = ("firmenbuch", "name", "domain")


@dataclass
class LinkReport:
    read: int = 0
    # (lead, organization, reasons)
    linked: list[tuple[str, str, list[str]]] = field(default_factory=list)
    set_contacted: int = 0
    ambiguous: list[tuple[str, str]] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)
    without_match: int = 0
    # Only the contacted ones are named: most leads have no organization.
    contacted_without_match: list[str] = field(default_factory=list)

    def lines(self, *, apply: bool) -> list[str]:
        out = [
            f"Unlinked leads read: {self.read}",
            f"Linked: {len(self.linked)}",
            f"Set to contacted by their letters or mails: {self.set_contacted}",
            f"Ambiguous: {len(self.ambiguous)}",
            f"Refused: {len(self.refused)}",
            f"Without a matching organization: {self.without_match}",
        ]
        if self.linked:
            out.append("Linked:")
            out.extend(
                f"  {lead} -> {org}, by {'/'.join(reasons)}" for lead, org, reasons in self.linked
            )
        if self.ambiguous:
            out.append("Ambiguous, not linked:")
            out.extend(f"  {lead}: {reason}" for lead, reason in self.ambiguous)
        if self.refused:
            out.append("Refused, not linked:")
            out.extend(f"  {lead}: {reason}" for lead, reason in self.refused)
        if self.contacted_without_match:
            out.append("Contacted, but no organization matches:")
            out.extend(f"  {lead}" for lead in self.contacted_without_match)
        out.append("Applied." if apply else "Dry run: nothing written. Repeat with --apply.")
        return out


class _Index:
    """The user's live organizations by their three keys, each computed once."""

    def __init__(self, organizations: list[Organization]) -> None:
        self.by_name: dict[str, list[Organization]] = defaultdict(list)
        self.by_domain: dict[str, list[Organization]] = defaultdict(list)
        self.by_fn: dict[str, list[Organization]] = defaultdict(list)
        self.fn: dict[UUID, str | None] = {}
        for org in organizations:
            self.by_name[company_key(org.name)].append(org)
            domain = domain_key(org.domain)
            if domain is not None:
                self.by_domain[domain].append(org)
            number = organization_fn(org)
            self.fn[org.id] = number
            if number is not None:
                self.by_fn[number].append(org)

    def matches(self, lead: LeadCandidate) -> dict[UUID, tuple[Organization, list[str]]]:
        """The organizations that look like `lead`, each with its reasons."""
        found: dict[UUID, tuple[Organization, list[str]]] = {}
        number = normalize_fn(lead.firmenbuch_number)
        domain = domain_key(lead.domain)
        for reason, orgs in (
            ("firmenbuch", self.by_fn.get(number, []) if number else []),
            ("name", self.by_name.get(company_key(lead.company_name), [])),
            ("domain", self.by_domain.get(domain, []) if domain else []),
        ):
            for org in orgs:
                found.setdefault(org.id, (org, []))[1].append(reason)
        return found


async def link_existing(session: AsyncSession, user_id: UUID, *, apply: bool) -> LinkReport:
    """Link `user_id`'s unlinked candidates to their organizations; commit if
    `apply`, else roll everything back."""
    report = LinkReport()
    try:
        await one_at_a_time(session, lead_lock_key(user_id))
        leads = list(
            await session.scalars(
                select(LeadCandidate)
                .where(
                    LeadCandidate.user_id == user_id,
                    LeadCandidate.promoted_organization_id.is_(None),
                )
                .order_by(LeadCandidate.company_name, LeadCandidate.id)
                .with_for_update()
            )
        )
        report.read = len(leads)
        index = _Index(
            list(
                await session.scalars(
                    select(Organization).where(Organization.user_id == user_id, live(Organization))
                )
            )
        )
        taken = set(
            await session.scalars(
                select(LeadCandidate.promoted_organization_id).where(
                    LeadCandidate.user_id == user_id,
                    LeadCandidate.promoted_organization_id.is_not(None),
                )
            )
        )
        blocked = set(
            await session.scalars(select(LeadBlock.name_key).where(LeadBlock.user_id == user_id))
        )

        # First pass: what each lead is, on its own.
        single: dict[UUID, tuple[LeadCandidate, Organization, list[str]]] = {}
        for lead in leads:
            found = index.matches(lead)
            if not found:
                report.without_match += 1
                if lead.status == "contacted":
                    report.contacted_without_match.append(lead.company_name)
                continue
            if lead.status == "dnc" or company_key(lead.company_name) in blocked:
                report.refused.append((lead.company_name, "marked do not contact or blocked"))
                continue
            if len(found) > 1:
                names = ", ".join(sorted(org.name for org, _ in found.values()))
                report.ambiguous.append(
                    (lead.company_name, f"several organizations match: {names}")
                )
                continue
            ((org, reasons),) = found.values()
            if org.do_not_contact:
                report.refused.append((lead.company_name, f"{org.name} is marked do not contact"))
                continue
            lead_fn = normalize_fn(lead.firmenbuch_number)
            org_fn = index.fn[org.id]
            if lead_fn and org_fn and lead_fn != org_fn:
                report.ambiguous.append(
                    (lead.company_name, f"{org.name} has another Firmenbuch number")
                )
                continue
            single[lead.id] = (lead, org, reasons)

        # Second pass: an organization is linked from one lead only.
        wanted: dict[UUID, list[LeadCandidate]] = defaultdict(list)
        for lead, org, _ in single.values():
            wanted[org.id].append(lead)
        for lead in leads:
            if lead.id not in single:
                continue
            _, org, reasons = single[lead.id]
            if org.id in taken:
                report.ambiguous.append(
                    (lead.company_name, f"another lead is already linked to {org.name}")
                )
            elif len(wanted[org.id]) > 1:
                others = ", ".join(sorted(x.company_name for x in wanted[org.id] if x is not lead))
                report.ambiguous.append(
                    (lead.company_name, f"{org.name} also matches the leads {others}")
                )
            else:
                before = lead.status
                await link_lead(session, lead, org)
                report.linked.append(
                    (lead.company_name, org.name, [r for r in _REASONS if r in reasons])
                )
                if lead.status != before:
                    report.set_contacted += 1
        await session.flush()
    except BaseException:
        await session.rollback()
        raise
    if apply:
        await session.commit()
    else:
        await session.rollback()
    return report
