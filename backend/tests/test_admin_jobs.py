"""GET /admin/jobs: the job status page's endpoints (#207).

The only tests that need procrastinate's real tables: the rest of the suite
runs the queue in memory, and the scratch database is built from the models.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.jobs import STALLED_WORKER_SECONDS, jobs_app
from tests.conftest import Account

SECRET_ID = "5f0c2b1e-secret-user-id"
QUEUE_KEYS = {"queue", "todo", "doing", "failed", "succeeded", "oldest_todo_age_seconds"}
JOB_KEYS = {"id", "task_name", "queue", "attempts", "finished_at"}


async def _drop_procrastinate(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        await session.execute(
            text("""
                DO $$
                DECLARE name text;
                BEGIN
                    FOR name IN SELECT tablename FROM pg_tables
                        WHERE schemaname = 'public' AND tablename LIKE 'procrastinate%'
                    LOOP EXECUTE format('DROP TABLE IF EXISTS %I CASCADE', name); END LOOP;
                    FOR name IN SELECT oid::regprocedure::text FROM pg_proc
                        WHERE pronamespace = 'public'::regnamespace
                            AND proname LIKE 'procrastinate%'
                    LOOP EXECUTE format('DROP FUNCTION IF EXISTS %s CASCADE', name); END LOOP;
                    FOR name IN SELECT typname FROM pg_type
                        WHERE typnamespace = 'public'::regnamespace
                            AND typname LIKE 'procrastinate%' AND typtype IN ('e', 'c')
                    LOOP EXECUTE format('DROP TYPE IF EXISTS %I CASCADE', name); END LOOP;
                END $$
            """)
        )
        await session.commit()


@pytest.fixture
async def procrastinate_tables(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[None]:
    """procrastinate's schema in this test's database, gone again afterwards."""
    async with session_factory() as session:
        connection = await session.connection()
        raw = await connection.get_raw_connection()
        # asyncpg's own execute: the script is many statements, which a
        # prepared statement cannot hold.
        assert raw.driver_connection is not None
        await raw.driver_connection.execute(jobs_app.schema_manager.get_schema())
        await session.commit()
    try:
        yield
    finally:
        await _drop_procrastinate(session_factory)


class Queue:
    """Rows as a worker would have left them, with the times under control."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    async def job(
        self,
        status: str,
        *,
        queue: str = "mail",
        ago: timedelta = timedelta(),
        scheduled_in: timedelta | None = None,
    ) -> int:
        """A job that reached `status` `ago`."""
        at = datetime.now(UTC) - ago
        async with self.session_factory() as session:
            job_id: int = (
                await session.execute(
                    text("""
                        INSERT INTO procrastinate_jobs
                            (queue_name, task_name, status, attempts, args, lock,
                             queueing_lock, scheduled_at)
                        VALUES (:queue, 'send_mail', CAST(:status AS procrastinate_job_status),
                                2, jsonb_build_object('user_id', CAST(:secret AS text)),
                                :secret || gen_random_uuid(), :secret || gen_random_uuid(),
                                :scheduled_at)
                        RETURNING id
                    """),
                    {
                        "queue": queue,
                        "status": status,
                        "secret": SECRET_ID,
                        "scheduled_at": (
                            None if scheduled_in is None else datetime.now(UTC) + scheduled_in
                        ),
                    },
                )
            ).scalar_one()
            # The triggers stamped now(); replace that with the history wanted.
            await session.execute(
                text("DELETE FROM procrastinate_events WHERE job_id = :id"), {"id": job_id}
            )
            events = ["deferred"] if status in ("todo", "doing") else ["deferred", status]
            for event in events:
                await session.execute(
                    text("""
                        INSERT INTO procrastinate_events (job_id, type, at)
                        VALUES (:id, CAST(:type AS procrastinate_job_event_type), :at)
                    """),
                    {"id": job_id, "type": event, "at": at},
                )
            await session.commit()
        return job_id

    async def worker(self, ago: timedelta) -> int:
        async with self.session_factory() as session:
            worker_id: int = (
                await session.execute(
                    text("""
                        INSERT INTO procrastinate_workers (last_heartbeat)
                        VALUES (:at) RETURNING id
                    """),
                    {"at": datetime.now(UTC) - ago},
                )
            ).scalar_one()
            await session.commit()
        return worker_id


@pytest.fixture
def queue(session_factory: async_sessionmaker[AsyncSession], procrastinate_tables: None) -> Queue:
    return Queue(session_factory)


async def _get(client: AsyncClient, account: Account, path: str) -> Any:
    response = await client.get(path, headers=account.headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("path", ["/admin/jobs", "/admin/jobs/summary"])
async def test_only_a_superuser_gets_in(client: AsyncClient, alice: Account, path: str) -> None:
    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers=alice.headers)).status_code == 403


async def test_summary_counts_per_queue(client: AsyncClient, root: Account, queue: Queue) -> None:
    await queue.job("todo", ago=timedelta(minutes=10))
    await queue.job("todo", ago=timedelta(minutes=2))
    await queue.job("doing")
    await queue.job("failed", ago=timedelta(days=3))
    await queue.job("succeeded", ago=timedelta(hours=1))
    await queue.job("succeeded", ago=timedelta(hours=25))
    await queue.job("succeeded", queue="default", ago=timedelta(hours=1))
    await queue.job("succeeded", queue="quiet", ago=timedelta(hours=25))

    body = await _get(client, root, "/admin/jobs/summary")

    default, mail = body["queues"]
    assert set(mail) == QUEUE_KEYS
    age = mail.pop("oldest_todo_age_seconds")
    assert 600 <= age < 660
    assert mail == {"queue": "mail", "todo": 2, "doing": 1, "failed": 1, "succeeded": 1}
    assert default == {
        "queue": "default",
        "todo": 0,
        "doing": 0,
        "failed": 0,
        "succeeded": 1,
        "oldest_todo_age_seconds": None,
    }


async def test_a_job_scheduled_for_later_is_not_waiting_yet(
    client: AsyncClient, root: Account, queue: Queue
) -> None:
    await queue.job("todo", ago=timedelta(hours=1), scheduled_in=timedelta(minutes=5))
    await queue.job(
        "todo", queue="default", ago=timedelta(hours=1), scheduled_in=-timedelta(minutes=5)
    )

    default, mail = (await _get(client, root, "/admin/jobs/summary"))["queues"]

    assert (mail["todo"], mail["oldest_todo_age_seconds"]) == (1, None)
    assert 300 <= default["oldest_todo_age_seconds"] < 360


async def test_workers_are_flagged_stale(client: AsyncClient, root: Account, queue: Queue) -> None:
    assert (await _get(client, root, "/admin/jobs/summary")) == {"queues": [], "workers": []}

    alive = await queue.worker(timedelta(seconds=5))
    dead = await queue.worker(timedelta(seconds=STALLED_WORKER_SECONDS * 2))

    workers = (await _get(client, root, "/admin/jobs/summary"))["workers"]

    assert [set(w) for w in workers] == [{"id", "last_heartbeat", "stale"}] * 2
    assert [(w["id"], w["stale"]) for w in workers] == [(alive, False), (dead, True)]


async def test_list_filters_orders_and_limits(
    client: AsyncClient, root: Account, queue: Queue
) -> None:
    older = await queue.job("failed", ago=timedelta(hours=2))
    newest = await queue.job("failed", ago=timedelta(minutes=1))
    middle = await queue.job("failed", ago=timedelta(hours=1), queue="default")
    waiting = await queue.job("todo")

    failed = await _get(client, root, "/admin/jobs")
    assert [j["id"] for j in failed] == [newest, middle, older]
    assert all(set(j) == JOB_KEYS for j in failed)
    assert failed[0]["task_name"] == "send_mail"
    assert failed[0]["attempts"] == 2
    assert failed[0]["finished_at"] is not None

    assert [j["id"] for j in await _get(client, root, "/admin/jobs?limit=2")] == [newest, middle]
    [todo] = await _get(client, root, "/admin/jobs?status=todo")
    assert (todo["id"], todo["finished_at"]) == (waiting, None)


@pytest.mark.parametrize("query", ["limit=0", "limit=201", "limit=1000", "status=exploded"])
async def test_list_rejects_bad_parameters(client: AsyncClient, root: Account, query: str) -> None:
    response = await client.get(f"/admin/jobs?{query}", headers=root.headers)
    assert response.status_code == 422, response.text


async def test_job_arguments_and_locks_never_leave(
    client: AsyncClient, root: Account, queue: Queue
) -> None:
    for status in ("todo", "doing", "failed", "succeeded"):
        await queue.job(status)

    for path in (
        "/admin/jobs/summary",
        "/admin/jobs?status=todo",
        "/admin/jobs?status=doing",
        "/admin/jobs?status=failed",
        "/admin/jobs?status=succeeded",
    ):
        response = await client.get(path, headers=root.headers)
        assert response.status_code == 200, response.text
        assert SECRET_ID not in response.text
        assert "args" not in response.text
        assert "lock" not in response.text
