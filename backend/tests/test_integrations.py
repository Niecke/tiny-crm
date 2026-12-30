"""GET /admin/integrations and its tests: the System page's panel (#605)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx2
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from cryptography.fernet import Fernet
from httpx2 import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import integration_overview, integrations, jobs, storage
from app.auth.users import User
from app.config import WorkerPool, settings
from app.db import get_session
from app.main import app
from app.models import (
    CompanySettings,
    Document,
    GoogleAccount,
    IntegrationOutcome,
    ResearchSettings,
    WorkerPoolReport,
)
from tests.conftest import Account

Sessions = async_sessionmaker[AsyncSession]

URL = "/admin/integrations"
ORDER = [
    "mail",
    "gmail",
    "mail_ai",
    "paperless",
    "research",
    "cards",
    "letter_pdf",
    "google",
    "briefing",
    "slack",
    "object_store",
    "worker",
]
KEYS = {
    "key",
    "state",
    "missing",
    "last_ok_at",
    "last_failed_at",
    "last_error",
    "testable",
    "detail",
    "pools",
}
POOL_KEYS = {"pool", "queues", "concurrency", "reported_at", "stale"}
ALL_QUEUES = ["mail", "default", "cards", "research"]

# Every setting the page is about, with values nothing else would contain.
CONFIGURED: dict[str, Any] = {
    "brevo_api_key": "Zq1xx-brevo-key",
    "mail_from_address": "Zq2xx@sender.example",
    "app_url": "https://Zq3xx.example.com",
    "paperless_api_url": "http://Zq6xx.paperless:8000",
    "paperless_api_token": "Zq7xx-token",
    "paperless_public_url": "https://Zq8xx.paperless.example",
    "research_encryption_key": Fernet.generate_key().decode(),
    "anthropic_api_key": "Zq9xx-anthropic",
    "google_client_id": "Wk1xx-client",
    "google_client_secret": "Wk2xx-secret",
    "google_redirect_uri": "https://Wk3xx.example.com/callback",
    "google_token_encryption_key": Fernet.generate_key().decode(),
    "slack_webhook_url": "https://Wk4xx.slack.example/hook",
    "scheduled_briefings_enabled": True,
    "mail_ai_enabled": True,
    "mail_ai_api_key": "Wk7xx-mail-ai",
}
# The settings with a default, which only must not leak.
STORE = {"s3_access_key": "Wk5xx-access", "s3_secret_key": "Wk6xx-secret"}


@pytest.fixture
def nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in CONFIGURED:
        monkeypatch.setattr(settings, name, False if name.endswith("_enabled") else None)


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {**CONFIGURED, **STORE}.items():
        monkeypatch.setattr(settings, name, value)


async def report(
    sessions: Sessions,
    pool: str = "all",
    *,
    queues: list[str] | None = None,
    missing: dict[str, list[str]] | None = None,
    age: timedelta = timedelta(),
) -> None:
    async with sessions() as session:
        session.add(
            WorkerPoolReport(
                pool=pool,
                queues=ALL_QUEUES if queues is None else queues,
                concurrency=1,
                missing=missing or {},
                reported_at=datetime.now(UTC) - age,
            )
        )
        await session.commit()


async def choose(sessions: Sessions, account: Account, **fields: Any) -> None:
    async with sessions() as session:
        user = await session.get(User, account.id)
        assert user is not None
        for name, value in fields.items():
            setattr(user, name, value)
        await session.commit()


async def read(client: AsyncClient, account: Account) -> dict[str, dict[str, Any]]:
    response = await client.get(URL, headers=account.headers)
    assert response.status_code == 200, response.text
    return {item["key"]: item for item in response.json()}


async def outcome(sessions: Sessions, key: str) -> IntegrationOutcome | None:
    async with sessions() as session:
        return await session.get(IntegrationOutcome, key)


def transport(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx2.Request], httpx2.Response]
) -> None:
    monkeypatch.setattr(integration_overview, "_test_transport", httpx2.MockTransport(handler))


# --- who may see it -------------------------------------------------------------


async def test_only_a_superuser_gets_in(client: AsyncClient, alice: Account, root: Account) -> None:
    for method, path in (("GET", URL), ("POST", f"{URL}/mail/test")):
        assert (await client.request(method, path)).status_code == 401
        assert (await client.request(method, path, headers=alice.headers)).status_code == 403
    assert (await client.get(URL, headers=root.headers)).status_code == 200


# --- the overview ---------------------------------------------------------------


async def test_every_integration_is_listed_in_order_with_pinned_fields(
    client: AsyncClient, root: Account, session_factory: Sessions
) -> None:
    await report(session_factory)

    body = (await client.get(URL, headers=root.headers)).json()

    assert [item["key"] for item in body] == ORDER
    assert all(set(item) == KEYS for item in body)
    assert set(body[-1]["pools"][0]) == POOL_KEYS


async def test_with_nothing_set_each_one_names_what_is_missing(
    client: AsyncClient, root: Account, session_factory: Sessions, nothing: None
) -> None:
    await report(session_factory, missing=integrations.worker_missing())

    body = await read(client, root)

    def names(key: str) -> list[tuple[str, str]]:
        return [(m["name"], m["where"]) for m in body[key]["missing"]]

    mail = [("BREVO_API_KEY", "both"), ("MAIL_FROM_ADDRESS", "both"), ("APP_URL", "both")]
    assert names("mail") == mail
    assert [n for n, _ in names("gmail")] == settings.missing_google_settings()
    assert [n for n, _ in names("paperless")] == [
        "PAPERLESS_API_URL",
        "PAPERLESS_API_TOKEN",
        "PAPERLESS_PUBLIC_URL",
    ]
    assert names("research") == [("RESEARCH_ENCRYPTION_KEY", "both")]
    assert names("mail_ai") == [("MAIL_AI_ENABLED", "worker"), ("MAIL_AI_API_KEY", "worker")]
    assert names("cards") == [("ANTHROPIC_API_KEY", "both")]
    assert names("letter_pdf") == [("Account → Company", "app")]
    assert [n for n, _ in names("google")] == settings.missing_google_settings()
    assert names("briefing") == [("SCHEDULED_BRIEFINGS_ENABLED", "worker"), *mail]
    assert names("slack") == [("SLACK_WEBHOOK_URL", "worker")]
    assert {body[key]["state"] for key in ORDER[:10]} == {"not_set_up"}
    assert body["object_store"]["state"] == "set_up"
    assert not any(body[key]["testable"] for key in ORDER[:10])


async def test_with_everything_set_each_one_is_set_up(
    client: AsyncClient, root: Account, session_factory: Sessions, configured: None
) -> None:
    await report(session_factory, missing=integrations.worker_missing())
    async with session_factory() as session:
        session.add(
            CompanySettings(
                id=1,
                **{
                    name: "x"
                    for name in CompanySettings.__table__.columns.keys()
                    if name not in ("id", "created_at", "updated_at", "version")
                },
            )
        )
        await session.commit()

    body = await read(client, root)

    assert {key: item["state"] for key, item in body.items()} == dict.fromkeys(ORDER, "set_up")
    assert [key for key, item in body.items() if item["testable"]] == [
        "mail",
        "paperless",
        "cards",
        "object_store",
    ]
    assert body["google"]["detail"] == "No account connected"
    assert body["gmail"]["detail"] == "No account reads mail"
    assert body["research"]["detail"] == "No account connected"


async def test_a_setting_only_the_worker_lacks_says_so(
    client: AsyncClient, root: Account, session_factory: Sessions, configured: None
) -> None:
    await report(session_factory, missing={"mail": ["BREVO_API_KEY"]})

    body = await read(client, root)

    assert body["mail"]["missing"] == [{"name": "BREVO_API_KEY", "where": "worker"}]
    assert body["mail"]["state"] == "not_set_up"


async def test_without_a_report_the_workers_side_is_unknown(
    client: AsyncClient, root: Account, configured: None
) -> None:
    body = await read(client, root)

    for key in ("mail", "mail_ai", "paperless", "research", "cards", "briefing", "slack"):
        assert body[key]["state"] == "unknown", key
    assert body["gmail"]["state"] == "set_up"
    assert body["worker"]["state"] == "not_set_up"


async def test_the_newest_report_counts(
    client: AsyncClient, root: Account, session_factory: Sessions, configured: None
) -> None:
    await report(session_factory, "old", missing={"cards": ["ANTHROPIC_API_KEY"]}, age=timedelta(1))
    await report(session_factory, "new")

    assert (await read(client, root))["cards"]["state"] == "set_up"


OTHER_QUEUES = [q for q in ALL_QUEUES if q != jobs.CARDS_QUEUE]


async def test_a_pool_of_other_queues_does_not_speak_for_an_integration(
    client: AsyncClient, root: Account, session_factory: Sessions, configured: None
) -> None:
    await report(session_factory, "cards", queues=[jobs.CARDS_QUEUE], age=timedelta(1))
    await report(
        session_factory,
        "rest",
        queues=OTHER_QUEUES,
        missing={"cards": ["ANTHROPIC_API_KEY"]},
    )

    assert (await read(client, root))["cards"]["state"] == "set_up"


async def test_an_older_report_of_the_serving_pool_still_counts(
    client: AsyncClient, root: Account, session_factory: Sessions, configured: None
) -> None:
    await report(
        session_factory,
        "mail",
        queues=[jobs.MAIL_QUEUE],
        missing={"mail": ["BREVO_API_KEY"]},
        age=timedelta(1),
    )
    await report(session_factory, "cards", queues=[jobs.CARDS_QUEUE])

    mail = (await read(client, root))["mail"]

    assert mail["state"] == "not_set_up"
    assert mail["missing"] == [{"name": "BREVO_API_KEY", "where": "worker"}]


async def test_with_no_pool_serving_the_queue_the_newest_report_counts(
    client: AsyncClient, root: Account, session_factory: Sessions, configured: None
) -> None:
    await report(session_factory, "old", queues=OTHER_QUEUES, age=timedelta(1))
    await report(
        session_factory,
        "new",
        queues=OTHER_QUEUES,
        missing={"cards": ["ANTHROPIC_API_KEY"]},
    )

    assert (await read(client, root))["cards"]["state"] == "not_set_up"


async def test_a_failure_shows_until_the_next_success(
    client: AsyncClient, root: Account, session_factory: Sessions, configured: None
) -> None:
    await report(session_factory)

    await integrations.record_ok("paperless")
    await integrations.record_failure("paperless", "Paperless refused the token (401)")
    failed = (await read(client, root))["paperless"]
    assert failed["state"] == "failing"
    assert failed["last_error"] == "Paperless refused the token (401)"
    assert failed["last_failed_at"] is not None

    # Within the minute of the first success, and still written.
    await integrations.record_ok("paperless")
    fixed = (await read(client, root))["paperless"]
    assert (fixed["state"], fixed["last_error"], fixed["last_failed_at"]) == ("set_up", None, None)


async def test_a_success_is_not_written_twice_a_minute(
    client: AsyncClient, session_factory: Sessions
) -> None:
    await integrations.record_ok("mail")
    first = await outcome(session_factory, "mail")
    await integrations.record_ok("mail")
    second = await outcome(session_factory, "mail")

    assert first is not None and second is not None
    assert first.last_ok_at == second.last_ok_at


async def test_the_briefing_fails_when_one_of_its_deliveries_does(
    client: AsyncClient, root: Account, session_factory: Sessions, configured: None
) -> None:
    await report(session_factory)
    await choose(session_factory, root, briefing_channel="both", briefing_enabled=True)
    await integrations.record_failure("briefing_slack", "could not reach Slack")
    await integrations.record_ok("briefing_mail", "weekly_digest")

    item = (await read(client, root))["briefing"]

    assert (item["state"], item["last_error"]) == ("failing", "could not reach Slack")


@pytest.mark.parametrize(
    ("key", "choices"),
    [
        ("briefing_mail", {"briefing_channel": "slack"}),
        ("briefing_slack", {"briefing_channel": "email"}),
        ("weekly_digest", {"weekly_digest_enabled": False}),
    ],
)
async def test_a_delivery_nobody_uses_no_longer_fails_the_briefing(
    client: AsyncClient,
    root: Account,
    session_factory: Sessions,
    configured: None,
    key: str,
    choices: dict[str, Any],
) -> None:
    await report(session_factory)
    await choose(
        session_factory,
        root,
        **{"briefing_channel": "both", "briefing_enabled": True, "weekly_digest_enabled": True},
    )
    await integrations.record_failure(key, "it broke")
    assert (await read(client, root))["briefing"]["state"] == "failing"

    await choose(session_factory, root, **choices)

    assert (await read(client, root))["briefing"]["state"] == "set_up"


async def test_slack_fails_only_while_somebody_posts_there(
    client: AsyncClient, root: Account, session_factory: Sessions, configured: None
) -> None:
    await report(session_factory)
    await integrations.record_failure("slack", "could not reach Slack")
    # "Send now" posts even with the briefing switched off.
    await choose(session_factory, root, briefing_channel="slack", briefing_enabled=False)
    assert (await read(client, root))["slack"]["state"] == "failing"

    await choose(session_factory, root, briefing_channel="email")

    assert (await read(client, root))["slack"]["state"] == "set_up"


async def test_a_slack_only_briefing_needs_no_mail(
    client: AsyncClient,
    root: Account,
    session_factory: Sessions,
    configured: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "brevo_api_key", None)
    await report(session_factory, missing={"mail": ["BREVO_API_KEY"]})
    await choose(
        session_factory,
        root,
        briefing_channel="slack",
        briefing_enabled=True,
        weekly_digest_enabled=False,
    )
    assert (await read(client, root))["briefing"]["state"] == "set_up"

    await choose(session_factory, root, weekly_digest_enabled=True)

    assert (await read(client, root))["briefing"]["state"] == "not_set_up"


async def test_google_and_research_count_accounts_without_naming_them(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    root: Account,
    session_factory: Sessions,
    configured: None,
) -> None:
    await report(session_factory)
    failed_at = datetime.now(UTC)
    async with session_factory() as session:
        for account, error in ((alice, "Google answered HTTP 500"), (bob, None)):
            session.add(
                GoogleAccount(
                    user_id=account.id,
                    email=account.email,
                    refresh_token_sealed="x",
                    label_resource_name="x",
                    last_error=error,
                    last_failed_at=failed_at if error else None,
                )
            )
            session.add(
                ResearchSettings(
                    user_id=account.id,
                    api_base_url="https://llm.example",
                    model_name="m",
                    last_error=error,
                    last_failed_at=failed_at if error else None,
                )
            )
        await session.commit()

    response = await client.get(URL, headers=root.headers)
    body = {item["key"]: item for item in response.json()}

    for key in ("google", "research"):
        assert body[key]["state"] == "failing"
        assert body[key]["detail"] == "1 of 2 accounts failing"
        assert body[key]["last_error"] == "Google answered HTTP 500"
    assert "alice@" not in response.text and "bob@" not in response.text

    # An error from before the time was kept counts all the same.
    async with session_factory() as session:
        await session.execute(update(GoogleAccount).values(last_failed_at=None))
        await session.commit()
    google = (await read(client, root))["google"]
    assert (google["state"], google["detail"]) == ("failing", "1 of 2 accounts failing")
    assert google["last_failed_at"] is None

    # A deactivated account can no longer clear its failure.
    await choose(session_factory, alice, is_active=False)
    body = await read(client, root)

    for key in ("google", "research"):
        assert (body[key]["state"], body[key]["detail"]) == ("set_up", "1 account connected")


@pytest.mark.parametrize(
    ("pools", "error"),
    [
        ([("all", ALL_QUEUES, 4)], "Pool all has stopped reporting"),
        ([("some", ["mail", "default", "cards"], 0)], "No pool serves the queue research"),
    ],
)
async def test_a_silent_pool_or_an_unserved_queue_fails_the_worker(
    client: AsyncClient,
    root: Account,
    session_factory: Sessions,
    pools: list[tuple[str, list[str], int]],
    error: str,
) -> None:
    for name, queues, minutes in pools:
        await report(session_factory, name, queues=queues, age=timedelta(minutes=minutes))

    worker = (await read(client, root))["worker"]

    assert worker["state"] == "failing"
    assert error in worker["last_error"]
    assert (worker["last_failed_at"] is None) == error.startswith("No pool")


async def test_the_worker_reports_its_pools_and_drops_old_ones(
    client: AsyncClient, session_factory: Sessions, nothing: None
) -> None:
    await report(session_factory, "renamed", age=timedelta(days=2))
    pool = WorkerPool(name="mail", queues=["mail"], concurrency=2)

    await integrations.report_pools([pool])
    await integrations.report_pools([pool])

    async with session_factory() as session:
        [row] = list(await session.scalars(select(WorkerPoolReport)))
    assert (row.pool, row.queues, row.concurrency) == ("mail", ["mail"], 2)
    assert row.missing["slack"] == ["SLACK_WEBHOOK_URL"]
    assert row.missing["briefing"] == ["SCHEDULED_BRIEFINGS_ENABLED"]


async def test_recording_into_a_broken_database_raises_nothing() -> None:
    # The autouse fixture's factory raises.
    await integrations.record_ok("mail")
    await integrations.record_failure("mail", "x")
    async with integrations.recording("mail", ValueError):
        pass
    with pytest.raises(ValueError, match="the call"):
        async with integrations.recording("mail", ValueError):
            raise ValueError("the call")


# --- the object store's calls ---------------------------------------------------


class FakeS3:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def __aenter__(self) -> FakeS3:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def put_object(self, **kwargs: Any) -> None:
        if self.error:
            raise self.error

    async def head_bucket(self, **kwargs: Any) -> None:
        if self.error:
            raise self.error

    async def get_object(self, **kwargs: Any) -> dict[str, Any]:
        if self.error:
            raise self.error

        async def body() -> AsyncIterator[bytes]:
            yield b"x"

        return {"Body": body()}


def s3(monkeypatch: pytest.MonkeyPatch, error: Exception | None = None) -> None:
    monkeypatch.setattr(storage._session, "client", lambda *args, **kwargs: FakeS3(error))


def s3_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "secret bucket detail"}}, "PutObject")


@pytest.mark.parametrize(
    ("error", "kept"),
    [
        (s3_error("AccessDenied"), "The object store answered AccessDenied"),
        (
            EndpointConnectionError(endpoint_url="http://store"),
            "The object store could not be reached (EndpointConnectionError)",
        ),
        (s3_error("NoSuchKey"), None),
        (None, None),
    ],
)
async def test_a_storage_call_is_recorded_without_the_stores_answer(
    client: AsyncClient,
    session_factory: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception | None,
    kept: str | None,
) -> None:
    s3(monkeypatch, error)

    if error:
        with pytest.raises(type(error)):
            await storage.put_object("key", b"x", "text/plain")
    else:
        await storage.put_object("key", b"x", "text/plain")

    # Refusals are kept per operation, whether the store is there is not.
    name = "object_store_write" if isinstance(error, ClientError) else "object_store"
    row = await outcome(session_factory, name)
    if kept:
        assert row is not None and row.last_error == kept
    elif error:
        assert row is None
    else:
        assert row is not None and row.last_ok_at is not None


async def test_a_refused_erase_is_recorded_without_the_key(
    client: AsyncClient, session_factory: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    s3(monkeypatch)

    with pytest.raises(storage.StorageEraseError):
        async with storage._client("erase"):
            raise storage.StorageEraseError("Could not erase 'secret-key'", "AccessDenied")

    row = await outcome(session_factory, "object_store_erase")
    assert row is not None and row.last_error == "The object store answered AccessDenied"


@pytest.mark.parametrize("key", ["object_store_write", "object_store_erase"])
async def test_a_download_or_a_test_does_not_hide_a_refused_write_or_erase(
    client: AsyncClient, root: Account, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    await integrations.record_failure(key, "The object store answered AccessDenied")
    s3(monkeypatch)

    assert [chunk async for chunk in storage.get_object_stream("key")] == [b"x"]
    await run(client, root, "object_store")

    item = (await read(client, root))["object_store"]
    assert (item["state"], item["last_error"]) == (
        "failing",
        "The object store answered AccessDenied",
    )
    assert item["last_ok_at"] is not None


async def test_a_good_test_does_not_clear_a_refused_read(
    client: AsyncClient, root: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    await integrations.record_failure("object_store_read", "The object store answered 403")
    s3(monkeypatch)

    await run(client, root, "object_store")

    # HEAD on the bucket does not prove the right to read an object.
    assert (await read(client, root))["object_store"]["state"] == "failing"

    assert [chunk async for chunk in storage.get_object_stream("key")] == [b"x"]

    assert (await read(client, root))["object_store"]["state"] == "set_up"


@pytest.mark.parametrize(
    "code", ["InvalidAccessKeyId", "SignatureDoesNotMatch", "SlowDown", "InternalError", "503"]
)
@pytest.mark.parametrize("operation", ["read", "write", "erase"])
async def test_a_good_test_clears_a_fault_of_the_store_itself(
    client: AsyncClient,
    root: Account,
    monkeypatch: pytest.MonkeyPatch,
    operation: Literal["read", "write", "erase"],
    code: str,
) -> None:
    error = s3_error(code)
    if code == "503":
        error.response["ResponseMetadata"] = {"HTTPStatusCode": 503}  # type: ignore[typeddict-item]
    s3(monkeypatch)
    with pytest.raises(ClientError):
        async with storage._client(operation):
            raise error
    assert (await read(client, root))["object_store"]["state"] == "failing"

    await run(client, root, "object_store")

    assert (await read(client, root))["object_store"]["state"] == "set_up"


@pytest.mark.parametrize(("versions", "state"), [([], "failing"), (["v1"], "set_up")])
async def test_only_an_erase_that_deletes_clears_a_refused_erase(
    client: AsyncClient,
    root: Account,
    monkeypatch: pytest.MonkeyPatch,
    versions: list[str],
    state: str,
) -> None:
    await integrations.record_failure("object_store_erase", "The object store answered 403")

    class Pages:
        async def paginate(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
            yield {"Versions": [{"Key": "key", "VersionId": v} for v in versions]}

    class Store(FakeS3):
        def get_paginator(self, name: str) -> Pages:
            return Pages()

        async def delete_objects(self, **kwargs: Any) -> dict[str, Any]:
            return {}

    monkeypatch.setattr(storage._session, "client", lambda *args, **kwargs: Store(None))

    await storage.delete_object_all_versions("key")

    assert (await read(client, root))["object_store"]["state"] == state


async def test_downloads_that_fill_the_request_pool_still_record(
    client: AsyncClient,
    root: Account,
    database_url: str,
    session_factory: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each request keeps its connection until its body is sent, and records
    # before that: from the same pool, two such requests would block each other.
    engine = create_async_engine(database_url, pool_size=2, max_overflow=0, pool_timeout=2)
    requests = async_sessionmaker(engine, expire_on_commit=False)

    async def request_session() -> AsyncIterator[AsyncSession]:
        async with requests() as session:
            yield session

    app.dependency_overrides[get_session] = request_session
    outcomes = integrations.new_session_factory(database_url)
    monkeypatch.setattr(integrations, "_session_factory", outcomes)
    async with session_factory() as session:
        document = Document(
            user_id=root.id, title="d", tags=[], format="pdf", size=1, storage_key="key"
        )
        session.add(document)
        await session.commit()
    s3(monkeypatch)

    try:
        responses = await asyncio.gather(
            *[
                client.get(f"/documents/{document.id}/content", headers=root.headers)
                for _ in range(6)
            ],
        )
        assert [r.status_code for r in responses] == [200] * 6
        row = await outcome(session_factory, "object_store_read")
        assert row is not None and row.last_ok_at is not None
    finally:
        await engine.dispose()
        await outcomes.kw["bind"].dispose()


async def test_a_failure_keeps_the_time_of_the_last_success(
    client: AsyncClient, root: Account, configured: None
) -> None:
    await integrations.record_ok("object_store_read")
    handled = (await read(client, root))["object_store"]["last_ok_at"]

    await integrations.record_failure("object_store_read", "A file could not be read (ValueError)")

    item = (await read(client, root))["object_store"]
    assert (item["state"], item["last_ok_at"]) == ("failing", handled)
    assert handled is not None


# --- the tests ------------------------------------------------------------------


async def run(client: AsyncClient, root: Account, key: str) -> dict[str, Any]:
    response = await client.post(f"{URL}/{key}/test", headers=root.headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def senders(active: bool) -> Callable[[httpx2.Request], httpx2.Response]:
    address = CONFIGURED["mail_from_address"].upper()

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert (request.method, str(request.url)) == ("GET", "https://api.brevo.com/v3/senders")
        return httpx2.Response(200, json={"senders": [{"email": address, "active": active}]})

    return handler


def timeout(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectTimeout("slow")


def paperless_ok(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200 if request.method == "GET" else 400, json={})


def paperless_no_tag_rights(request: httpx2.Request) -> httpx2.Response:
    if request.url.path == "/api/tags/" and request.method == "POST":
        return httpx2.Response(403)
    if request.url.path == "/api/tasks/":
        return httpx2.Response(403)
    return paperless_ok(request)


def model(request: httpx2.Request) -> httpx2.Response:
    assert request.method == "GET" and request.url.path.startswith("/v1/models/")
    return httpx2.Response(
        200,
        json={
            "type": "model",
            "id": "m",
            "display_name": "M",
            "created_at": "2026-01-01T00:00:00Z",
        },
    )


def refused(request: httpx2.Request) -> httpx2.Response:
    body = {"code": "unauthorized", "message": "Zq1xx-brevo-key", "error": {"type": "x"}}
    return httpx2.Response(401, json=body)


@pytest.mark.parametrize(
    ("key", "handler", "error"),
    [
        ("mail", senders(True), None),
        ("mail", senders(False), "The sender in MAIL_FROM_ADDRESS is not active in Brevo"),
        ("mail", refused, "Brevo answered HTTP 401 unauthorized"),
        ("mail", timeout, "Could not reach Brevo: ConnectTimeout"),
        ("paperless", paperless_ok, None),
        (
            "paperless",
            paperless_no_tag_rights,
            "Paperless: no permission to view PaperlessTask, no permission to add Tag",
        ),
        ("paperless", refused, "Paperless refused the token (401)"),
        ("paperless", timeout, "Could not reach Paperless: ConnectTimeout"),
        ("cards", model, None),
        ("cards", refused, "Anthropic refused the API key (HTTP 401)"),
        ("cards", timeout, "Could not reach Anthropic: APITimeoutError"),
    ],
)
async def test_a_test_answers_and_is_recorded(
    client: AsyncClient,
    root: Account,
    session_factory: Sessions,
    configured: None,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    handler: Callable[[httpx2.Request], httpx2.Response],
    error: str | None,
) -> None:
    transport(monkeypatch, handler)

    assert await run(client, root, key) == {"ok": error is None, "error": error}

    row = await outcome(session_factory, key)
    assert row is not None
    assert row.last_error == error
    assert (row.last_ok_at is None) == (error is not None)


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (None, None),
        (s3_error("403"), "The object store answered 403"),
        (s3_error("404"), "The object store answered 404"),
        (
            EndpointConnectionError(endpoint_url="http://store"),
            "The object store could not be reached (EndpointConnectionError)",
        ),
    ],
)
async def test_the_object_store_test(
    client: AsyncClient,
    root: Account,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception | None,
    error: str | None,
) -> None:
    s3(monkeypatch, failure)

    assert await run(client, root, "object_store") == {"ok": error is None, "error": error}


async def test_a_test_that_hangs_is_given_up(
    client: AsyncClient, root: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hang() -> None:
        await asyncio.sleep(5)

    monkeypatch.setattr(integration_overview, "TEST_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setitem(integration_overview.CHECKS, "object_store", hang)

    body = await run(client, root, "object_store")

    assert body == {"ok": False, "error": "No answer within 0.01 seconds"}


async def test_a_good_test_clears_a_failure(
    client: AsyncClient, root: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    await integrations.record_failure("object_store", "The object store answered 500")
    s3(monkeypatch)

    await run(client, root, "object_store")

    assert (await read(client, root))["object_store"]["state"] == "set_up"


async def test_what_cannot_be_tested(
    client: AsyncClient, root: Account, nothing: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("slack", "research", "nonsense"):
        assert (await client.post(f"{URL}/{key}/test", headers=root.headers)).status_code == 404
    for key in ("mail", "paperless", "cards"):
        response = await client.post(f"{URL}/{key}/test", headers=root.headers)
        assert (response.status_code, response.json()["detail"]) == (409, "NOT_SET_UP")


async def test_a_second_test_within_a_minute_is_too_soon(
    client: AsyncClient, root: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    s3(monkeypatch)
    await run(client, root, "object_store")

    again = await client.post(f"{URL}/object_store/test", headers=root.headers)

    assert (again.status_code, again.json()["detail"]) == (429, "TEST_TOO_SOON")
    assert int(again.headers["Retry-After"]) > 0


# --- no secrets -----------------------------------------------------------------


async def test_no_setting_or_part_of_one_is_in_a_response(
    client: AsyncClient,
    root: Account,
    session_factory: Sessions,
    configured: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await report(session_factory, missing={"slack": ["SLACK_WEBHOOK_URL"]})
    transport(monkeypatch, refused)
    s3(monkeypatch, s3_error("AccessDenied"))
    responses = [
        (await client.post(f"{URL}/{key}/test", headers=root.headers)).text
        for key in ("mail", "paperless", "cards", "object_store")
    ]
    responses.append((await client.get(URL, headers=root.headers)).text)

    secrets = [v for v in (*CONFIGURED.values(), *STORE.values()) if isinstance(v, str)]
    secrets.append(settings.business_card_model)
    for text in responses:
        for value in secrets:
            # The Fernet keys start at random; six characters are still unique.
            host = value.removeprefix("https://").removeprefix("http://")
            assert value not in text and host[:6] not in text, value[:2]
