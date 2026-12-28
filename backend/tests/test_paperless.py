"""Handing a document over to Paperless-ngx (#481): the endpoints and the two
worker jobs, with Paperless and the object store faked."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, BinaryIO
from uuid import UUID

import httpx2
import pytest
from httpx2 import AsyncClient, Response
from procrastinate.exceptions import ConnectorException
from procrastinate.testing import InMemoryConnector
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.jobs import paperless as jobs
from app.models import IntegrationOutcome
from app.models.paperless import PaperlessHandover
from app.paperless_client import (
    HttpPaperlessClient,
    PaperlessTask,
    PermanentPaperlessError,
    TransientPaperlessError,
    UncertainUploadError,
)
from app.routers import documents
from tests.conftest import Account, create_resource, erase

RunJobs = Callable[[], Awaitable[None]]
Sessions = async_sessionmaker[AsyncSession]

CONTENT = b"hello paperless\n"
# SHA-256 of CONTENT, what Paperless 3.5.1 `compute_checksum` stores. A literal,
# so that another hash in the job fails the tests.
CHECKSUM = "76aed4dd5c06db3d7af4c36cafb6cf9e9237c16cfc75799634883f6eecb0ad8f"


@dataclass
class FakePaperless:
    """What the job sees of Paperless. `errors` maps a method to what it raises."""

    existing: dict[str, int] = field(default_factory=dict)
    uploads: list[dict[str, Any]] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    correspondents: list[str] = field(default_factory=list)
    errors: dict[str, BaseException] = field(default_factory=dict)
    outcome: PaperlessTask | None = field(default_factory=lambda: PaperlessTask("success", 77))
    on_upload: Callable[[], Awaitable[None]] | None = None

    def _fail(self, method: str) -> None:
        if method in self.errors:
            raise self.errors[method]

    async def find_by_checksum(self, sha256: str) -> int | None:
        self._fail("find_by_checksum")
        return self.existing.get(sha256)

    async def ensure_tag(self, name: str) -> int:
        self.tags.append(name)
        return 3

    async def ensure_correspondent(self, name: str) -> int:
        self.correspondents.append(name)
        return 5

    async def upload(self, **fields: Any) -> str:
        if self.on_upload:
            await self.on_upload()
        self._fail("upload")
        self.uploads.append(fields)
        return "task-1"

    async def task(self, task_id: str) -> PaperlessTask | None:
        self._fail("task")
        return self.outcome


@pytest.fixture
def paperless(monkeypatch: pytest.MonkeyPatch) -> FakePaperless:
    """Paperless configured, and faked where the worker would talk to it."""
    monkeypatch.setattr(settings, "paperless_api_url", "http://paperless.test:8000")
    monkeypatch.setattr(settings, "paperless_api_token", "token")
    monkeypatch.setattr(settings, "paperless_public_url", "https://paperless.example.com/")
    fake = FakePaperless()
    monkeypatch.setattr(jobs, "get_paperless_client", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    files: dict[str, bytes] = {}

    async def put_object_stream(key: str, fileobj: BinaryIO, content_type: str) -> None:
        fileobj.seek(0)
        files[key] = fileobj.read()

    async def get_object_stream(key: str) -> AsyncIterator[bytes]:
        yield files[key]

    async def delete_object_all_versions(key: str) -> None:
        files.pop(key, None)

    monkeypatch.setattr(documents, "put_object_stream", put_object_stream)
    monkeypatch.setattr(documents, "delete_object_all_versions", delete_object_all_versions)
    monkeypatch.setattr(jobs, "get_object_stream", get_object_stream)
    return files


async def _document(
    client: AsyncClient,
    account: Account,
    *,
    title: str = "Contract",
    organizations: tuple[str, ...] = (),
) -> dict[str, Any]:
    ids = [
        (await create_resource(client, account, "/organizations/", {"name": name}))["id"]
        for name in organizations
    ]
    response = await client.post(
        "/documents/",
        data={"title": title, "organization_ids": str(ids).replace("'", '"')},
        files={"file": ("notes.txt", CONTENT, "text/plain")},
        headers=account.headers,
    )
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


async def _send(client: AsyncClient, account: Account, document: dict[str, Any]) -> Response:
    return await client.post(f"/documents/{document['id']}/paperless", headers=account.headers)


async def _read(client: AsyncClient, account: Account, document: dict[str, Any]) -> dict[str, Any]:
    response = await client.get(f"/documents/{document['id']}", headers=account.headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def _handover(
    client: AsyncClient, account: Account, document: dict[str, Any]
) -> dict[str, Any]:
    handover: dict[str, Any] = (await _read(client, account, document))["paperless"]
    return handover


async def _force(sessions: Sessions, document: dict[str, Any], **values: Any) -> None:
    async with sessions() as session:
        await session.execute(
            update(PaperlessHandover)
            .where(PaperlessHandover.document_id == UUID(document["id"]))
            .values(**values)
        )
        await session.commit()


def _jobs(queue: InMemoryConnector, task: str) -> list[dict[str, Any]]:
    return [job for job in queue.jobs.values() if job["task_name"] == task]


async def _retry_until_done(queue: InMemoryConnector, run_jobs: RunJobs) -> None:
    """Run every retry at once instead of after its wait."""
    await run_jobs()
    while waiting := [job for job in queue.jobs.values() if job["status"] == "todo"]:
        for job in waiting:
            job["scheduled_at"] = None
        await run_jobs()


async def test_the_status_says_whether_paperless_is_set_up(
    client: AsyncClient, alice: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    status = await client.get("/paperless/status", headers=alice.headers)
    assert status.json() == {"configured": False}

    monkeypatch.setattr(settings, "paperless_api_url", "http://paperless.test:8000")
    monkeypatch.setattr(settings, "paperless_api_token", "token")
    status = await client.get("/paperless/status", headers=alice.headers)
    assert status.json() == {"configured": False}

    monkeypatch.setattr(settings, "paperless_public_url", "https://paperless.example.com")
    status = await client.get("/paperless/status", headers=alice.headers)
    assert status.json() == {"configured": True}

    assert (await client.get("/paperless/status")).status_code == 401


async def test_without_the_settings_sending_is_a_503_that_names_them(
    client: AsyncClient, alice: Account, job_queue: InMemoryConnector
) -> None:
    document = await _document(client, alice)

    response = await _send(client, alice, document)

    assert response.status_code == 503
    for name in ("PAPERLESS_API_URL", "PAPERLESS_API_TOKEN", "PAPERLESS_PUBLIC_URL"):
        assert name in response.json()["detail"]
    assert not job_queue.jobs
    assert (await _read(client, alice, document))["paperless"] is None


async def test_a_document_is_queued_uploaded_and_linked(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    document = await _document(client, alice, organizations=("Acme",))

    response = await _send(client, alice, document)

    assert response.status_code == 202, response.text
    assert response.json()["paperless"] == {
        "status": "queued",
        "error": None,
        "outdated": False,
        "sent_at": None,
        "url": None,
    }
    [job] = _jobs(job_queue, "send_to_paperless")
    assert job["args"] == {"document_id": document["id"]}
    assert not paperless.uploads

    await run_jobs()

    [upload] = paperless.uploads
    assert upload["content"] == CONTENT
    assert upload["filename"] == "Contract.txt"
    assert upload["content_type"] == "text/plain"
    assert upload["title"] == "Contract"
    assert upload["created"] == datetime.fromisoformat(document["created_at"]).astimezone(
        upload["created"].tzinfo
    )
    assert upload["tags"] == [3]
    assert upload["correspondent"] == 5
    assert paperless.tags == ["tinycrm"]
    assert paperless.correspondents == ["Acme"]

    handover = await _handover(client, alice, document)
    assert handover["status"] == "done"
    assert handover["url"] == "https://paperless.example.com/documents/77"
    assert handover["sent_at"] is not None


@pytest.mark.parametrize("organizations", [(), ("Acme", "Globex")])
async def test_no_correspondent_unless_exactly_one_organization_is_linked(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    organizations: tuple[str, ...],
) -> None:
    document = await _document(client, alice, organizations=organizations)

    await _send(client, alice, document)
    await run_jobs()

    [upload] = paperless.uploads
    assert upload["correspondent"] is None
    assert not paperless.correspondents


async def test_sending_twice_uploads_once(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    document = await _document(client, alice)

    await _send(client, alice, document)
    assert (await _send(client, alice, document)).status_code == 202
    assert len(_jobs(job_queue, "send_to_paperless")) == 1
    await run_jobs()
    again = await _send(client, alice, document)
    await run_jobs()

    assert again.json()["paperless"]["status"] == "done"
    assert len(paperless.uploads) == 1
    assert len(_jobs(job_queue, "send_to_paperless")) == 1


async def test_a_file_paperless_already_holds_is_linked_not_uploaded(
    client: AsyncClient, alice: Account, paperless: FakePaperless, run_jobs: RunJobs
) -> None:
    paperless.existing[CHECKSUM] = 12
    document = await _document(client, alice)

    await _send(client, alice, document)
    await run_jobs()

    handover = await _handover(client, alice, document)
    assert handover["status"] == "done"
    assert handover["url"] == "https://paperless.example.com/documents/12"
    assert not paperless.uploads


def _use_http_client(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx2.Request], httpx2.Response]
) -> None:
    """The real client in the worker, with only the network faked."""
    real = HttpPaperlessClient(
        "http://paperless.test:8000",
        "token",
        "https://paperless.example.com",
        transport=httpx2.MockTransport(handler),
    )
    monkeypatch.setattr(jobs, "get_paperless_client", lambda: real)


async def test_the_duplicate_check_asks_paperless_for_the_sha256(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, request.url.path))
        found = request.url.params.get("checksum__iexact") == CHECKSUM
        results = [{"id": 12, "title": "Contract"}] if found else []
        return httpx2.Response(
            200,
            json={"count": len(results), "next": None, "previous": None, "results": results},
        )

    _use_http_client(monkeypatch, handler)
    document = await _document(client, alice)

    await _send(client, alice, document)
    await run_jobs()

    handover = await _handover(client, alice, document)
    assert handover["status"] == "done"
    assert handover["url"] == "https://paperless.example.com/documents/12"
    # Nothing but the check: no tag, no upload.
    assert seen == [("GET", "/api/documents/")]


async def test_a_missing_permission_is_shown_and_not_retried(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    monkeypatch: pytest.MonkeyPatch,
    session_factory: Sessions,
) -> None:
    _use_http_client(monkeypatch, lambda r: httpx2.Response(403, json={"detail": "no"}))
    document = await _document(client, alice)

    await _send(client, alice, document)
    await run_jobs()

    outcome = await _outcome(session_factory)
    assert outcome is not None and outcome.last_error is not None
    assert "(403)" in outcome.last_error
    handover = await _handover(client, alice, document)
    assert handover["status"] == "failed"
    assert handover["error"] == (
        "The Paperless user lacks a permission for the duplicate check (403): "
        "see deploy/README.md, Turning on Paperless"
    )
    assert not [job for job in job_queue.jobs.values() if job["status"] == "todo"]


async def test_a_redelivery_around_the_post_does_not_upload_again(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    session_factory: Sessions,
) -> None:
    document = await _document(client, alice)
    await _send(client, alice, document)
    await _force(session_factory, document, status="uploading")

    await run_jobs()

    handover = await _handover(client, alice, document)
    assert handover["status"] == "failed"
    assert handover["error"] == jobs.INTERRUPTED
    assert not paperless.uploads


async def test_a_redelivery_after_the_post_only_checks(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    session_factory: Sessions,
) -> None:
    document = await _document(client, alice)
    await _send(client, alice, document)
    await _force(session_factory, document, status="processing", task_id="task-1")

    await run_jobs()

    assert (await _handover(client, alice, document))["status"] == "done"
    assert not paperless.uploads


async def test_sending_a_processing_document_queues_the_check_again(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    session_factory: Sessions,
) -> None:
    document = await _document(client, alice)
    await _send(client, alice, document)
    await _force(session_factory, document, status="processing", task_id="task-1")
    job_queue.jobs.clear()

    response = await _send(client, alice, document)

    assert response.json()["paperless"]["status"] == "processing"
    assert [job["task_name"] for job in job_queue.jobs.values()] == ["check_paperless_task"]


@pytest.mark.parametrize(
    "outcome",
    [
        PaperlessTask("failure", None),
        PaperlessTask("revoked", None),
        PaperlessTask("success", None),
    ],
)
async def test_a_file_paperless_cannot_consume_is_failed(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    outcome: PaperlessTask,
) -> None:
    paperless.outcome = outcome
    document = await _document(client, alice)

    await _send(client, alice, document)
    await run_jobs()

    handover = await _handover(client, alice, document)
    assert handover["status"] == "failed"
    assert "could not process" in handover["error"]


@pytest.mark.parametrize("outcome", [None, PaperlessTask("started", None)])
async def test_the_check_waits_for_paperless_and_gives_up_in_the_end(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    outcome: PaperlessTask | None,
) -> None:
    paperless.outcome = outcome
    document = await _document(client, alice)
    await _send(client, alice, document)

    await run_jobs()
    assert (await _handover(client, alice, document))["status"] == "processing"

    await _retry_until_done(job_queue, run_jobs)

    handover = await _handover(client, alice, document)
    assert handover["status"] == "failed"
    assert "has not finished" in handover["error"]
    [check] = _jobs(job_queue, "check_paperless_task")
    assert check["status"] == "failed"
    assert check["attempts"] == jobs.CHECK_ATTEMPTS + 1
    assert len(paperless.uploads) == 1


async def test_an_unreachable_paperless_is_retried_then_failed(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    paperless.errors["upload"] = TransientPaperlessError("Could not reach Paperless")
    document = await _document(client, alice)
    await _send(client, alice, document)

    await run_jobs()
    assert (await _handover(client, alice, document))["status"] == "queued"

    await _retry_until_done(job_queue, run_jobs)

    handover = await _handover(client, alice, document)
    assert handover["status"] == "failed"
    assert handover["error"] == "Could not reach Paperless. Try again later."
    [job] = _jobs(job_queue, "send_to_paperless")
    assert job["status"] == "failed"
    assert job["attempts"] == jobs.SEND_ATTEMPTS + 1


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (PermanentPaperlessError("Paperless answered HTTP 403"), "Paperless answered HTTP 403"),
        (UncertainUploadError("The upload broke off"), "first checks whether the file arrived"),
        (KeyError("secret detail"), "See the System page"),
        (asyncio.CancelledError(), "interrupted"),
    ],
)
async def test_a_failure_no_retry_follows_is_recorded(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    error: BaseException,
    message: str,
) -> None:
    paperless.errors["upload"] = error
    document = await _document(client, alice)
    await _send(client, alice, document)

    await run_jobs()

    handover = await _handover(client, alice, document)
    assert handover["status"] == "failed"
    assert message in handover["error"]
    assert "secret detail" not in handover["error"]
    assert not [job for job in job_queue.jobs.values() if job["status"] == "todo"]


async def test_a_failed_handover_can_be_tried_again(
    client: AsyncClient, alice: Account, paperless: FakePaperless, run_jobs: RunJobs
) -> None:
    paperless.errors["upload"] = PermanentPaperlessError("Paperless answered HTTP 403")
    document = await _document(client, alice)
    await _send(client, alice, document)
    await run_jobs()

    del paperless.errors["upload"]
    response = await _send(client, alice, document)

    assert response.json()["paperless"]["status"] == "queued"
    assert response.json()["paperless"]["error"] is None
    await run_jobs()
    assert (await _handover(client, alice, document))["status"] == "done"
    assert len(paperless.uploads) == 1


async def test_a_worker_without_the_settings_says_so(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = await _document(client, alice)
    await _send(client, alice, document)
    monkeypatch.setattr(jobs, "get_paperless_client", lambda: None)
    monkeypatch.setattr(settings, "paperless_api_token", None)

    await run_jobs()

    handover = await _handover(client, alice, document)
    assert handover["status"] == "failed"
    assert "PAPERLESS_API_TOKEN" in handover["error"]


async def test_a_document_erased_before_the_job_runs_is_not_sent(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    document = await _document(client, alice)
    await _send(client, alice, document)
    assert (await erase(client, alice, f"/documents/{document['id']}")).status_code == 204

    await run_jobs()

    assert not paperless.uploads
    [job] = _jobs(job_queue, "send_to_paperless")
    assert job["status"] == "succeeded"


async def test_an_archived_document_cannot_be_sent(
    client: AsyncClient, alice: Account, paperless: FakePaperless, job_queue: InMemoryConnector
) -> None:
    document = await _document(client, alice)
    await client.post(f"/documents/{document['id']}/archive", headers=alice.headers)

    response = await _send(client, alice, document)

    assert response.status_code == 409
    assert not job_queue.jobs


async def test_a_handover_leaves_the_document_as_it_was(
    client: AsyncClient, alice: Account, paperless: FakePaperless, run_jobs: RunJobs
) -> None:
    document = await _document(client, alice)

    await _send(client, alice, document)
    await run_jobs()

    after = await _read(client, alice, document)
    assert after["paperless"]["status"] == "done"
    assert (after["version"], after["updated_at"]) == (
        document["version"],
        document["updated_at"],
    )
    saved = await client.patch(
        f"/documents/{document['id']}",
        json={"title": "Renamed", "version": document["version"]},
        headers=alice.headers,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["paperless"]["status"] == "done"


async def _replace(client: AsyncClient, account: Account, document: dict[str, Any]) -> None:
    response = await client.put(
        f"/documents/{document['id']}/content",
        files={"file": ("notes.txt", b"a newer version\n", "text/plain")},
        headers=account.headers,
    )
    assert response.status_code == 200, response.text


async def test_a_replaced_file_marks_the_copy_outdated(
    client: AsyncClient, alice: Account, paperless: FakePaperless, run_jobs: RunJobs
) -> None:
    document = await _document(client, alice)
    await _send(client, alice, document)
    await run_jobs()

    await _replace(client, alice, document)

    assert (await _handover(client, alice, document))["outdated"] is True


async def test_a_file_replaced_during_the_upload_is_outdated(
    client: AsyncClient, alice: Account, paperless: FakePaperless, run_jobs: RunJobs
) -> None:
    document = await _document(client, alice)
    paperless.on_upload = lambda: _replace(client, alice, document)
    await _send(client, alice, document)

    await run_jobs()

    assert (await _handover(client, alice, document))["outdated"] is True


async def test_a_file_replaced_before_the_job_reads_it_is_not_outdated(
    client: AsyncClient, alice: Account, paperless: FakePaperless, run_jobs: RunJobs
) -> None:
    document = await _document(client, alice)
    await _send(client, alice, document)
    await _replace(client, alice, document)

    await run_jobs()

    [upload] = paperless.uploads
    assert upload["content"] == b"a newer version\n"
    assert (await _handover(client, alice, document))["outdated"] is False


async def test_an_unreachable_queue_is_a_503_and_a_failed_handover(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unreachable(document_id: UUID) -> None:
        raise ConnectorException("no database")

    monkeypatch.setattr(documents, "defer_send", unreachable)
    document = await _document(client, alice)

    response = await _send(client, alice, document)

    assert response.status_code == 503
    handover = await _handover(client, alice, document)
    assert handover["status"] == "failed"
    assert "Could not queue" in handover["error"]


async def _outcome(sessions: Sessions) -> IntegrationOutcome | None:
    async with sessions() as session:
        return await session.get(IntegrationOutcome, "paperless")


async def test_asking_about_an_earlier_upload_does_not_clear_a_refused_one(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    session_factory: Sessions,
) -> None:
    earlier = await _document(client, alice)
    await _send(client, alice, earlier)
    await run_jobs()
    paperless.errors["upload"] = PermanentPaperlessError("Paperless answered HTTP 403")
    refused = await _document(client, alice)
    await _send(client, alice, refused)
    await run_jobs()

    await _force(session_factory, earlier, status="processing", task_id="task-1")
    await _send(client, alice, earlier)
    await run_jobs()

    assert (await _handover(client, alice, earlier))["status"] == "done"
    row = await _outcome(session_factory)
    assert row is not None and row.last_failed_at is not None
    assert row.last_ok_at is None or row.last_ok_at < row.last_failed_at


async def test_a_duplicate_hit_does_not_clear_a_refused_upload(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    session_factory: Sessions,
) -> None:
    paperless.errors["upload"] = PermanentPaperlessError("Paperless answered HTTP 403")
    await _send(client, alice, await _document(client, alice))
    await run_jobs()

    paperless.existing[CHECKSUM] = 41
    held = await _document(client, alice)
    await _send(client, alice, held)
    await run_jobs()

    assert (await _handover(client, alice, held))["status"] == "done"
    row = await _outcome(session_factory)
    assert row is not None and row.last_failed_at is not None
    assert row.last_ok_at is None or row.last_ok_at < row.last_failed_at


@pytest.mark.parametrize("path", ["duplicate", "poll"])
async def test_reading_from_paperless_records_no_success(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    session_factory: Sessions,
    path: str,
) -> None:
    document = await _document(client, alice)
    await _send(client, alice, document)
    if path == "duplicate":
        paperless.existing[CHECKSUM] = 41
    else:
        # As if an earlier job had posted it: this one only asks about the task.
        await _force(session_factory, document, status="processing", task_id="task-1")
    await run_jobs()

    assert (await _handover(client, alice, document))["status"] == "done"
    assert paperless.uploads == []
    assert await _outcome(session_factory) is None


async def test_an_accepted_upload_clears_a_refused_one(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    session_factory: Sessions,
) -> None:
    paperless.errors["upload"] = PermanentPaperlessError("Paperless answered HTTP 403")
    await _send(client, alice, await _document(client, alice))
    await run_jobs()

    del paperless.errors["upload"]
    await _send(client, alice, await _document(client, alice))
    await run_jobs()

    row = await _outcome(session_factory)
    assert row is not None and row.last_failed_at is not None and row.last_ok_at is not None
    assert row.last_ok_at > row.last_failed_at


async def test_a_file_paperless_does_not_take_says_nothing_about_the_setup(
    client: AsyncClient,
    alice: Account,
    paperless: FakePaperless,
    run_jobs: RunJobs,
    session_factory: Sessions,
) -> None:
    refused = PermanentPaperlessError("Paperless does not accept this file (HTTP 400)")
    refused.about_one_file = True
    paperless.errors["upload"] = refused
    document = await _document(client, alice)

    await _send(client, alice, document)
    await run_jobs()

    assert (await _handover(client, alice, document))["status"] == "failed"
    assert await _outcome(session_factory) is None
