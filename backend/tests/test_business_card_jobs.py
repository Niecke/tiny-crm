"""The card job's failures and the sweep of what is left over (#287)."""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from procrastinate.testing import InMemoryConnector
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import undefer

from app.ai_usage import AiCall
from app.business_cards import (
    CardImage,
    CardRead,
    CardReadError,
    CardReading,
    CardReadUsage,
    CardServiceError,
    TransientCardReadError,
)
from app.config import settings
from app.jobs import business_cards as card_jobs
from app.models import AiUsage, IntegrationOutcome
from app.models.business_card import BusinessCardScanRow
from tests.conftest import Account

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64

RunJobs = Callable[[], Awaitable[None]]
Sessions = async_sessionmaker[AsyncSession]


class FailingReader:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def read(self, images: list[CardImage], call: AiCall) -> CardRead:
        call.started()
        raise self.error


class WorkingReader:
    async def read(self, images: list[CardImage], call: AiCall) -> CardRead:
        call.started()
        call.report(1, 1)
        usage = CardReadUsage(model="m", input_tokens=1, output_tokens=1)
        return CardRead(CardReading(name="Ada"), usage)


def use_reader(monkeypatch: pytest.MonkeyPatch, reader: Any) -> None:
    @asynccontextmanager
    async def get() -> AsyncIterator[Any]:
        yield reader

    monkeypatch.setattr(card_jobs, "get_card_reader", get)


async def add_scan(
    sessions: Sessions, account: Account, *, age: timedelta = timedelta(0), status: str = "pending"
) -> uuid.UUID:
    async with sessions() as session:
        row = BusinessCardScanRow(
            user_id=account.id,
            status=status,
            front=JPEG,
            back=JPEG,
            created_at=datetime.now(UTC) - age,
        )
        session.add(row)
        await session.commit()
        return row.id


async def load(sessions: Sessions, scan_id: uuid.UUID) -> BusinessCardScanRow | None:
    async with sessions() as session:
        row: BusinessCardScanRow | None = await session.scalar(
            select(BusinessCardScanRow)
            .where(BusinessCardScanRow.id == scan_id)
            .options(undefer(BusinessCardScanRow.front), undefer(BusinessCardScanRow.back))
        )
        return row


async def assert_failed(sessions: Sessions, scan_id: uuid.UUID, error: str) -> None:
    row = await load(sessions, scan_id)
    assert row is not None
    assert (row.status, row.error, row.front, row.back) == ("failed", error, None, None)


async def read(scan_id: uuid.UUID, run_jobs: RunJobs, job_queue: InMemoryConnector) -> Any:
    await card_jobs.read_business_card.defer_async(scan_id=str(scan_id))
    await run_jobs()
    [job] = job_queue.jobs.values()
    return job


async def test_a_read_card_loses_its_photos(
    session_factory: Sessions,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    use_reader(monkeypatch, WorkingReader())
    scan_id = await add_scan(session_factory, alice)
    await read(scan_id, run_jobs, job_queue)

    row = await load(session_factory, scan_id)
    assert row is not None
    assert (row.status, row.front, row.back) == ("ready", None, None)


async def test_a_transient_error_waits_for_another_try_with_the_photos(
    session_factory: Sessions,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    use_reader(monkeypatch, FailingReader(TransientCardReadError("busy")))
    scan_id = await add_scan(session_factory, alice)
    job = await read(scan_id, run_jobs, job_queue)

    assert job["status"] == "todo"
    row = await load(session_factory, scan_id)
    assert row is not None
    assert (row.status, row.error, row.front) == ("pending", None, JPEG)


async def test_the_last_try_fails_the_scan_and_clears_the_photos(
    session_factory: Sessions,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    use_reader(monkeypatch, FailingReader(TransientCardReadError("busy")))
    scan_id = await add_scan(session_factory, alice)
    await read(scan_id, run_jobs, job_queue)

    # Three retries, each made due at once instead of after its wait.
    for _ in range(3):
        [job] = job_queue.jobs.values()
        assert job["status"] == "todo"
        job["scheduled_at"] = None
        await run_jobs()

    [job] = job_queue.jobs.values()
    assert (job["status"], job["attempts"]) == ("failed", 4)
    await assert_failed(session_factory, scan_id, "busy")


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (CardReadError("declined"), "declined"),
        (ValueError("a bug"), card_jobs.UNEXPECTED),
    ],
)
async def test_any_other_error_fails_at_once(
    session_factory: Sessions,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    error: Exception,
    shown: str,
) -> None:
    use_reader(monkeypatch, FailingReader(error))
    scan_id = await add_scan(session_factory, alice)
    job = await read(scan_id, run_jobs, job_queue)

    assert job["status"] == "failed"
    await assert_failed(session_factory, scan_id, shown)


async def test_a_worker_without_a_key_fails_the_scan(
    session_factory: Sessions,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    use_reader(monkeypatch, None)
    scan_id = await add_scan(session_factory, alice)
    job = await read(scan_id, run_jobs, job_queue)

    assert job["status"] == "failed"
    await assert_failed(session_factory, scan_id, card_jobs.NOT_CONFIGURED)


async def test_the_sweep_gives_up_unread_scans_and_deletes_old_ones(
    session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    minute = timedelta(minutes=1)
    unread = card_jobs.UNREAD_LIMIT
    keep = card_jobs.KEEP_SCANS
    waiting = await add_scan(session_factory, alice, age=unread - minute)
    pending = await add_scan(session_factory, alice, age=unread + minute)
    reading = await add_scan(session_factory, alice, age=unread + minute, status="reading")
    ready = await add_scan(session_factory, alice, age=keep - minute, status="ready")
    old = await add_scan(session_factory, alice, age=keep + minute, status="ready")

    await card_jobs.sweep_card_scans.configure(task_kwargs={"timestamp": 0}).defer_async()
    await run_jobs()

    row = await load(session_factory, waiting)
    assert row is not None
    assert (row.status, row.front) == ("pending", JPEG)
    await assert_failed(session_factory, pending, card_jobs.TOO_LATE)
    await assert_failed(session_factory, reading, card_jobs.TOO_LATE)
    row = await load(session_factory, ready)
    assert row is not None
    assert row.status == "ready"
    assert await load(session_factory, old) is None


@pytest.mark.parametrize(
    ("error", "recorded"),
    [
        (CardServiceError("The card reader refused the request.", summary="HTTP 401"), True),
        (CardReadError("The card reader declined to read these photos."), False),
    ],
)
async def test_only_a_fault_of_the_service_is_recorded(
    session_factory: Sessions,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    error: CardReadError,
    recorded: bool,
) -> None:
    use_reader(monkeypatch, FailingReader(error))
    scan_id = await add_scan(session_factory, alice)
    await read(scan_id, run_jobs, job_queue)

    async with session_factory() as session:
        row = await session.get(IntegrationOutcome, "cards")
    assert (row is not None) is recorded


async def usage(sessions: Sessions) -> list[AiUsage]:
    async with sessions() as session:
        return list(await session.scalars(select(AiUsage)))


class NamelessReader:
    async def read(self, images: list[CardImage], call: AiCall) -> CardRead:
        call.started()
        call.report(7, 3)
        usage = CardReadUsage(model="m", input_tokens=7, output_tokens=3)
        return CardRead(CardReading(), usage)


async def test_a_card_that_names_nobody_counts_as_a_failed_request(
    session_factory: Sessions,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    run_jobs: RunJobs,
) -> None:
    use_reader(monkeypatch, NamelessReader())
    scan_id = await add_scan(session_factory, alice)
    await card_jobs.read_business_card.defer_async(scan_id=str(scan_id))
    await run_jobs()

    [row] = await usage(session_factory)
    assert (row.status, row.input_tokens, row.output_tokens) == ("error", 7, 3)
    async with session_factory() as session:
        outcome = await session.scalar(
            select(IntegrationOutcome).where(IntegrationOutcome.key == "cards")
        )
    assert outcome is not None
    assert outcome.last_ok_at is not None
    assert outcome.last_failed_at is None


async def test_every_try_of_a_card_writes_its_own_row(
    session_factory: Sessions,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    run_jobs: RunJobs,
) -> None:
    use_reader(monkeypatch, FailingReader(TransientCardReadError("busy")))
    scan_id = await add_scan(session_factory, alice)
    for _ in range(3):
        await card_jobs.read_business_card.defer_async(scan_id=str(scan_id))
        await run_jobs()

    rows = await usage(session_factory)
    assert len(rows) == 3
    for row in rows:
        assert (row.user_id, row.ref_type, row.ref_id) == (alice.id, "business_card_scan", scan_id)
        assert (row.feature, row.provider, row.status) == ("business_card", "anthropic", "error")
        assert row.input_tokens is None


async def test_no_key_means_no_row(
    session_factory: Sessions,
    alice: Account,
    monkeypatch: pytest.MonkeyPatch,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    scan_id = await add_scan(session_factory, alice)

    await read(scan_id, run_jobs, job_queue)

    await assert_failed(session_factory, scan_id, card_jobs.NOT_CONFIGURED)
    assert not await usage(session_factory)
