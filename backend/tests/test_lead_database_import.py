"""The import of the lead-gen SQLite database into lead candidates (#532)."""

import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.importers.lead_database import (
    LeadDatabaseError,
    LeadImportReport,
    SourceLead,
    import_leads,
    read_leads,
)
from app.leads import company_key
from app.models.lead import LeadBlock, LeadCandidate
from tests.conftest import Account

SCHEMA = """
CREATE TABLE companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, fn TEXT UNIQUE, domain TEXT,
    plz TEXT, legal_form TEXT, status TEXT NOT NULL DEFAULT 'new', next_check_after TIMESTAMP,
    do_not_contact INTEGER DEFAULT 0, contacted_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL, stage TEXT NOT NULL,
    category TEXT, score INTEGER, verdict TEXT, entry_angle TEXT, reason TEXT, report_md TEXT,
    sources_json TEXT
);
"""


class Source:
    """A small lead-gen database with invented companies."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)

    def company(self, name: str, **fields: Any) -> int:
        fields.setdefault("created_at", "2026-11-02 08:00:00")
        fields.setdefault("updated_at", "2026-11-03 08:00:00")
        columns = ", ".join(["name", *fields])
        marks = ", ".join("?" * (len(fields) + 1))
        cursor = self.conn.execute(
            f"INSERT INTO companies ({columns}) VALUES ({marks})", [name, *fields.values()]
        )
        self.conn.commit()
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def check(self, company_id: int, **fields: Any) -> None:
        fields.setdefault("stage", "full")
        columns = ", ".join(["company_id", *fields])
        marks = ", ".join("?" * (len(fields) + 1))
        self.conn.execute(
            f"INSERT INTO checks ({columns}) VALUES ({marks})", [company_id, *fields.values()]
        )
        self.conn.commit()

    def leads(self) -> list[SourceLead]:
        return read_leads(self.path)


@pytest.fixture
def source(tmp_path: Path) -> Source:
    return Source(tmp_path / "companies.db")


async def _run(
    session_factory: async_sessionmaker[AsyncSession],
    account: Account,
    leads: list[SourceLead],
    *,
    apply: bool,
) -> LeadImportReport:
    async with session_factory() as session:
        return await import_leads(session, account.id, leads, apply=apply)


async def _candidates(
    session_factory: async_sessionmaker[AsyncSession], account: Account
) -> dict[str, LeadCandidate]:
    async with session_factory() as session:
        rows = await session.scalars(
            select(LeadCandidate).where(LeadCandidate.user_id == account.id)
        )
        return {row.company_name: row for row in rows}


async def _blocks(
    session_factory: async_sessionmaker[AsyncSession], account: Account
) -> list[LeadBlock]:
    async with session_factory() as session:
        rows = await session.scalars(select(LeadBlock).where(LeadBlock.user_id == account.id))
        return list(rows)


async def test_field_mapping(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    full = source.company("Full GmbH", fn="FN 100001 a", domain="full.at", plz="1010")
    source.check(
        full,
        category="Client",
        score=8,
        verdict="Hot",
        report_md="# Report",
        entry_angle="ignored",
        sources_json='["ftp://x", "https://full.at", "https://wko.at"]',
    )
    seed = source.company("Seed GmbH", fn="100002b")
    source.check(
        seed, stage="triage", category="Not a fit", score=2, verdict="Not a fit", reason="Too small"
    )
    triage = source.company("Triage GmbH")
    source.check(
        triage,
        stage="triage",
        category="Partner",
        verdict="Watch",
        entry_angle="Talk about X",
        reason="Y",
    )
    source.company("Unchecked GmbH", status="error")

    await _run(session_factory, alice, source.leads(), apply=True)
    rows = await _candidates(session_factory, alice)

    f = rows["Full GmbH"]
    assert (f.firmenbuch_number, f.domain, f.postal_code) == ("100001a", "full.at", "1010")
    assert (f.score, f.verdict, f.category) == (8, "hot", "client")
    assert f.entry_angle == "# Report"
    assert f.source == "lead-gen database"
    assert f.source_url == "https://full.at"
    assert str(f.collected_on) == "2026-11-02"
    assert f.status == "checked" and f.contacted_at is None

    s = rows["Seed GmbH"]
    assert (s.verdict, s.category, s.score) == ("not_a_fit", None, 2)
    assert s.entry_angle == "**Reason:** Too small"
    assert s.source_url is None

    t = rows["Triage GmbH"]
    assert t.entry_angle == "**Entry angle:** Talk about X\n\n**Reason:** Y"
    assert t.firmenbuch_number is None

    u = rows["Unchecked GmbH"]
    assert (u.score, u.verdict, u.category, u.entry_angle, u.status) == (
        None,
        None,
        None,
        None,
        "checked",
    )


async def test_the_highest_id_check_wins(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    c = source.company("Twice GmbH")
    source.check(c, verdict="Watch", score=3)
    source.check(c, verdict="Hot", score=9)

    await _run(session_factory, alice, source.leads(), apply=True)

    row = (await _candidates(session_factory, alice))["Twice GmbH"]
    assert (row.verdict, row.score) == ("hot", 9)


async def test_bad_values_are_imported_empty_with_a_warning(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    c = source.company("Odd GmbH", fn="n/a")
    source.check(c, verdict="Lukewarm", category="Friend", score=11)

    report = await _run(session_factory, alice, source.leads(), apply=True)

    row = (await _candidates(session_factory, alice))["Odd GmbH"]
    assert (row.verdict, row.category, row.score) == (None, None, None)
    assert row.firmenbuch_number is None
    assert len(report.warnings) == 4
    assert any("unreadable Firmenbuch number" in w for w in report.warnings)


async def test_a_row_without_a_name_is_skipped_with_a_warning(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    source.company("  ")
    source.company("")
    source.company("Named GmbH")

    report = await _run(session_factory, alice, source.leads(), apply=True)

    assert list(await _candidates(session_factory, alice)) == ["Named GmbH"]
    assert report.inserted == 1
    assert len([w for w in report.warnings if "without a company name" in w]) == 2


async def test_dry_run_writes_nothing_and_reports_what_apply_reports(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    source.company("A GmbH", fn="1a", contacted_at="2026-12-01 10:00:00", status="contacted")
    source.company("B GmbH", fn="2b", do_not_contact=1)
    source.company("C GmbH")
    leads = source.leads()

    dry = await _run(session_factory, alice, leads, apply=False)
    assert await _candidates(session_factory, alice) == {}
    assert await _blocks(session_factory, alice) == []

    real = await _run(session_factory, alice, leads, apply=True)
    assert dry == real
    assert (real.read, real.inserted, real.blocks_added, real.without_check) == (3, 3, 1, 3)
    assert real.contacted == ["A GmbH"] and real.dnc == ["B GmbH"]
    assert len(await _candidates(session_factory, alice)) == 3


async def test_a_second_apply_inserts_and_changes_nothing(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    source.company("A GmbH", fn="1a", contacted_at="2026-12-01 10:00:00")
    source.company("B GmbH", fn="2b", do_not_contact=1)
    source.company("C GmbH")
    leads = source.leads()
    await _run(session_factory, alice, leads, apply=True)
    before = await _candidates(session_factory, alice)

    again = await _run(session_factory, alice, leads, apply=True)

    after = await _candidates(session_factory, alice)
    assert (again.inserted, again.already_present, again.status_raised) == (0, 3, 0)
    assert again.blocks_added == 0
    assert {k: v.updated_at for k, v in before.items()} == {
        k: v.updated_at for k, v in after.items()
    }
    assert len(await _blocks(session_factory, alice)) == 1


async def test_contacted_and_dnc_are_carried_over_and_dnc_wins(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    source.company("Called GmbH", contacted_at="2026-12-01 10:00:00")
    source.company("Marked GmbH", status="contacted")
    source.company(
        "Both GmbH",
        do_not_contact=1,
        contacted_at="2026-11-20 10:00:00",
        updated_at="2026-12-05 12:00:00",
    )

    await _run(session_factory, alice, source.leads(), apply=True)
    rows = await _candidates(session_factory, alice)

    assert rows["Called GmbH"].status == "contacted"
    assert rows["Called GmbH"].contacted_at is not None
    assert rows["Called GmbH"].contacted_at.isoformat() == "2026-12-01T10:00:00+00:00"
    assert rows["Marked GmbH"].status == "contacted"
    assert rows["Marked GmbH"].contacted_at is None
    both = rows["Both GmbH"]
    assert both.status == "dnc" and both.contacted_at is not None
    assert both.dnc_at is not None and both.dnc_at.isoformat() == "2026-12-05T12:00:00+00:00"
    assert both.dnc_note and "approximate" in both.dnc_note
    [block] = await _blocks(session_factory, alice)
    assert block.name_key == company_key("Both GmbH")
    assert block.reason == "other"
    assert block.blocked_at == both.dnc_at


async def test_a_reimport_raises_the_status_and_never_lowers_it(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    to_contacted = source.company("Up1 GmbH", fn="1a")
    to_dnc = source.company("Up2 GmbH", fn="2b")
    lowered = source.company("Down1 GmbH", fn="3c")
    source.company("Down2 GmbH", fn="4d", contacted_at="2026-12-01 10:00:00")
    await _run(session_factory, alice, source.leads(), apply=True)
    async with session_factory() as session:
        for row in await session.scalars(select(LeadCandidate)):
            if row.company_name == "Down1 GmbH":
                row.status = "dnc"
            if row.company_name == "Down2 GmbH":
                row.status = "dnc"
            if row.company_name == "Up1 GmbH":
                row.entry_angle = "my own notes"
        await session.commit()
    source.conn.execute(
        "UPDATE companies SET contacted_at='2026-12-10 10:00:00' WHERE id=?", (to_contacted,)
    )
    source.conn.execute("UPDATE companies SET do_not_contact=1 WHERE id=?", (to_dnc,))
    source.conn.execute(
        "UPDATE companies SET contacted_at='2026-12-02 10:00:00' WHERE id=?", (lowered,)
    )
    source.conn.commit()

    report = await _run(session_factory, alice, source.leads(), apply=True)

    rows = await _candidates(session_factory, alice)
    assert report.status_raised == 2 and report.inserted == 0
    assert rows["Up1 GmbH"].status == "contacted"
    assert rows["Up1 GmbH"].contacted_at is not None
    assert rows["Up1 GmbH"].entry_angle == "my own notes"
    assert rows["Up2 GmbH"].status == "dnc"
    assert rows["Down1 GmbH"].status == "dnc"
    assert rows["Down2 GmbH"].status == "dnc"
    assert len(await _blocks(session_factory, alice)) == 1


@pytest.mark.parametrize(
    ("existing", "incoming", "matches"),
    [
        (("Old Name", "1a", None), ("New Name", "1a", None), True),
        (("Same", "1a", None), ("Same", "2b", None), False),
        (("Foo GmbH", None, None), ("FOO FlexCo", None, None), True),
        (("Foo GmbH", None, "1010"), ("Foo GmbH", None, "1020"), False),
        (("Foo GmbH", None, "1010"), ("Foo GmbH", None, None), True),
        (("Foo GmbH", None, "1010"), ("Foo GmbH", None, "1010"), True),
        (("Foo GmbH", None, None), ("Foo GmbH", "5e", None), True),
    ],
)
async def test_matching(
    source: Source,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    existing: tuple[str, str | None, str | None],
    incoming: tuple[str, str | None, str | None],
    matches: bool,
) -> None:
    async with session_factory() as session:
        session.add(
            LeadCandidate(
                user_id=alice.id,
                company_name=existing[0],
                firmenbuch_number=existing[1],
                postal_code=existing[2],
                source="WKO",
                collected_on=date(2026, 12, 1),
            )
        )
        await session.commit()
    source.company(incoming[0], fn=incoming[1], plz=incoming[2])

    report = await _run(session_factory, alice, source.leads(), apply=True)

    assert (report.already_present, report.inserted) == ((1, 0) if matches else (0, 1))


async def test_a_blocked_company_is_skipped_in_any_spelling(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        session.add(
            LeadBlock(
                user_id=alice.id,
                name_key=company_key("Foo Gesellschaft m.b.H."),
                company_name="Foo Gesellschaft m.b.H.",
                reason="objection",
            )
        )
        await session.commit()
    source.company("Foo GmbH")
    source.company("Bar GmbH")

    report = await _run(session_factory, alice, source.leads(), apply=True)

    assert (report.skipped_blocked, report.inserted) == (1, 1)
    assert list(await _candidates(session_factory, alice)) == ["Bar GmbH"]


async def test_another_users_rows_have_no_influence(
    source: Source,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    bob: Account,
) -> None:
    source.company("Foo GmbH", fn="1a", do_not_contact=1)
    source.company("Bar GmbH", fn="2b")
    await _run(session_factory, bob, source.leads(), apply=True)

    report = await _run(session_factory, alice, source.leads(), apply=True)

    assert (report.inserted, report.skipped_blocked, report.blocks_added) == (2, 0, 1)
    assert len(await _candidates(session_factory, alice)) == 2
    assert len(await _candidates(session_factory, bob)) == 2


async def test_two_rows_of_one_company_in_a_file_insert_once(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    source.company("Dup GmbH", fn="1a")
    source.company("Dup FlexCo")

    report = await _run(session_factory, alice, source.leads(), apply=True)

    assert (report.inserted, report.already_present) == (1, 1)


async def test_a_failed_import_writes_nothing(
    source: Source,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source.company("A GmbH")
    leads = source.leads()
    from app.importers import lead_database

    async def boom(*_: Any) -> bool:
        raise RuntimeError("boom")

    monkeypatch.setattr(lead_database, "is_blocked", boom)
    with pytest.raises(RuntimeError):
        await _run(session_factory, alice, leads, apply=True)
    assert await _candidates(session_factory, alice) == {}


def test_a_file_that_is_not_sqlite_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "x.db"
    path.write_text("name,fn\nA,1a\n" * 50)
    with pytest.raises(LeadDatabaseError):
        read_leads(path)


def test_a_database_without_the_tables_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "x.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE other (id INTEGER)")
    conn.commit()
    conn.close()
    with pytest.raises(LeadDatabaseError, match="no table companies"):
        read_leads(path)


def test_a_database_with_missing_columns_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "x.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE companies (id INTEGER, name TEXT)")
    conn.execute("CREATE TABLE checks (id INTEGER)")
    conn.commit()
    conn.close()
    with pytest.raises(LeadDatabaseError, match="companies lacks"):
        read_leads(path)


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(LeadDatabaseError, match="not a file"):
        read_leads(tmp_path / "nope.db")


def test_a_truncated_file_is_refused(source: Source, tmp_path: Path) -> None:
    for i in range(300):
        source.company(f"Company {i} GmbH", domain="x" * 200)
    source.conn.close()
    data = source.path.read_bytes()
    cut = tmp_path / "cut.db"
    cut.write_bytes(data[: len(data) // 2])
    with pytest.raises(LeadDatabaseError):
        read_leads(cut)


async def test_a_company_blocked_through_the_api_is_skipped_by_a_later_import(
    client: AsyncClient,
    source: Source,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    source.company("Blocked GmbH", fn="1a")
    source.company("Fine GmbH", fn="2b")
    response = await client.post(
        "/leads/blocks", json={"company_name": "blocked"}, headers=alice.headers
    )
    assert response.status_code == 201

    report = await _run(session_factory, alice, source.leads(), apply=True)

    assert list(await _candidates(session_factory, alice)) == ["Fine GmbH"]
    assert report.skipped_blocked == 1


async def test_names_of_people_are_stripped_from_imported_reports(
    source: Source, session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    company = source.company("Named GmbH")
    source.check(
        company,
        report_md="# Report\n\nGeschäftsführer: Max Muster\nWebsite is slow; Cloud Audit fits.",
    )

    await _run(session_factory, alice, source.leads(), apply=True)

    report = (await _candidates(session_factory, alice))["Named GmbH"].entry_angle
    assert report is not None
    assert "Muster" not in report
    assert "Geschäftsführer: [name removed]" in report
    assert "Website is slow; Cloud Audit fits." in report
