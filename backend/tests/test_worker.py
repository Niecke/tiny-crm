"""The worker process, `python -m app.worker`: its pools, its stop, its exit code.

Against the in-memory queue. The real path — Postgres, LISTEN, the image's own
command — is ci/smoke.sh's, which pings a running worker.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from procrastinate.testing import InMemoryConnector
from pydantic import ValidationError

from app import integrations, worker
from app.config import DEFAULT_JWT_SECRET, Environment, Settings, WorkerPool, settings
from app.jobs import CARDS_QUEUE, DEFAULT_QUEUE, MAIL_QUEUE, RESEARCH_QUEUE, jobs_app, ping

MAIL_POOL = WorkerPool(name="mail", queues=[MAIL_QUEUE], concurrency=2)
DEFAULT_POOL = WorkerPool(name="default", queues=[DEFAULT_QUEUE])


async def _until(condition: Any, seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


async def test_every_pool_runs_its_queue_until_told_to_stop(
    job_queue: InMemoryConnector, tmp_path: Path
) -> None:
    alive = tmp_path / "worker-alive"
    await ping.configure(queue=MAIL_QUEUE).defer_async()
    await ping.configure(queue=DEFAULT_QUEUE).defer_async()
    stop = asyncio.Event()

    running = asyncio.create_task(
        worker.run([MAIL_POOL, DEFAULT_POOL], stop=stop, alive_file=alive, alive_interval=0.01)
    )
    await _until(lambda: all(job["status"] == "succeeded" for job in job_queue.jobs.values()))
    assert alive.exists()
    assert not running.done()

    stop.set()

    assert await asyncio.wait_for(running, 5) == 0
    # Both pools signed off: nothing is left registered as a worker.
    assert job_queue.workers == {}


async def test_a_pool_leaves_other_pools_queues_alone(
    job_queue: InMemoryConnector, tmp_path: Path
) -> None:
    """Mail's slots are mail's: no other pool may take a job from its queue."""
    await ping.configure(queue=MAIL_QUEUE).defer_async()
    await ping.configure(queue=DEFAULT_QUEUE).defer_async()
    stop = asyncio.Event()

    running = asyncio.create_task(
        worker.run([DEFAULT_POOL], stop=stop, alive_file=tmp_path / "alive")
    )
    await _until(lambda: job_queue.jobs[2]["status"] == "succeeded")
    stop.set()
    await asyncio.wait_for(running, 5)

    assert job_queue.jobs[1]["status"] == "todo"


async def test_a_pool_that_ends_by_itself_takes_the_process_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """One pool silently gone would look like a healthy worker with a full queue."""
    stopped: list[str] = []

    async def run_worker(**options: Any) -> None:
        if options["name"] == "mail":
            raise RuntimeError("LISTEN connection lost")
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(options["name"])

    monkeypatch.setattr(jobs_app, "run_worker_async", run_worker)

    code = await asyncio.wait_for(
        worker.run([MAIL_POOL, DEFAULT_POOL], stop=asyncio.Event(), alive_file=tmp_path / "alive"),
        5,
    )

    assert code == 1
    assert stopped == ["default"]
    assert "pool mail ended without being asked to" in caplog.text


# A fresh install: the schema comes from a hook that runs after this pod is Ready (#461).


def _schema_checks(monkeypatch: pytest.MonkeyPatch, answers: list[Any]) -> list[int]:
    """Make `check_connection_async` answer from `answers`, the last one for good.

    An exception in the list is raised. Returns a list that grows by one per call.
    """
    calls: list[int] = []

    async def check() -> bool:
        calls.append(1)
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return bool(answer)

    monkeypatch.setattr(jobs_app, "check_connection_async", check)
    return calls


async def test_waits_for_schema_then_starts_pools(
    job_queue: InMemoryConnector, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _schema_checks(monkeypatch, [False, False, True])
    await ping.configure(queue=DEFAULT_QUEUE).defer_async()
    stop = asyncio.Event()

    running = asyncio.create_task(
        worker.run(
            [DEFAULT_POOL],
            stop=stop,
            alive_file=tmp_path / "alive",
            schema_poll_interval=0.01,
        )
    )
    await _until(lambda: job_queue.jobs[1]["status"] == "succeeded")
    stop.set()

    assert await asyncio.wait_for(running, 5) == 0
    assert len(calls) == 3


async def test_stop_during_schema_wait_exits_cleanly(
    job_queue: InMemoryConnector, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _schema_checks(monkeypatch, [False])
    started: list[str] = []

    async def run_worker(**options: Any) -> None:
        started.append(options["name"])

    monkeypatch.setattr(jobs_app, "run_worker_async", run_worker)
    stop = asyncio.Event()

    running = asyncio.create_task(
        worker.run(
            [DEFAULT_POOL], stop=stop, alive_file=tmp_path / "alive", schema_poll_interval=60
        )
    )
    await asyncio.sleep(0.05)
    assert not running.done()
    stop.set()

    assert await asyncio.wait_for(running, 5) == 0
    assert started == []


async def test_stop_during_unfinished_schema_check_exits_cleanly(
    job_queue: InMemoryConnector, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def hanging_check() -> bool:
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return True

    monkeypatch.setattr(jobs_app, "check_connection_async", hanging_check)
    started: list[str] = []

    async def run_worker(**options: Any) -> None:
        started.append(options["name"])

    monkeypatch.setattr(jobs_app, "run_worker_async", run_worker)
    stop = asyncio.Event()

    running = asyncio.create_task(worker.run([DEFAULT_POOL], stop=stop, alive_file=tmp_path / "a"))
    await asyncio.wait_for(entered.wait(), 5)
    stop.set()

    assert await asyncio.wait_for(running, 5) == 0
    assert cancelled.is_set()
    assert started == []


async def test_connection_error_during_wait_is_retried(
    job_queue: InMemoryConnector,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = _schema_checks(monkeypatch, [OSError("connection refused"), True])
    await ping.configure(queue=DEFAULT_QUEUE).defer_async()
    stop = asyncio.Event()

    running = asyncio.create_task(
        worker.run(
            [DEFAULT_POOL],
            stop=stop,
            alive_file=tmp_path / "alive",
            schema_poll_interval=0.01,
        )
    )
    await _until(lambda: job_queue.jobs[1]["status"] == "succeeded")
    stop.set()

    assert await asyncio.wait_for(running, 5) == 0
    assert len(calls) == 2
    assert "Waiting for the database schema" in caplog.text


async def test_alive_file_is_touched_while_waiting(
    job_queue: InMemoryConnector, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The liveness probe must pass while the worker waits, or it is restarted."""
    _schema_checks(monkeypatch, [False])
    alive = tmp_path / "worker-alive"
    stop = asyncio.Event()

    running = asyncio.create_task(
        worker.run(
            [DEFAULT_POOL],
            stop=stop,
            alive_file=alive,
            alive_interval=0.01,
            schema_poll_interval=60,
        )
    )
    await _until(alive.exists)
    assert not running.done()
    stop.set()

    assert await asyncio.wait_for(running, 5) == 0


# Start-up checks.


@pytest.fixture
def quiet_start(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """main() without its side effects: no logging reconfigured, no pool started."""
    started: list[bool] = []

    async def fake_main() -> int:
        started.append(True)
        return 0

    monkeypatch.setattr(worker, "configure_logging", lambda: None)
    monkeypatch.setattr(worker, "_main", fake_main)
    return started


def test_production_refuses_the_placeholder_secret(
    monkeypatch: pytest.MonkeyPatch, quiet_start: list[bool]
) -> None:
    """The worker signs the reset links it mails."""
    monkeypatch.setattr(settings, "jwt_secret", DEFAULT_JWT_SECRET)
    monkeypatch.setattr(settings, "environment", Environment.production)

    assert worker.main() == 2
    assert quiet_start == []


def test_development_starts_on_the_placeholder_secret(
    monkeypatch: pytest.MonkeyPatch, quiet_start: list[bool]
) -> None:
    monkeypatch.setattr(settings, "jwt_secret", DEFAULT_JWT_SECRET)

    assert worker.main() == 0
    assert quiet_start == [True]


def test_no_pools_is_a_refusal_not_an_idle_worker(
    monkeypatch: pytest.MonkeyPatch, quiet_start: list[bool]
) -> None:
    monkeypatch.setattr(settings, "worker_pools", [])

    assert worker.main() == 2
    assert quiet_start == []


# WORKER_POOLS.


def test_the_default_pools_keep_mail_apart() -> None:
    pools = {pool.name: pool for pool in Settings(_env_file=None).worker_pools}

    assert pools["mail"].queues == [MAIL_QUEUE]
    assert all(MAIL_QUEUE not in pool.queues for name, pool in pools.items() if name != "mail")
    # Housekeeping runs on the default queue; a worker has to serve it.
    assert any(DEFAULT_QUEUE in pool.queues for pool in pools.values())
    # A slow LLM call holds neither mail nor the housekeeping.
    research = [name for name, pool in pools.items() if RESEARCH_QUEUE in pool.queues]
    assert research and all(
        {MAIL_QUEUE, DEFAULT_QUEUE}.isdisjoint(pools[name].queues) for name in research
    )


def test_cards_have_a_pool_of_their_own() -> None:
    pools = {pool.name: pool for pool in Settings(_env_file=None).worker_pools}

    assert pools["cards"].queues == [CARDS_QUEUE]
    assert all(CARDS_QUEUE not in pool.queues for name, pool in pools.items() if name != "cards")


def test_pools_are_read_from_the_environment_as_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """How the chart hands them over, and how a pool gets a Deployment of its own."""
    monkeypatch.setenv("WORKER_POOLS", '[{"name": "mail", "queues": ["mail"], "concurrency": 4}]')

    assert Settings(_env_file=None).worker_pools == [
        WorkerPool(name="mail", queues=["mail"], concurrency=4)
    ]


@pytest.mark.parametrize(
    "pools",
    [
        '[{"name": "mail", "queues": [], "concurrency": 1}]',
        '[{"name": "mail", "queues": ["mail"], "concurrency": 0}]',
    ],
)
def test_a_pool_that_could_never_run_a_job_is_rejected(
    monkeypatch: pytest.MonkeyPatch, pools: str
) -> None:
    monkeypatch.setenv("WORKER_POOLS", pools)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


async def test_each_pool_is_reported(
    monkeypatch: pytest.MonkeyPatch, job_queue: InMemoryConnector, tmp_path: Path
) -> None:
    reported: list[list[str]] = []

    async def report(pools: Any) -> None:
        reported.append([pool.name for pool in pools])

    monkeypatch.setattr(integrations, "report_pools", report)
    stop = asyncio.Event()
    running = asyncio.create_task(
        worker.run([MAIL_POOL, DEFAULT_POOL], stop=stop, alive_file=tmp_path / "alive")
    )
    await _until(lambda: reported)
    stop.set()

    assert await asyncio.wait_for(running, 5) == 0
    assert reported == [["mail", "default"]]


async def test_a_report_that_fails_does_not_stop_the_worker(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    async def report(pools: Any) -> None:
        calls.append(1)
        raise OSError("no database")

    monkeypatch.setattr(integrations, "report_pools", report)
    reporting = asyncio.create_task(integrations.keep_reporting([MAIL_POOL], interval=0.01))
    await _until(lambda: len(calls) >= 3)
    reporting.cancel()

    assert "Worker report not written: OSError" in caplog.text
