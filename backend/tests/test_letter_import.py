"""The import of already sent letters (#535). Invented companies and people only."""

import io
import tarfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.importers.letters import (
    LetterImportError,
    LetterImportReport,
    LetterSource,
    import_letters,
    read_files,
    read_tar,
)
from app.models import Deal, Interaction, Organization
from app.models.contact import Contact
from app.models.letter import Letter
from tests.conftest import Account

TEMPLATE = """---
empfaenger_firma: "{company}"
empfaenger_ansprechpartner: "z. H. Frau Erika Muster"
empfaenger_adresse: "Musterstraße 12"
empfaenger_plz_ort: "1010 Wien"
betreff: "Zweiter Blick"
datum: "{day}"
qr_code: true
qr_url: "https://example.com/call"
---

Sehr geehrte Frau Muster,

Text.

Mit besten Grüßen aus Wien,
"""


def letter_text(company: str = "Foo GmbH", day: str = "2026-10-11") -> str:
    return TEMPLATE.format(company=company, day=day)


def source(**files: str) -> LetterSource:
    result = LetterSource()
    for name, text in files.items():
        result.add(name.replace("__", ".").replace("_md", ".md"), text.encode())
    return result


async def seed_deal(
    session_factory: async_sessionmaker[AsyncSession],
    account: Account,
    company: str = "Foo GmbH",
    *,
    title: str = "Foo outreach",
    stage: str = "lead",
    deal_source: str | None = "outbound",
    created_at: datetime | None = None,
    archived: bool = False,
) -> UUID:
    async with session_factory() as session:
        organization = (
            await session.scalars(
                select(Organization).where(
                    Organization.user_id == account.id, Organization.name == company
                )
            )
        ).first()
        if organization is None:
            organization = Organization(user_id=account.id, name=company)
            session.add(organization)
            await session.flush()
        deal = Deal(
            user_id=account.id,
            title=title,
            stage=stage,
            source=deal_source,
            organization_id=organization.id,
            stage_changed_at=datetime.now(UTC),
            archived_at=datetime.now(UTC) if archived else None,
        )
        if created_at is not None:
            deal.created_at = created_at
        session.add(deal)
        await session.commit()
        return deal.id


async def run(
    session_factory: async_sessionmaker[AsyncSession],
    account: Account,
    src: LetterSource,
    *,
    apply: bool = True,
) -> LetterImportReport:
    async with session_factory() as session:
        return await import_letters(session, account.id, src, apply=apply)


async def letters(session_factory: async_sessionmaker[AsyncSession]) -> list[Letter]:
    async with session_factory() as session:
        return list((await session.scalars(select(Letter))).all())


async def test_a_letter_is_imported_as_sent_on_the_deal_of_its_company(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    deal_id = await seed_deal(session_factory, alice)
    report = await run(session_factory, alice, source(a_md=letter_text()))
    assert report.inserted == [("a.md", "Foo outreach")]
    (stored,) = await letters(session_factory)
    assert stored.deal_id == deal_id
    assert stored.sent_on == date(2026, 10, 11)
    assert stored.letter_date == date(2026, 10, 11)
    assert stored.source_file == "a.md"
    assert stored.recipient_company == "Foo GmbH"
    assert stored.body.endswith("Mit besten Grüßen aus Wien,")
    assert stored.version == 1


async def test_a_deal_with_only_a_contact_counts_for_the_contacts_organization(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        organization = Organization(user_id=alice.id, name="Foo GmbH")
        session.add(organization)
        await session.flush()
        contact = Contact(user_id=alice.id, name="Maria Muster", organization_id=organization.id)
        session.add(contact)
        await session.flush()
        deal = Deal(
            user_id=alice.id,
            title="Contact only",
            stage="lead",
            source="outbound",
            contact_id=contact.id,
            stage_changed_at=datetime.now(UTC),
        )
        session.add(deal)
        await session.commit()
        deal_id = deal.id
    report = await run(session_factory, alice, source(a_md=letter_text()))
    assert report.inserted == [("a.md", "Contact only")]
    (stored,) = await letters(session_factory)
    assert stored.deal_id == deal_id


async def test_the_dry_run_writes_nothing_and_reports_what_apply_reports(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await seed_deal(session_factory, alice)
    src = source(a_md=letter_text(), b_md=letter_text("Nobody AG"))
    dry = await run(session_factory, alice, src, apply=False)
    assert await letters(session_factory) == []
    real = await run(session_factory, alice, src, apply=True)
    assert dry.inserted == real.inserted
    assert dry.unmatched == real.unmatched
    assert dry.lines(apply=False)[1] == "To insert: 1"
    assert real.lines(apply=True)[1] == "Inserted: 1"


async def test_a_second_run_inserts_nothing(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await seed_deal(session_factory, alice)
    src = source(a_md=letter_text())
    await run(session_factory, alice, src)
    second = await run(session_factory, alice, src)
    assert second.inserted == []
    assert second.already_present == 1
    assert len(await letters(session_factory)) == 1


async def test_an_edited_letter_is_never_overwritten(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await seed_deal(session_factory, alice)
    await run(session_factory, alice, source(a_md=letter_text()))
    async with session_factory() as session:
        stored = (await session.scalars(select(Letter))).one()
        stored.subject = "Corrected here"
        await session.commit()
    await run(session_factory, alice, source(a_md=letter_text()))
    assert (await letters(session_factory))[0].subject == "Corrected here"


async def test_the_legal_form_and_spelling_of_the_company_do_not_matter(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await seed_deal(session_factory, alice, "Foo GmbH")
    report = await run(session_factory, alice, source(a_md=letter_text("FOO  gmbh")))
    assert len(report.inserted) == 1


async def test_an_unknown_company_is_listed_and_no_organization_is_created(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    report = await run(session_factory, alice, source(a_md=letter_text("Nobody AG")))
    assert report.inserted == []
    assert report.unmatched == [("a.md", "no organization named Nobody AG")]
    async with session_factory() as session:
        assert (await session.scalars(select(Organization))).all() == []
    assert any("a.md: no organization" in line for line in report.lines(apply=True))


async def test_a_letter_dated_in_the_future_is_listed_not_imported(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await seed_deal(session_factory, alice)
    report = await run(session_factory, alice, source(a_md=letter_text(day="2999-01-01")))
    assert report.inserted == []
    assert report.unmatched == [("a.md", "date in the future")]


async def test_two_organizations_of_one_name_are_ambiguous(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await seed_deal(session_factory, alice, "Foo GmbH")
    async with session_factory() as session:
        session.add(Organization(user_id=alice.id, name="Foo AG"))
        await session.commit()
    await seed_deal(session_factory, alice, "Foo AG")
    report = await run(session_factory, alice, source(a_md=letter_text("Foo")))
    assert report.unmatched == [("a.md", "2 organizations match Foo")]


async def test_an_archived_organization_is_not_a_match(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await seed_deal(session_factory, alice)
    async with session_factory() as session:
        (org,) = (await session.scalars(select(Organization))).all()
        org.archived_at = datetime.now(UTC)
        await session.commit()
    report = await run(session_factory, alice, source(a_md=letter_text()))
    assert len(report.unmatched) == 1


async def test_an_organization_without_a_deal_is_listed(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        session.add(Organization(user_id=alice.id, name="Foo GmbH"))
        await session.commit()
    report = await run(session_factory, alice, source(a_md=letter_text()))
    assert report.unmatched == [("a.md", "Foo GmbH has no deal")]


async def test_the_newest_open_outbound_deal_is_preferred(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    older = datetime(2026, 9, 1, tzinfo=UTC)
    newer = datetime(2026, 10, 1, tzinfo=UTC)
    await seed_deal(session_factory, alice, title="Newest but inbound", deal_source="referral")
    await seed_deal(session_factory, alice, title="Old outbound", created_at=older)
    wanted = await seed_deal(session_factory, alice, title="New outbound", created_at=newer)
    await seed_deal(session_factory, alice, title="Won outbound", stage="won", created_at=newer)
    await seed_deal(session_factory, alice, title="Archived", archived=True, created_at=newer)
    await run(session_factory, alice, source(a_md=letter_text()))
    assert (await letters(session_factory))[0].deal_id == wanted


async def test_without_an_open_outbound_deal_the_newest_deal_gets_it(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await seed_deal(session_factory, alice, title="Older", stage="won")
    newest = await seed_deal(session_factory, alice, title="Newest", stage="lost")
    await run(session_factory, alice, source(a_md=letter_text()))
    assert (await letters(session_factory))[0].deal_id == newest


async def _interaction(
    session_factory: async_sessionmaker[AsyncSession],
    account: Account,
    deal_id: UUID,
    when: datetime,
    **fields: Any,
) -> UUID:
    values: dict[str, Any] = {"kind": "letter", "direction": "outbound", "done": True}
    values.update(fields)
    async with session_factory() as session:
        interaction = Interaction(user_id=account.id, subject="Brief", occurred_at=when, **values)
        interaction.deals = [await session.get(Deal, deal_id)]  # type: ignore[list-item]
        session.add(interaction)
        await session.commit()
        return interaction.id


async def test_the_interaction_of_that_day_is_linked(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    deal_id = await seed_deal(session_factory, alice)
    interaction_id = await _interaction(
        session_factory, alice, deal_id, datetime(2026, 10, 11, 8, 0, tzinfo=UTC)
    )
    report = await run(session_factory, alice, source(a_md=letter_text()))
    assert report.without_interaction == []
    assert (await letters(session_factory))[0].interaction_id == interaction_id


async def test_a_letter_without_an_interaction_is_imported_and_listed(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    deal_id = await seed_deal(session_factory, alice)
    await _interaction(  # the wrong day, and a note, and not done: none of them counts
        session_factory, alice, deal_id, datetime(2026, 10, 12, 8, 0, tzinfo=UTC)
    )
    await _interaction(
        session_factory, alice, deal_id, datetime(2026, 10, 11, 8, 0, tzinfo=UTC), kind="note"
    )
    await _interaction(
        session_factory, alice, deal_id, datetime(2026, 10, 11, 8, 0, tzinfo=UTC), done=False
    )
    report = await run(session_factory, alice, source(a_md=letter_text()))
    assert report.without_interaction == ["a.md"]
    assert (await letters(session_factory))[0].interaction_id is None
    assert "No letter interaction that day (imported anyway):" in report.lines(apply=True)
    async with session_factory() as session:
        assert len((await session.scalars(select(Interaction))).all()) == 3
        assert (await session.get(Deal, deal_id)).stage == "lead"  # type: ignore[union-attr]


async def test_one_interaction_is_linked_to_one_letter_only(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    deal_id = await seed_deal(session_factory, alice)
    await _interaction(session_factory, alice, deal_id, datetime(2026, 10, 11, 8, 0, tzinfo=UTC))
    report = await run(session_factory, alice, source(a_md=letter_text(), b_md=letter_text()))
    assert len(report.inserted) == 2
    assert len(report.without_interaction) == 1


async def test_an_interaction_on_the_organization_or_contact_counts(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    deal_id = await seed_deal(session_factory, alice)
    async with session_factory() as session:
        deal = await session.get(Deal, deal_id)
        assert deal is not None and deal.organization is not None
        contact = Contact(user_id=alice.id, name="Erika Muster")
        session.add(contact)
        await session.flush()
        deal.contact_id = contact.id
        interaction = Interaction(
            user_id=alice.id,
            kind="letter",
            direction="outbound",
            done=True,
            subject="Brief",
            occurred_at=datetime(2026, 10, 11, 8, 0, tzinfo=UTC),
        )
        interaction.contacts = [contact]
        session.add(interaction)
        await session.commit()
        interaction_id = interaction.id
    await run(session_factory, alice, source(a_md=letter_text()))
    assert (await letters(session_factory))[0].interaction_id == interaction_id


async def test_another_users_data_is_ignored(
    session_factory: async_sessionmaker[AsyncSession], alice: Account, bob: Account
) -> None:
    await seed_deal(session_factory, bob)
    report = await run(session_factory, alice, source(a_md=letter_text()))
    assert len(report.unmatched) == 1
    assert await letters(session_factory) == []
    # And their letters do not make mine "already present".
    await seed_deal(session_factory, alice)
    await run(session_factory, bob, source(a_md=letter_text()))
    again = await run(session_factory, alice, source(a_md=letter_text()))
    assert len(again.inserted) == 1


async def test_a_file_that_is_not_a_letter_is_reported_and_the_rest_is_imported(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    await seed_deal(session_factory, alice)
    report = await run(
        session_factory,
        alice,
        source(
            a_md=letter_text(), b_md="no frontmatter", c_md=letter_text().replace("betreff", "x")
        ),
    )
    assert len(report.inserted) == 1
    assert [name for name, _ in report.unreadable] == ["b.md", "c.md"]
    assert "unknown key" in report.unreadable[1][1]


async def test_a_failed_import_writes_nothing(
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_deal(session_factory, alice)
    calls = 0

    async def failing(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("boom")
        return None

    monkeypatch.setattr("app.importers.letters.find_letter_interaction", failing)
    with pytest.raises(RuntimeError):
        await run(
            session_factory,
            alice,
            source(a_md=letter_text(), b_md=letter_text(day="2026-10-12")),
        )
    assert await letters(session_factory) == []


async def test_a_file_name_that_appears_twice_is_an_error() -> None:
    src = LetterSource()
    src.add("a.md", letter_text().encode())
    with pytest.raises(LetterImportError, match="two files are called a.md"):
        src.add("a.md", letter_text().encode())


def test_read_files_reads_what_it_is_given(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text(letter_text(), encoding="utf-8")
    src = read_files([tmp_path / "a.md"])
    assert [s.name for s in src.letters] == ["a.md"]
    with pytest.raises(LetterImportError, match="is not a file"):
        read_files([tmp_path / "missing.md"])


def _tar(members: dict[str, bytes], *, extra: list[tarfile.TarInfo] | None = None) -> io.BytesIO:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for info in extra or []:
            archive.addfile(info)
    buffer.seek(0)
    return buffer


def test_a_tar_stream_gives_its_markdown_files_only() -> None:
    link = tarfile.TarInfo("briefe/link.md")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    src = read_tar(
        _tar(
            {
                "briefe/a.md": letter_text().encode(),
                "briefe/notes.txt": b"x",
                "b.md": letter_text("Bar GmbH").encode(),
            },
            extra=[link],
        )
    )
    assert sorted(s.name for s in src.letters) == ["a.md", "b.md"]
    assert src.unreadable == []


def test_a_tar_with_two_files_of_one_name_is_an_error() -> None:
    two = io.BytesIO()
    with tarfile.open(fileobj=two, mode="w") as archive:
        for path in ("x/a.md", "y/a.md"):
            info = tarfile.TarInfo(path)
            info.size = 1
            archive.addfile(info, io.BytesIO(b"1"))
    two.seek(0)
    with pytest.raises(LetterImportError, match="two files"):
        read_tar(two)


def test_input_that_is_not_a_tar_is_an_error() -> None:
    with pytest.raises(LetterImportError, match="tar"):
        read_tar(io.BytesIO(b"this is not an archive" * 100))
