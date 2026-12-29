"""What the System page's integrations panel reads (#605).

Names of settings, never their values. A field added here is a field that
leaves the server, so tests/test_integrations.py pins the key sets.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

IntegrationKey = Literal[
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
IntegrationState = Literal["not_set_up", "set_up", "failing", "unknown"]


class MissingSetting(BaseModel):
    name: str
    # "app": data entered in tinyCRM, not a setting of a process.
    where: Literal["api", "worker", "both", "app"]


class PoolRead(BaseModel):
    pool: str
    queues: list[str]
    concurrency: int
    reported_at: datetime
    stale: bool


class IntegrationRead(BaseModel):
    key: IntegrationKey
    state: IntegrationState
    missing: list[MissingSetting]
    last_ok_at: datetime | None
    # Both null unless the state is "failing".
    last_failed_at: datetime | None
    last_error: str | None
    testable: bool
    detail: str | None
    # Filled for the worker only.
    pools: list[PoolRead]


class IntegrationTestResult(BaseModel):
    ok: bool
    error: str | None
