"""Reading the job queue for the status page (#207).

procrastinate's own `list_jobs` and `list_queues` return the job arguments and
know nothing of when a job ended, so these are our own queries against its
tables. Every column is named and `args`, `lock` and `queueing_lock` are never
selected: what is not read cannot leak.

Not in app/jobs: every module there is one that defines tasks for the worker.

The table layout is procrastinate's, not ours: an upgrade of the pinned version
has to be checked against this module.
"""

from __future__ import annotations

from procrastinate.jobs import Status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs import STALLED_WORKER_SECONDS
from app.schemas.admin_jobs import JobRead, JobsSummary, QueueSummary, WorkerRead

# One row per queue that has anything to show. Ages and the 24 h window use the
# database's now(), the clock that wrote the timestamps.
#
# A job's wait starts when it was deferred, or when it was scheduled for if that
# is later (a retry backing off): one that is not due yet is not waiting.
_QUEUES = text("""
    WITH open_jobs AS (
        SELECT
            j.queue_name,
            j.status,
            CASE WHEN j.status = 'todo' THEN
                GREATEST(
                    j.scheduled_at,
                    (
                        SELECT min(e.at) FROM procrastinate_events e
                        WHERE e.job_id = j.id AND e.type = 'deferred'
                    )
                )
            END AS waiting_since
        FROM procrastinate_jobs j
        WHERE j.status IN ('todo', 'doing', 'failed')
    ),
    recent_successes AS (
        SELECT j.queue_name, count(DISTINCT j.id) AS succeeded
        FROM procrastinate_events e
        JOIN procrastinate_jobs j ON j.id = e.job_id
        WHERE e.type = 'succeeded' AND e.at > now() - interval '24 hours'
        GROUP BY j.queue_name
    ),
    open_counts AS (
        SELECT
            queue_name,
            count(*) FILTER (WHERE status = 'todo') AS todo,
            count(*) FILTER (WHERE status = 'doing') AS doing,
            count(*) FILTER (WHERE status = 'failed') AS failed,
            min(waiting_since) FILTER (WHERE waiting_since <= now()) AS oldest
        FROM open_jobs
        GROUP BY queue_name
    )
    SELECT
        queue_name AS queue,
        coalesce(o.todo, 0) AS todo,
        coalesce(o.doing, 0) AS doing,
        coalesce(o.failed, 0) AS failed,
        coalesce(s.succeeded, 0) AS succeeded,
        floor(extract(epoch FROM now() - o.oldest))::bigint AS oldest_todo_age_seconds
    FROM open_counts o
    FULL JOIN recent_successes s USING (queue_name)
    ORDER BY queue_name
""")

_WORKERS = text("""
    SELECT
        id,
        last_heartbeat,
        last_heartbeat < now() - make_interval(secs => :stalled_after) AS stale
    FROM procrastinate_workers
    ORDER BY id
""")

_JOBS = text("""
    SELECT j.id, j.task_name, j.queue_name AS queue, j.attempts, f.finished_at
    FROM procrastinate_jobs j
    CROSS JOIN LATERAL (
        SELECT max(e.at) AS finished_at
        FROM procrastinate_events e
        WHERE e.job_id = j.id
            AND e.type IN ('failed', 'succeeded', 'cancelled', 'aborted')
            -- A job queued again keeps the event of its earlier end.
            AND j.status IN ('failed', 'succeeded', 'cancelled', 'aborted')
    ) f
    WHERE j.status = CAST(:status AS procrastinate_job_status)
    ORDER BY f.finished_at DESC NULLS LAST, j.id DESC
    LIMIT :limit
""")


async def jobs_summary(session: AsyncSession) -> JobsSummary:
    queues = await session.execute(_QUEUES)
    workers = await session.execute(_WORKERS, {"stalled_after": STALLED_WORKER_SECONDS})
    return JobsSummary(
        queues=[QueueSummary.model_validate(dict(row)) for row in queues.mappings()],
        workers=[WorkerRead.model_validate(dict(row)) for row in workers.mappings()],
    )


async def list_jobs(session: AsyncSession, status: Status, limit: int) -> list[JobRead]:
    rows = await session.execute(_JOBS, {"status": status.value, "limit": limit})
    return [JobRead.model_validate(dict(row)) for row in rows.mappings()]
