"""Import of letters already sent from niecke-it-consulting's `briefe/` (#535).

Every file given is a letter that went out: it becomes a sent, read-only letter
on the deal of its recipient company, so the letters written before the editor
existed are readable on their deals. Nothing else is touched: no organization
and no deal is created or changed, and no interaction is created. A letter whose
company or deal cannot be told is listed, not guessed at.

`read_files` / `read_tar` read everything before Postgres is touched. The dry run
is the same code as the real run, rolled back, so its report is the real one.

Idempotent: a letter is found again by its file name and letter date, and then
skipped, never overwritten.
"""

from __future__ import annotations

import tarfile
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import IO
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import one_at_a_time
from app.leads import company_key
from app.letters import LetterFormatError, ParsedLetter, find_letter_interaction, parse_letter
from app.models.contact import Contact
from app.models.deal import OPEN_STAGES, Deal
from app.models.letter import Letter
from app.models.organization import Organization

# A letter is a few kilobytes; a file far beyond that is not one.
MAX_FILE_BYTES = 1_000_000


class LetterImportError(Exception):
    """The input as a whole cannot be used; nothing is written."""


@dataclass
class SourceLetter:
    name: str
    letter: ParsedLetter


@dataclass
class LetterSource:
    """What was read: the letters, and the files that are not letters."""

    letters: list[SourceLetter] = field(default_factory=list)
    unreadable: list[tuple[str, str]] = field(default_factory=list)

    def add(self, name: str, data: bytes) -> None:
        if any(name == s.name for s in self.letters) or any(name == n for n, _ in self.unreadable):
            raise LetterImportError(f"two files are called {name}; the file name is the key")
        try:
            self.letters.append(SourceLetter(name, parse_letter(data.decode("utf-8"))))
        except UnicodeDecodeError:
            self.unreadable.append((name, "not UTF-8 text"))
        except LetterFormatError as exc:
            self.unreadable.append((name, str(exc)))


def read_files(paths: list[Path]) -> LetterSource:
    source = LetterSource()
    for path in paths:
        if not path.is_file():
            raise LetterImportError(f"{path} is not a file")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise LetterImportError(f"{path} is too large for a letter")
        source.add(path.name, path.read_bytes())
    return source


def read_tar(stream: IO[bytes]) -> LetterSource:
    """The `*.md` files of a tar archive, read as a stream in memory. Only
    regular files count, and nothing is ever extracted to disk."""
    source = LetterSource()
    try:
        with tarfile.open(fileobj=stream, mode="r|*") as archive:
            for member in archive:
                name = PurePosixPath(member.name).name
                if not member.isreg() or not name.endswith(".md"):
                    continue
                if member.size > MAX_FILE_BYTES:
                    raise LetterImportError(f"{member.name} is too large for a letter")
                handle = archive.extractfile(member)
                if handle is not None:
                    source.add(name, handle.read())
    except tarfile.TarError as exc:
        raise LetterImportError(f"not a readable tar archive: {exc}") from None
    return source


@dataclass
class LetterImportReport:
    read: int = 0
    inserted: list[tuple[str, str]] = field(default_factory=list)  # file, deal title
    already_present: int = 0
    unmatched: list[tuple[str, str]] = field(default_factory=list)  # file, reason
    unreadable: list[tuple[str, str]] = field(default_factory=list)
    without_interaction: list[str] = field(default_factory=list)

    def lines(self, *, apply: bool) -> list[str]:
        out = [
            f"Files read: {self.read}",
            f"{'Inserted' if apply else 'To insert'}: {len(self.inserted)}",
            f"Already present: {self.already_present}",
            f"Unmatched: {len(self.unmatched)}",
            f"Unreadable: {len(self.unreadable)}",
        ]
        out.extend(f"  {name} -> {title}" for name, title in self.inserted)
        if self.without_interaction:
            out.append("No letter interaction that day (imported anyway):")
            out.extend(f"  {name}" for name in self.without_interaction)
        if self.unmatched:
            out.append("Unmatched, not imported:")
            out.extend(f"  {name}: {reason}" for name, reason in self.unmatched)
        if self.unreadable:
            out.append("Unreadable, not imported:")
            out.extend(f"  {name}: {reason}" for name, reason in self.unreadable)
        out.append("Applied." if apply else "Dry run: nothing written. Repeat with --apply.")
        return out


def _pick_deal(deals: list[Deal]) -> Deal | None:
    """The newest outbound deal still being worked on, else the newest deal."""
    if not deals:
        return None
    newest_first = sorted(deals, key=lambda d: (d.created_at, d.id), reverse=True)
    for deal in newest_first:
        if deal.stage in OPEN_STAGES and deal.source == "outbound":
            return deal
    return newest_first[0]


async def import_letters(
    session: AsyncSession, user_id: UUID, source: LetterSource, *, apply: bool
) -> LetterImportReport:
    """Import `source` for `user_id`; commit if `apply`, else roll everything back."""
    report = LetterImportReport(read=len(source.letters), unreadable=list(source.unreadable))
    try:
        await one_at_a_time(session, f"import-letters:{user_id}")
        present = {
            (name, day)
            for name, day in await session.execute(
                select(Letter.source_file, Letter.letter_date).where(
                    Letter.user_id == user_id, Letter.source_file.is_not(None)
                )
            )
        }
        by_key: dict[str, list[Organization]] = {}
        for organization in await session.scalars(
            select(Organization).where(
                Organization.user_id == user_id, Organization.archived_at.is_(None)
            )
        ):
            by_key.setdefault(company_key(organization.name), []).append(organization)

        today = datetime.now(ZoneInfo(settings.briefing_timezone)).date()
        for item in source.letters:
            parsed = item.letter
            if (item.name, parsed.letter_date) in present:
                report.already_present += 1
                continue
            if parsed.letter_date > today:
                # The send API refuses a future sent date; so does the import.
                report.unmatched.append((item.name, "date in the future"))
                continue
            matches = by_key.get(company_key(parsed.recipient_company), [])
            if len(matches) != 1:
                reason = (
                    f"no organization named {parsed.recipient_company}"
                    if not matches
                    else f"{len(matches)} organizations match {parsed.recipient_company}"
                )
                report.unmatched.append((item.name, reason))
                continue
            organization = matches[0]
            deal = _pick_deal(
                list(
                    await session.scalars(
                        select(Deal)
                        .outerjoin(Contact, Deal.contact_id == Contact.id)
                        .where(
                            Deal.user_id == user_id,
                            # A deal without an organization of its own belongs to
                            # its contact's, as in the prefill.
                            or_(
                                Deal.organization_id == organization.id,
                                and_(
                                    Deal.organization_id.is_(None),
                                    Contact.organization_id == organization.id,
                                ),
                            ),
                            Deal.archived_at.is_(None),
                        )
                    )
                )
            )
            if deal is None:
                report.unmatched.append((item.name, f"{organization.name} has no deal"))
                continue

            day: date = parsed.letter_date
            interaction = await find_letter_interaction(
                session,
                user_id,
                day,
                deal_ids=[deal.id],
                organization_ids=[organization.id],
                contact_ids=[deal.contact_id] if deal.contact_id else [],
            )
            if interaction is None:
                report.without_interaction.append(item.name)
            session.add(
                Letter(
                    user_id=user_id,
                    deal_id=deal.id,
                    **asdict(parsed),
                    sent_on=day,
                    interaction_id=interaction.id if interaction is not None else None,
                    source_file=item.name,
                )
            )
            present.add((item.name, day))
            report.inserted.append((item.name, deal.title))
            await session.flush()
    except BaseException:
        await session.rollback()
        raise
    if apply:
        await session.commit()
    else:
        await session.rollback()
    return report
