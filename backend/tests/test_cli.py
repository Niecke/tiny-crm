"""`python -m app.cli`: creating accounts and inviting them.

The commands' async bodies are driven directly — asyncio.run() cannot nest in
the test's event loop — with the CLI's database and sender pointed at the test's.
"""

import io
import sqlite3
import sys
import tarfile
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import pytest
import typer
from fastapi_users.db import SQLAlchemyUserDatabase
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from typer.testing import CliRunner

from app import cli, retention
from app.auth.users import User
from app.google_client import GoogleError
from app.importers.lead_database import read_leads
from app.importers.letters import LetterSource, read_files
from app.models import Deal, Organization, RetentionMark
from app.models.lead import LeadCandidate
from app.models.letter import Letter
from tests.conftest import Account, Outbox, create_resource
from tests.fake_google import FakeGmail, FakeGoogle, connect, connect_and_confirm, invalid_grant
from tests.retention_data import count, seed_acme
from tests.test_lead_database_import import SCHEMA
from tests.test_letter_import import letter_text
from tests.test_password_reset import token_from


@pytest.fixture
def cli_outbox(
    monkeypatch: pytest.MonkeyPatch, session_factory: async_sessionmaker[AsyncSession]
) -> Iterator[Outbox]:
    box = Outbox()
    monkeypatch.setattr(cli, "_session_factory", session_factory)
    monkeypatch.setattr(cli, "get_mail_sender", lambda: box)
    yield box


async def _user(session_factory: async_sessionmaker[AsyncSession], email: str) -> User | None:
    async with session_factory() as session:
        return await SQLAlchemyUserDatabase(session, User).get_by_email(email)


async def test_create_user_mails_an_invite_that_sets_the_password(
    client: AsyncClient,
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await cli._create_user("carol@example.com", "Carol", superuser=False, password=None)

    [mail] = cli_outbox.sent
    assert mail.to_address == "carol@example.com"
    assert mail.subject == "Your tinyCRM account"
    assert mail.text.startswith("Hello Carol,")

    response = await client.post(
        "/auth/reset-password",
        json={"token": token_from(mail), "password": "carols-own-secret"},
    )
    assert response.status_code == 200
    login = await client.post(
        "/auth/jwt/login", data={"username": "carol@example.com", "password": "carols-own-secret"}
    )
    assert login.status_code == 200

    user = await _user(session_factory, "carol@example.com")
    assert user is not None and user.is_verified and not user.is_superuser


async def test_set_password_skips_the_invite(
    client: AsyncClient, cli_outbox: Outbox, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    await cli._create_user("dave@example.com", None, superuser=True, password="daves-secret")

    assert cli_outbox.sent == []
    login = await client.post(
        "/auth/jwt/login", data={"username": "dave@example.com", "password": "daves-secret"}
    )
    assert login.status_code == 200
    user = await _user(session_factory, "dave@example.com")
    assert user is not None and user.is_superuser


async def test_a_set_password_must_follow_the_rule(
    cli_outbox: Outbox, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    with pytest.raises(typer.Exit):
        await cli._create_user("erin@example.com", None, superuser=False, password="short")

    assert await _user(session_factory, "erin@example.com") is None


async def test_an_existing_address_is_refused(
    cli_outbox: Outbox, capsys: pytest.CaptureFixture[str]
) -> None:
    await cli._create_user("carol@example.com", None, superuser=False, password=None)

    with pytest.raises(typer.Exit):
        await cli._create_user("carol@example.com", None, superuser=False, password=None)

    assert "already exists" in capsys.readouterr().err
    assert len(cli_outbox.sent) == 1


async def test_without_mail_nothing_is_created(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: async_sessionmaker[AsyncSession],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "_session_factory", session_factory)
    monkeypatch.setattr(cli, "get_mail_sender", lambda: None)

    with pytest.raises(typer.Exit):
        await cli._create_user("carol@example.com", None, superuser=False, password=None)

    assert "BREVO_API_KEY" in capsys.readouterr().err
    assert await _user(session_factory, "carol@example.com") is None


async def test_a_failed_invite_keeps_the_account_and_says_how_to_retry(
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli_outbox.fail = True

    with pytest.raises(typer.Exit):
        await cli._create_user("carol@example.com", None, superuser=False, password=None)

    assert "python -m app.cli invite carol@example.com" in capsys.readouterr().err
    assert await _user(session_factory, "carol@example.com") is not None

    cli_outbox.fail = False
    await cli._invite("carol@example.com")
    assert len(cli_outbox.sent) == 1


async def test_invite_needs_an_existing_account(
    cli_outbox: Outbox, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(typer.Exit):
        await cli._invite("nobody@example.com")

    assert "no user" in capsys.readouterr().err


# --- google-sync ---------------------------------------------------------------


@pytest.fixture
def cli_google(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: async_sessionmaker[AsyncSession],
    google: FakeGoogle,
    gmail: FakeGmail,
) -> FakeGoogle:
    monkeypatch.setattr(cli, "_session_factory", session_factory)
    monkeypatch.setattr(cli, "http_client", lambda: google)
    monkeypatch.setattr(cli, "http_gmail_client", lambda: gmail)
    return google


async def test_google_sync_syncs_every_confirmed_account(
    client: AsyncClient, alice: Account, cli_google: FakeGoogle
) -> None:
    await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    await connect_and_confirm(client, alice)

    await cli._google_sync()

    assert len(cli_google.people) == 1


async def test_google_sync_exits_non_zero_when_an_account_fails(
    client: AsyncClient, alice: Account, cli_google: FakeGoogle
) -> None:
    await connect_and_confirm(client, alice)
    cli_google.refresh_error = invalid_grant()

    with pytest.raises(typer.Exit) as exited:
        await cli._google_sync()

    assert exited.value.exit_code == 1


async def test_a_mail_failure_exits_non_zero_after_the_contacts(
    client: AsyncClient,
    alice: Account,
    cli_google: FakeGoogle,
    gmail: FakeGmail,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await connect(client, alice, mail=True)
    await cli._google_sync()  # takes the history cursor
    gmail.fail[gmail.add()] = GoogleError("Google answered HTTP 500 to messages.get")

    with pytest.raises(typer.Exit) as exited:
        await cli._google_sync()

    assert exited.value.exit_code == 1
    out = capsys.readouterr().out
    assert "Google Contacts: 0 account(s) synced, 0 failed." in out
    assert "Gmail: 0 account(s) read, 1 failed." in out


async def test_mail_is_read_although_the_contacts_sync_failed(
    client: AsyncClient,
    alice: Account,
    cli_google: FakeGoogle,
    gmail: FakeGmail,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await connect(client, alice, mail=True)
    confirmed = await client.post("/google/sync/confirm", headers=alice.headers)
    assert confirmed.status_code == 200

    async def broken(*args: object) -> None:
        raise GoogleError("Google answered HTTP 500 to connections.list")

    monkeypatch.setattr(cli_google, "list_connections", broken)

    with pytest.raises(typer.Exit):
        await cli._google_sync()

    assert gmail.called("profile")


async def test_google_sync_refuses_to_run_unconfigured(
    monkeypatch: pytest.MonkeyPatch, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    monkeypatch.setattr(cli, "_session_factory", session_factory)
    monkeypatch.setattr(cli, "http_client", lambda: None)

    with pytest.raises(typer.Exit) as exited:
        await cli._google_sync()

    assert exited.value.exit_code == 1


def _lead_db(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO companies (name, fn) VALUES ('Alpha GmbH', '1a')")
    conn.execute("INSERT INTO companies (name, do_not_contact) VALUES ('Beta GmbH', 1)")
    conn.commit()
    conn.close()
    return path


async def _lead_count(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        return len((await session.scalars(select(LeadCandidate))).all())


async def test_import_leads_dry_run_reports_and_writes_nothing(
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await cli._import_leads(alice.email, _lead_db(tmp_path / "l.db"), apply=False)

    out = capsys.readouterr().out
    assert "To insert: 2" in out and "Do not contact: Beta GmbH" in out
    assert "Dry run: nothing written. Repeat with --apply." in out
    assert await _lead_count(session_factory) == 0


async def test_import_leads_apply_writes(
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await cli._import_leads(alice.email, _lead_db(tmp_path / "l.db"), apply=True)

    assert "Inserted: 2" in capsys.readouterr().out
    assert await _lead_count(session_factory) == 2


async def test_import_leads_refuses_an_unknown_user(
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(typer.Exit) as exit_info:
        await cli._import_leads("nobody@example.com", _lead_db(tmp_path / "l.db"), apply=True)

    assert exit_info.value.exit_code == 1
    assert "no user with the address nobody@example.com" in capsys.readouterr().err
    assert await _lead_count(session_factory) == 0


async def test_import_leads_refuses_a_missing_file_and_a_foreign_database(
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(typer.Exit) as exit_info:
        await cli._import_leads(alice.email, tmp_path / "nope.db", apply=True)
    assert exit_info.value.exit_code == 1
    assert "not a file" in capsys.readouterr().err

    other = tmp_path / "other.db"
    sqlite3.connect(other).execute("CREATE TABLE t (id INTEGER)").connection.commit()
    with pytest.raises(typer.Exit):
        await cli._import_leads(alice.email, other, apply=True)
    assert "not a lead-gen database" in capsys.readouterr().err
    assert await _lead_count(session_factory) == 0


def test_import_leads_reads_the_file_from_stdin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = _lead_db(tmp_path / "l.db")
    seen: list[tuple[str, int, bool]] = []

    async def fake(email: str, path: Path, apply: bool) -> None:
        seen.append((email, len(read_leads(path)), apply))

    monkeypatch.setattr(cli, "_import_leads", fake)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(db.read_bytes())))

    cli.import_leads_command("a@example.com", "-", True)

    assert seen == [("a@example.com", 2, True)]


# --- import-letters (#535) -------------------------------------------------------


async def _letters_in(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        return len((await session.scalars(select(Letter))).all())


async def _deal_for_letters(
    session_factory: async_sessionmaker[AsyncSession], alice: Account
) -> None:
    async with session_factory() as session:
        organization = Organization(user_id=alice.id, name="Foo GmbH")
        session.add(organization)
        await session.flush()
        session.add(
            Deal(
                user_id=alice.id,
                title="Foo",
                stage="lead",
                organization_id=organization.id,
                stage_changed_at=datetime.now(UTC),
            )
        )
        await session.commit()


async def test_import_letters_is_a_dry_run_until_apply(
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _deal_for_letters(session_factory, alice)
    (tmp_path / "a.md").write_text(letter_text(), encoding="utf-8")
    source = read_files([tmp_path / "a.md"])

    await cli._import_letters(alice.email, source, apply=False)
    assert "To insert: 1" in capsys.readouterr().out
    assert await _letters_in(session_factory) == 0

    await cli._import_letters(alice.email, source, apply=True)
    assert "Inserted: 1" in capsys.readouterr().out
    assert await _letters_in(session_factory) == 1

    await cli._import_letters(alice.email, source, apply=True)
    assert "Already present: 1" in capsys.readouterr().out
    assert await _letters_in(session_factory) == 1


async def test_import_letters_refuses_an_unknown_user(
    cli_outbox: Outbox, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(typer.Exit) as exit_info:
        await cli._import_letters("nobody@example.com", LetterSource(), apply=True)
    assert exit_info.value.exit_code == 1
    assert "no user with the address nobody@example.com" in capsys.readouterr().err


def test_import_letters_reads_a_tar_archive_from_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, list[str], bool]] = []

    async def fake(email: str, source: LetterSource, apply: bool) -> None:
        seen.append((email, [s.name for s in source.letters], apply))

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        data = letter_text().encode()
        info = tarfile.TarInfo("briefe/a.md")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    monkeypatch.setattr(cli, "_import_letters", fake)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(buffer.getvalue())))

    cli.import_letters_command("a@example.com", ["-"], True)

    assert seen == [("a@example.com", ["a.md"], True)]


def test_import_letters_names_a_missing_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(typer.Exit) as exit_info:
        cli.import_letters_command("a@example.com", [str(tmp_path / "nope.md")], False)
    assert exit_info.value.exit_code == 1
    assert "is not a file" in capsys.readouterr().err


async def _link_fixture(
    session_factory: async_sessionmaker[AsyncSession], account: Account
) -> UUID:
    async with session_factory() as session:
        org = Organization(user_id=account.id, name="Acme GmbH")
        lead = LeadCandidate(
            user_id=account.id,
            company_name="ACME",
            source="WKO",
            collected_on=date(2026, 12, 1),
            status="contacted",
        )
        session.add_all([org, lead])
        await session.commit()
        return lead.id


async def _linked_to(session_factory: async_sessionmaker[AsyncSession], lead: UUID) -> UUID | None:
    async with session_factory() as session:
        row = await session.get(LeadCandidate, lead)
        assert row is not None
        return row.promoted_organization_id


async def test_link_leads_dry_run_reports_and_writes_nothing(
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lead = await _link_fixture(session_factory, alice)

    await cli._link_leads(alice.email, apply=False)

    out = capsys.readouterr().out
    assert "Linked: 1" in out and "ACME -> Acme GmbH, by name" in out
    assert "Dry run: nothing written. Repeat with --apply." in out
    assert await _linked_to(session_factory, lead) is None


async def test_link_leads_apply_links_once(
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
    capsys: pytest.CaptureFixture[str],
) -> None:
    lead = await _link_fixture(session_factory, alice)

    await cli._link_leads(alice.email, apply=True)
    assert "Linked: 1" in capsys.readouterr().out
    assert await _linked_to(session_factory, lead) is not None

    await cli._link_leads(alice.email, apply=True)
    assert "Linked: 0" in capsys.readouterr().out


async def test_link_leads_refuses_an_unknown_user(
    cli_outbox: Outbox,
    session_factory: async_sessionmaker[AsyncSession],
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(typer.Exit) as exit_info:
        await cli._link_leads("nobody@example.com", apply=True)

    assert exit_info.value.exit_code == 1
    assert "no user with the address nobody@example.com" in capsys.readouterr().err


async def test_retention_report_lists_ids_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: async_sessionmaker[AsyncSession],
    alice: Account,
) -> None:
    monkeypatch.setattr(cli, "_session_factory", session_factory)

    async def refuse(key: str) -> None:
        raise AssertionError("the report must not touch a file")

    monkeypatch.setattr(retention, "delete_object_all_versions", refuse)
    acme = await seed_acme(session_factory, alice)

    report = "\n".join(await cli._retention_report(datetime.now(UTC)))

    assert f"would mark: 1 (organization {acme.ids['organization']})" in report
    assert f"delete 1 contacts: {acme.ids['contact']}" in report
    assert f"mask 1 deals: {acme.ids['deal']}" in report
    for name in ("Acme", "Maria", "Muster", "alice@"):
        assert name not in report
    assert await count(session_factory, RetentionMark) == 0
    assert await count(session_factory, LeadCandidate) == 1
    # Two years before the last contact was, nothing is due.
    early = "\n".join(await cli._retention_report(datetime(2019, 1, 1, tzinfo=UTC)))
    assert "would mark: 0" in early


def test_retention_report_as_of_is_that_day(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[datetime] = []

    async def fake(now: datetime) -> None:
        seen.append(now)

    monkeypatch.setattr(cli, "_print_retention_report", fake)

    result = CliRunner().invoke(cli.cli, ["retention-report", "--as-of", "2029-03-01"])

    assert result.exit_code == 0, result.output
    assert seen == [datetime(2029, 3, 1, 3, 37, tzinfo=UTC)]
