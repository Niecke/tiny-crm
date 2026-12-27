"""What the System page knows about the integrations (#605).

Bookkeeping, not records a person edits, so both are plain `Base` like
`ResearchRun`: no search, no archive, no history. Neither holds a setting's
value: names of settings and short error texts only.

* `integration_outcomes`: when an integration's last call worked and failed.
* `worker_pool_reports`: what each worker pool says about itself and its
  configuration, which the API cannot see.
"""

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# The longest error text kept.
ERROR_LIMIT = 300


class IntegrationOutcome(Base):
    __tablename__ = "integration_outcomes"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Safe to show: never a setting's value or a provider's response body.
    last_error: Mapped[str | None] = mapped_column(String(ERROR_LIMIT))


class WorkerPoolReport(Base):
    __tablename__ = "worker_pool_reports"

    pool: Mapped[str] = mapped_column(String, primary_key=True)
    queues: Mapped[list[str]] = mapped_column(ARRAY(String))
    concurrency: Mapped[int]
    # Integration key to the names of the settings the worker lacks for it.
    missing: Mapped[dict[str, list[str]]] = mapped_column(JSONB)
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
