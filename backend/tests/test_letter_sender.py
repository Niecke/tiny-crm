"""The company settings, the users' letter sender and the seed from
LETTER_SENDER (#591)."""

from typing import Any

import asyncpg  # type: ignore[import-untyped]
import pytest
from httpx2 import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import letter_sender
from app.auth.users import User
from app.config import LetterSender, settings
from app.letter_sender import seed_at_startup, seed_from_settings
from app.models.letter_sender import CompanySettings, UserLetterSender
from tests.conftest import Account

COMPANY_URL = "/admin/company"
PERSONAL_URL = "/users/me/letter-sender"

COMPANY: dict[str, Any] = {
    "firma": "Beispiel GmbH",
    "firmeninhaber": None,
    "adresse_zeile1": "Beispielweg 1",
    "adresse_zeile2": "1010 Wien",
    "ort_kurz": "1010 Wien",
    "web": "beispiel.example",
    "gisa": "00000000",
    "fn": "FN 000000 a",
    "gericht": "Handelsgericht Wien",
    "tagline": "Beratung",
    "datenschutz_url": None,
    "datenschutz_hinweis": None,
    "datenschutz_hinweis_en": None,
}
PERSONAL: dict[str, Any] = {
    "inhaber": "Erika Beispiel",
    "rolle": "Geschäftsführung",
    "email": "office@beispiel.example",
    "termin_url": "https://beispiel.example/termin",
}


# --- The endpoints -------------------------------------------------------------


async def test_only_a_superuser_reads_and_saves_the_company(
    client: AsyncClient, alice: Account
) -> None:
    for headers, status in (({}, 401), (alice.headers, 403)):
        assert (await client.get(COMPANY_URL, headers=headers)).status_code == status
        response = await client.put(COMPANY_URL, json=COMPANY, headers=headers)
        assert response.status_code == status


async def test_the_company_is_null_until_saved_and_a_second_save_replaces(
    client: AsyncClient, root: Account
) -> None:
    response = await client.get(COMPANY_URL, headers=root.headers)
    assert (response.status_code, response.json()) == (200, None)

    first = {**COMPANY, "datenschutz_url": "https://beispiel.example/privacy"}
    response = await client.put(COMPANY_URL, json=first, headers=root.headers)
    assert (response.status_code, response.json()) == (200, first)
    assert (await client.get(COMPANY_URL, headers=root.headers)).json() == first

    second = {**COMPANY, "firma": "  Neu GmbH  "}
    response = await client.put(COMPANY_URL, json=second, headers=root.headers)
    assert response.json() == {**COMPANY, "firma": "Neu GmbH"}
    assert (await client.get(COMPANY_URL, headers=root.headers)).json() == response.json()


async def test_each_user_reads_and_saves_only_their_own_sender(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    assert (await client.get(PERSONAL_URL)).status_code == 401
    response = await client.get(PERSONAL_URL, headers=alice.headers)
    assert (response.status_code, response.json()) == (200, None)

    response = await client.put(PERSONAL_URL, json=PERSONAL, headers=alice.headers)
    assert (response.status_code, response.json()) == (200, PERSONAL)
    assert (await client.get(PERSONAL_URL, headers=bob.headers)).json() is None

    theirs = {**PERSONAL, "inhaber": "Bob Birke"}
    assert (await client.put(PERSONAL_URL, json=theirs, headers=bob.headers)).status_code == 200
    changed = {**PERSONAL, "rolle": "Inhaberin"}
    await client.put(PERSONAL_URL, json=changed, headers=alice.headers)
    assert (await client.get(PERSONAL_URL, headers=alice.headers)).json() == changed
    assert (await client.get(PERSONAL_URL, headers=bob.headers)).json() == theirs


@pytest.mark.parametrize(
    ("url", "change"),
    [
        (COMPANY_URL, {"firma": "   "}),
        (COMPANY_URL, {"tagline": "two\nlines"}),
        (COMPANY_URL, {"gericht": "x" * 301}),
        (COMPANY_URL, {"datenschutz_url": "javascript:alert(1)"}),
        (COMPANY_URL, {"datenschutz_hinweis": "x" * 2_001}),
        (COMPANY_URL, {"datenschutz_hinweis_en": "> " * 30 + "x"}),
        (COMPANY_URL, {"datenschutz_url": "https://x.example/my privacy"}),
        (COMPANY_URL, {"datenschutz_url": "https://x.example/a>b"}),
        (COMPANY_URL, {"datenschutz_url": "https://x.example/<a"}),
        (COMPANY_URL, {"datenschutz_hinweis": "---"}),
        (COMPANY_URL, {"datenschutz_hinweis_en": "***\n\n- \n\n# \n> &nbsp;"}),
        (PERSONAL_URL, {"inhaber": ""}),
        (PERSONAL_URL, {"email": "a@b.example\nBcc: c@d.example"}),
        (PERSONAL_URL, {"rolle": "x" * 301}),
        (PERSONAL_URL, {"termin_url": "javascript:alert(1)"}),
        (PERSONAL_URL, {"termin_url": ""}),
    ],
)
async def test_a_value_the_letter_cannot_take_is_422(
    client: AsyncClient, root: Account, url: str, change: dict[str, str]
) -> None:
    body = {**(COMPANY if url == COMPANY_URL else PERSONAL), **change}
    response = await client.put(url, json=body, headers=root.headers)
    assert response.status_code == 422, response.text
    assert (await client.get(url, headers=root.headers)).json() is None


async def test_a_blank_notice_is_stored_as_null(client: AsyncClient, root: Account) -> None:
    body = {
        **COMPANY,
        "firmeninhaber": " ",
        "datenschutz_url": " ",
        "datenschutz_hinweis": " \n ",
        "datenschutz_hinweis_en": "",
    }
    response = await client.put(COMPANY_URL, json=body, headers=root.headers)
    assert (response.status_code, response.json()) == (200, COMPANY)


# --- The seed from LETTER_SENDER -----------------------------------------------

SEED = LetterSender(
    **{k: v for k, v in COMPANY.items() if not k.startswith("datenschutz")}, **PERSONAL
)
# The seed names LETTER_SENDER's person as the company's owner.
SEEDED_COMPANY = {**COMPANY, "firmeninhaber": PERSONAL["inhaber"]}

Factory = async_sessionmaker[AsyncSession]


@pytest.fixture
def letter_sender_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "letter_sender", SEED)


async def _seed(session_factory: Factory) -> None:
    async with session_factory() as session:
        await seed_from_settings(session)


async def _seeded(session_factory: Factory) -> tuple[list[str], list[object]]:
    """The company names, and the users who have sender data."""
    async with session_factory() as session:
        companies = (await session.execute(select(CompanySettings.firma))).scalars().all()
        users = (await session.execute(select(UserLetterSender.user_id))).scalars().all()
    return list(companies), list(users)


async def _set_user(session_factory: Factory, account: Account, **values: object) -> None:
    async with session_factory() as session:
        await session.execute(
            update(User).where(User.id == account.id).values(**values)  # type: ignore[arg-type]
        )
        await session.commit()


@pytest.mark.usefixtures("letter_sender_set")
async def test_the_seed_fills_both_tables_once(
    client: AsyncClient, root: Account, session_factory: Factory
) -> None:
    await _seed(session_factory)
    assert await _seeded(session_factory) == (["Beispiel GmbH"], [root.id])
    assert (await client.get(COMPANY_URL, headers=root.headers)).json() == SEEDED_COMPANY
    assert (await client.get(PERSONAL_URL, headers=root.headers)).json() == PERSONAL

    edited = {**COMPANY, "firma": "Edited GmbH"}
    await client.put(COMPANY_URL, json=edited, headers=root.headers)
    await _seed(session_factory)
    assert await _seeded(session_factory) == (["Edited GmbH"], [root.id])


async def test_the_seed_keeps_an_owner_the_setting_names(
    client: AsyncClient,
    root: Account,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owned = SEED.model_copy(update={"firmeninhaber": "Otto Eigner"})
    monkeypatch.setattr(settings, "letter_sender", owned)
    await _seed(session_factory)
    company = (await client.get(COMPANY_URL, headers=root.headers)).json()
    assert company["firmeninhaber"] == "Otto Eigner"


@pytest.mark.usefixtures("letter_sender_set")
async def test_the_seed_fills_an_empty_table_on_its_own(
    client: AsyncClient, root: Account, session_factory: Factory
) -> None:
    await client.put(COMPANY_URL, json={**COMPANY, "firma": "Own GmbH"}, headers=root.headers)
    await _seed(session_factory)
    assert await _seeded(session_factory) == (["Own GmbH"], [root.id])


@pytest.mark.usefixtures("letter_sender_set")
async def test_the_seed_prefers_the_user_with_that_email(
    alice: Account, root: Account, session_factory: Factory
) -> None:
    await _set_user(session_factory, alice, email="Office@Beispiel.Example")
    await _seed(session_factory)
    assert (await _seeded(session_factory))[1] == [alice.id]


@pytest.mark.usefixtures("letter_sender_set")
async def test_the_seed_takes_the_only_active_superuser(
    alice: Account, root: Account, session_factory: Factory
) -> None:
    await _seed(session_factory)
    assert (await _seeded(session_factory))[1] == [root.id]


@pytest.mark.usefixtures("letter_sender_set")
async def test_the_seed_takes_the_only_active_user(
    alice: Account, bob: Account, session_factory: Factory
) -> None:
    await _set_user(session_factory, bob, is_active=False)
    await _seed(session_factory)
    assert (await _seeded(session_factory))[1] == [alice.id]


@pytest.mark.usefixtures("letter_sender_set")
async def test_the_seed_gives_the_person_to_nobody_when_it_is_ambiguous(
    alice: Account, bob: Account, session_factory: Factory
) -> None:
    await _seed(session_factory)
    assert await _seeded(session_factory) == (["Beispiel GmbH"], [])


async def test_without_the_setting_nothing_is_seeded(
    root: Account, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "letter_sender", None)
    await _seed(session_factory)
    assert await _seeded(session_factory) == ([], [])


async def test_a_value_the_form_would_refuse_is_seeded_and_readable(
    client: AsyncClient,
    root: Account,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    odd = SEED.model_copy(update={"firma": "x" * 400, "termin_url": "cal.example/me"})
    monkeypatch.setattr(settings, "letter_sender", odd)
    await _seed(session_factory)
    assert (await client.get(COMPANY_URL, headers=root.headers)).json()["firma"] == "x" * 400
    personal = (await client.get(PERSONAL_URL, headers=root.headers)).json()
    assert personal["termin_url"] == "cal.example/me"


@pytest.mark.usefixtures("letter_sender_set")
async def test_startup_seeds_through_its_own_session(
    root: Account, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(letter_sender, "_session_factory", session_factory)
    await seed_at_startup()
    assert await _seeded(session_factory) == (["Beispiel GmbH"], [root.id])


@pytest.mark.usefixtures("letter_sender_set")
async def test_startup_survives_missing_tables(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail(session: AsyncSession) -> None:
        raise ProgrammingError("SELECT", {}, Exception("relation does not exist"))

    monkeypatch.setattr(letter_sender, "seed_from_settings", fail)
    await seed_at_startup()
    assert "Could not seed" in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        asyncpg.CannotConnectNowError("the database system is starting up"),
        asyncpg.TooManyConnectionsError("too many clients"),
        asyncpg.InterfaceError("connection is closed"),
    ],
)
@pytest.mark.usefixtures("letter_sender_set")
async def test_startup_survives_a_refused_connect(
    error: Exception, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail(session: AsyncSession) -> None:
        raise error

    monkeypatch.setattr(letter_sender, "seed_from_settings", fail)
    await seed_at_startup()
    assert "Could not seed" in caplog.text
