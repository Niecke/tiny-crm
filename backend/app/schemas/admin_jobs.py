"""What the job status page reads (#207).

Deliberately narrow: no job arguments and no locks. A field added here is a
field that leaves the database, so tests/test_admin_jobs.py pins the key sets.
"""

from datetime import datetime

from pydantic import BaseModel


class QueueSummary(BaseModel):
    queue: str
    todo: int
    doing: int
    failed: int
    # In the last 24 hours only; the others are everything procrastinate holds.
    succeeded: int
    # How long the longest-waiting `todo` job that is due has waited.
    oldest_todo_age_seconds: int | None


class WorkerRead(BaseModel):
    id: int
    last_heartbeat: datetime
    stale: bool


class JobsSummary(BaseModel):
    queues: list[QueueSummary]
    workers: list[WorkerRead]


class JobRead(BaseModel):
    id: int
    task_name: str
    queue: str
    attempts: int
    # None while the job has not ended.
    finished_at: datetime | None
