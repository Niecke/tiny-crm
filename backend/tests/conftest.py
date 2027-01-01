"""Test fixtures: a throwaway Postgres, an ASGI client, and two separate users.

The database is a real Postgres — the models use `ARRAY(String)`, `ilike` and
timestamptz, none of which SQLite would exercise honestly. One scratch database
is created for the session, given its schema once and dropped afterwards; its
tables are emptied before every test, so tests never see each other's rows. A
check at the end of the session fails the run if a test left the schema
different from how it started.

By default the suite expects the in-memory server from compose.test.yml on
port 55433 (`podman-compose -f compose.test.yml up -d`). Point it at another
server with TEST_DATABASE_URL, e.g. the dev stack's:

    TEST_DATABASE_URL=postgresql+asyncpg://crm:crm@localhost:5432/postgres uv run pytest

Every pytest-xdist worker (`-n auto`) runs its own session, so each gets a
scratch database of its own.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fakeredis import FakeAsyncRedis, FakeServer
from fastapi_users.password import PasswordHelper
from httpx2 import ASGITransport, AsyncClient, Response
from procrastinate.testing import InMemoryConnector
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app import ai_usage, integrations, ratelimit_store
from app.auth.sessions import open_session
from app.auth.users import User, UserManager
from app.config import settings
from app.db import Base, get_session
from app.jobs import briefing as briefing_jobs
from app.jobs import business_cards as card_jobs
from app.jobs import jobs_app
from app.jobs import leads as lead_jobs
from app.jobs import mail as mail_jobs
from app.jobs import mail_ai as mail_ai_jobs
from app.jobs import paperless as paperless_jobs
from app.jobs import research as research_jobs
from app.mail import Mail, PermanentMailError, TransientMailError, get_mail_sender
from app.main import app

# The fake Google account's fixtures, for test_google_sync.py and the
# cross-user tests alike.
from tests.fake_google import gmail, gmail_api, google, google_settings  # noqa: F401

# The fake AI provider of mail evaluation (#549).
from tests.fake_inference import inference, mail_ai_on  # noqa: F401

# The shipped placeholder is too short for HS256 and PyJWT warns on every token.
# check_secure_defaults() only runs in the lifespan hook, which tests do not use.
settings.jwt_secret = "test-secret-" + "0" * 52
# UserManager copied the placeholder into its token secrets at import time.
UserManager.reset_password_token_secret = settings.jwt_secret
UserManager.verification_token_secret = settings.jwt_secret
# A developer's backend/.env may hold a real Brevo key; no test sends real mail.
# Tests that need a sender use the `outbox` fixture.
settings.brevo_api_key = None
settings.mail_from_address = "crm@example.com"
settings.app_url = "https://crm.example.com"
# Nor does any test reach a real Paperless: test_paperless.py sets its own.
settings.paperless_api_url = None
settings.paperless_api_token = None
settings.paperless_public_url = None
settings.paperless_tag = "tinycrm"
# Nor a real Redis: rate limits are counted in memory, and the throttle tests
# run a fake one beside it (`throttle_store`).
settings.redis_url = None

# Server to create the scratch database on. The database named here is only used
# to issue CREATE DATABASE, so any existing one works.
ADMIN_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://crm:crm@localhost:55433/postgres"
)

TEST_PASSWORD = "correct horse battery staple"
# Hashing is deliberately slow, so the suite pays for it once instead of per user.
_PASSWORD_HASH = PasswordHelper().hash(TEST_PASSWORD)


def _with_database(url: str, name: str) -> str:
    base, _, _ = url.rpartition("/")
    return f"{base}/{name}"


async def _run_on_admin(statement: str) -> None:
    # CREATE/DROP DATABASE cannot run inside a transaction block.
    engine = create_async_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.exec_driver_sql(statement)
    finally:
        await engine.dispose()


async def empty_tables(conn: AsyncConnection) -> None:
    """Empty every model table and restart its sequences, in one statement.

    One TRUNCATE is a single catalog round trip instead of dropping and
    creating dozens of tables. The names are quoted: one table is called `user`.
    """
    quote = conn.dialect.identifier_preparer.quote
    names = ", ".join(quote(table.name) for table in Base.metadata.sorted_tables)
    await conn.exec_driver_sql(f"TRUNCATE {names} RESTART IDENTITY CASCADE")


# One query per kind of object. Each yields strings that change when the object
# does; schema `public` only, since the scratch database is the test's own.
_SCHEMA_QUERIES = {
    "relations": """
        SELECT c.relname || ' ' || c.relkind::text FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'""",
    "columns": """
        SELECT a.attrelid::regclass::text || '.' || a.attname || ' ' ||
               format_type(a.atttypid, a.atttypmod) || ' ' || a.attnotnull::text
        FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND a.attnum > 0 AND NOT a.attisdropped""",
    "defaults": """
        SELECT d.adrelid::regclass::text || '.' || a.attname || ' ' ||
               pg_get_expr(d.adbin, d.adrelid)
        FROM pg_attrdef d
        JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum
        JOIN pg_class c ON c.oid = d.adrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'""",
    "indexes": "SELECT tablename || ' ' || indexdef FROM pg_indexes WHERE schemaname = 'public'",
    "functions": """
        SELECT p.oid::regprocedure::text || ' ' || md5(p.prosrc) FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public'""",
    "types": """
        SELECT t.typname || ' ' || t.typtype::text FROM pg_type t
        JOIN pg_namespace n ON n.oid = t.typnamespace WHERE n.nspname = 'public'""",
    "constraints": """
        SELECT con.conrelid::regclass::text || ' ' || con.conname || ' ' ||
               pg_get_constraintdef(con.oid)
        FROM pg_constraint con JOIN pg_namespace n ON n.oid = con.connamespace
        WHERE n.nspname = 'public'""",
    "extensions": "SELECT extname || ' ' || extversion FROM pg_extension",
    "triggers": """
        SELECT tgrelid::regclass::text || ' ' || tgname FROM pg_trigger
        WHERE NOT tgisinternal""",
}


async def schema_snapshot(conn: AsyncConnection) -> set[str]:
    """What the database holds besides rows, as a set of 'kind: description'."""
    found: set[str] = set()
    for kind, query in _SCHEMA_QUERIES.items():
        rows = await conn.execute(text(query))
        found |= {f"{kind}: {row[0]}" for row in rows}
    return found


def schema_difference(before: set[str], after: set[str]) -> list[str]:
    """Lines starting `+` for what appeared and `-` for what went missing."""
    return [f"+ {item}" for item in sorted(after - before)] + [
        f"- {item}" for item in sorted(before - after)
    ]


async def _build_schema(url: str) -> set[str]:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with engine.connect() as conn:
            return await schema_snapshot(conn)
    finally:
        await engine.dispose()


async def _current_schema(url: str) -> set[str]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            return await schema_snapshot(conn)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """A scratch database for this run, with its schema, dropped when the session ends.

    The schema is built once. If the tests change it (a table, a type, a
    function left behind), the session fails here instead of letting the next
    test depend on it.
    """
    name = f"tinycrm_test_{uuid.uuid4().hex[:12]}"
    asyncio.run(_run_on_admin(f'CREATE DATABASE "{name}"'))
    try:
        url = _with_database(ADMIN_URL, name)
        initial = asyncio.run(_build_schema(url))
        yield url
        difference = schema_difference(initial, asyncio.run(_current_schema(url)))
        if difference:
            raise AssertionError("the tests changed the database schema:\n" + "\n".join(difference))
    finally:
        asyncio.run(_run_on_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
async def session_factory(database_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Empty tables for one test.

    The schema comes from the models rather than from Alembic: `alembic check`
    already proves the two agree, and emptying the tables keeps each test
    independent. ci/smoke.sh runs the real migrations against a real container.
    The schema itself is built once per session, in `database_url`.
    """
    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await empty_tables(conn)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def no_outcome_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """Integration outcomes are written in a session of their own
    (app/integrations.py): without this a test would reach a developer's
    database. Recording is then a no-op; `client` and `run_jobs` point it at the
    test's database."""

    def refuse() -> None:
        raise RuntimeError("this test has no database for integration outcomes")

    monkeypatch.setattr(integrations, "_session_factory", refuse)


@pytest.fixture(autouse=True)
def no_usage_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same for the AI usage record (app/ai_usage.py)."""

    def refuse() -> None:
        raise RuntimeError("this test has no database for AI usage")

    monkeypatch.setattr(ai_usage, "_session_factory", refuse)


@pytest.fixture(autouse=True)
def fresh_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rate limits' counters are module-global, so they would outlive a test."""
    monkeypatch.setattr(ratelimit_store, "_store", ratelimit_store.MemoryStore())


def fake_redis_store(server: FakeServer | None = None) -> ratelimit_store.RedisStore:
    """A RedisStore on fakeredis, which runs the Lua scripts for real."""
    client = FakeAsyncRedis(server=server or FakeServer(), decode_responses=True)
    return ratelimit_store.RedisStore(client)


@pytest.fixture(params=["memory", "redis"])
def throttle_store(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> ratelimit_store.Store:
    """The store in use, once per implementation."""
    store: ratelimit_store.Store = (
        ratelimit_store.MemoryStore() if request.param == "memory" else fake_redis_store()
    )
    monkeypatch.setattr(ratelimit_store, "_store", store)
    return store


@pytest.fixture
def later(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    """Move the store's clock forward. It does not move Redis's own TTLs."""
    offset = 0.0
    real = ratelimit_store._now

    def advance(seconds: float) -> None:
        nonlocal offset
        offset += seconds
        monkeypatch.setattr(ratelimit_store, "_now", lambda: real() + offset)

    return advance


@pytest.fixture
async def client(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    async def override_get_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    monkeypatch.setattr(integrations, "_session_factory", session_factory)
    monkeypatch.setattr(ai_usage, "_session_factory", session_factory)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
async def job_queue(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[InMemoryConnector]:
    """The job queue, in memory: what the API defers lands in `.jobs` and stays
    there until a test runs it with `run_jobs`.

    Autouse, so no test reaches for procrastinate's real tables — the scratch
    database has none, its schema comes from the models.
    """
    # At start-up a worker defers the periodic slot that has just passed. Not
    # here: a housekeeping job turning up in some tests' queues and not in
    # others would make every count of jobs a matter of timing.
    monkeypatch.setitem(jobs_app.periodic_defaults, "max_delay", 0)
    connector = InMemoryConnector()
    # Opened, as the API's lifespan does: the connector notes the loop it
    # belongs to, which deferring after a worker has run relies on.
    with jobs_app.replace_connector(connector):
        async with jobs_app.open_async():
            yield connector


@pytest.fixture
def run_jobs(
    monkeypatch: pytest.MonkeyPatch, session_factory: async_sessionmaker[AsyncSession]
) -> Callable[[], Awaitable[None]]:
    """Run whatever is queued and due, the way the worker would — once, against
    this test's database. A job that failed and waits for its retry is left."""
    monkeypatch.setattr(mail_jobs, "_session_factory", session_factory)
    monkeypatch.setattr(briefing_jobs, "_session_factory", session_factory)
    monkeypatch.setattr(lead_jobs, "_session_factory", session_factory)
    monkeypatch.setattr(paperless_jobs, "_session_factory", session_factory)
    monkeypatch.setattr(card_jobs, "_session_factory", session_factory)
    monkeypatch.setattr(research_jobs, "_session_factory", session_factory)
    monkeypatch.setattr(mail_ai_jobs, "_session_factory", session_factory)
    monkeypatch.setattr(integrations, "_session_factory", session_factory)
    monkeypatch.setattr(ai_usage, "_session_factory", session_factory)

    async def run() -> None:
        await jobs_app.run_worker_async(wait=False, install_signal_handlers=False)

    return run


class Outbox:
    """A MailSender that keeps what it is given.

    `fail` makes it refuse the way Brevo refuses a bad key — for good.
    `unreachable` makes it fail the way a network error does — for now.
    """

    def __init__(self) -> None:
        self.sent: list[Mail] = []
        self.fail = False
        self.unreachable = False

    async def send(self, mail: Mail) -> None:
        if self.unreachable:
            raise TransientMailError("could not reach Brevo: ConnectTimeout")
        if self.fail:
            raise PermanentMailError("Brevo refused the mail: HTTP 401 unauthorized")
        self.sent.append(mail)


@pytest.fixture
def outbox(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> Outbox:
    """Mail lands here instead of at Brevo.

    For the API and the worker alike: the API has to find mail configured
    before it queues anything, and the worker (`run_jobs`) does the sending.
    """
    box = Outbox()
    app.dependency_overrides[get_mail_sender] = lambda: box
    monkeypatch.setattr(mail_jobs, "get_mail_sender", lambda: box)
    monkeypatch.setattr(briefing_jobs, "get_mail_sender", lambda: box)
    return box


@dataclass
class Account:
    """One signed-in user: the id its rows carry, plus ready-made auth headers."""

    id: uuid.UUID
    email: str
    password: str
    headers: dict[str, str]
    refresh_token: str


async def _create_account(
    session_factory: async_sessionmaker[AsyncSession], email: str, *, is_superuser: bool = False
) -> Account:
    user = User(
        id=uuid.uuid4(),
        email=email,
        hashed_password=_PASSWORD_HASH,
        is_active=True,
        is_superuser=is_superuser,
        is_verified=True,
    )
    async with session_factory() as session:
        session.add(user)
        await session.commit()
        # Opening the session directly keeps the password hash out of the hot
        # path; the login endpoint itself is covered in test_auth.py.
        tokens = await open_session(session, user.id)
    return Account(
        id=user.id,
        email=email,
        password=TEST_PASSWORD,
        headers={"Authorization": f"Bearer {tokens.access_token}"},
        refresh_token=tokens.refresh_token,
    )


@pytest.fixture
async def alice(session_factory: async_sessionmaker[AsyncSession]) -> Account:
    return await _create_account(session_factory, "alice@example.com")


@pytest.fixture
async def bob(session_factory: async_sessionmaker[AsyncSession]) -> Account:
    """A second tenant. Every ownership check is tested from Bob's side."""
    return await _create_account(session_factory, "bob@example.com")


@pytest.fixture
async def root(session_factory: async_sessionmaker[AsyncSession]) -> Account:
    """The installation's superuser, for the /admin routes."""
    return await _create_account(session_factory, "root@example.com", is_superuser=True)


async def create_resource(
    client: AsyncClient, account: Account, path: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """POST `payload` to `path` as `account`, asserting it was created."""
    response = await client.post(path, json=payload, headers=account.headers)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


async def erase(client: AsyncClient, account: Account, path: str) -> Response:
    """Archive the record at `path`, then DELETE it, and return the DELETE.

    The only order a delete is allowed in (#140): erasing something that was
    never archived is refused. tests/test_archive.py covers that refusal; every
    other test that needs a row gone comes through here.
    """
    archived = await client.post(f"{path}/archive", headers=account.headers)
    assert archived.status_code == 200, archived.text
    return await client.delete(path, headers=account.headers)
