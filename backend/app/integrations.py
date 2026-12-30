"""Recording what the integrations do, for the System page (#605).

Outcomes are recorded where a call is made, not inside the clients. A record is
written in a session of its own, so the caller's transaction is untouched, and
writing it can never make the call fail. That session comes from a pool of its
own too: a request still holds its connection while it records (a download does
until the last byte is sent), and enough of them would wait for each other.

The worker also reports here what it is configured with: the API does not have
all of its settings. Names of settings only, never a value.

The page itself is built in app/integration_overview.py.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import WorkerPool, settings
from app.models.integration import ERROR_LIMIT, IntegrationOutcome, WorkerPoolReport

logger = logging.getLogger(__name__)

# A success is not written again within this long of the last one.
OK_WRITE_INTERVAL = timedelta(minutes=1)
# A record that takes longer is given up: the call it is about is waiting.
RECORD_TIMEOUT_SECONDS = 5

REPORT_INTERVAL_SECONDS = 60
# A report this old belongs to a pool that was renamed or removed.
REPORT_KEEP = timedelta(days=1)

# Connections per process for this module. A record is a few milliseconds.
POOL_SIZE = 2


def new_session_factory(url: str) -> async_sessionmaker[AsyncSession]:
    """Sessions on a pool nothing else draws from."""
    engine = create_async_engine(url, echo=settings.db_echo, pool_size=POOL_SIZE, max_overflow=0)
    return async_sessionmaker(engine, expire_on_commit=False)


_session_factory = new_session_factory(settings.database_url)


def describe(exc: BaseException, *shown: type[BaseException]) -> str:
    """What is kept about a failure.

    The text of the errors in `shown` is written to be shown; a `summary` on
    them replaces a text that quotes a reply. Anything else could carry data in
    its message, so only its type is named.
    """
    if isinstance(exc, shown):
        return str(getattr(exc, "summary", None) or exc)
    return f"Failed unexpectedly ({type(exc).__name__})"


async def record_ok(*keys: str) -> None:
    """Note that a call just worked."""
    try:
        async with asyncio.timeout(RECORD_TIMEOUT_SECONDS), _session_factory() as session:
            for key in keys:
                row = IntegrationOutcome
                statement = insert(row).values(key=key, last_ok_at=func.now())
                await session.execute(
                    statement.on_conflict_do_update(
                        index_elements=[row.key],
                        set_={"last_ok_at": func.now()},
                        # Nothing to write when the last outcome was a success
                        # and a recent one.
                        where=or_(
                            row.last_ok_at.is_(None),
                            row.last_ok_at < func.now() - OK_WRITE_INTERVAL,
                            row.last_failed_at >= row.last_ok_at,
                        ),
                    )
                )
            await session.commit()
    except Exception as exc:
        logger.warning("Outcome of %s not recorded: %s", ", ".join(keys), type(exc).__name__)


async def record_failure(key: str, error: str) -> None:
    """Note that a call just failed. `error` must be safe to show."""
    try:
        values = {"last_failed_at": func.now(), "last_error": error[:ERROR_LIMIT]}
        async with asyncio.timeout(RECORD_TIMEOUT_SECONDS), _session_factory() as session:
            await session.execute(
                insert(IntegrationOutcome)
                .values(key=key, **values)
                .on_conflict_do_update(index_elements=[IntegrationOutcome.key], set_=values)
            )
            await session.commit()
    except Exception as exc:
        logger.warning("Outcome of %s not recorded: %s", key, type(exc).__name__)


@asynccontextmanager
async def recording(key: str, *failures: type[BaseException]) -> AsyncIterator[None]:
    """Record a success when the block ends, a failure when it raises one of
    `failures`. The exception always goes on; others record nothing."""
    try:
        yield
    except failures as exc:
        await record_failure(key, describe(exc, *failures))
        raise
    await record_ok(key)


# --- The worker's report ------------------------------------------------------


def worker_missing() -> dict[str, list[str]]:
    """The settings this process lacks, per integration it does the work of."""
    return {
        "mail": settings.missing_mail_settings(),
        "paperless": settings.missing_paperless_settings(),
        "cards": settings.missing_card_settings(),
        "research": settings.missing_research_settings(),
        "slack": settings.missing_slack_settings(),
        "briefing": settings.missing_briefing_settings(),
        "mail_ai": settings.missing_mail_ai_settings(),
    }


async def report_pools(pools: Sequence[WorkerPool]) -> None:
    """Write one row per pool, and drop the rows nothing has written for a day."""
    now = datetime.now(UTC)
    missing = worker_missing()
    async with _session_factory() as session:
        for pool in pools:
            values = {
                "queues": pool.queues,
                "concurrency": pool.concurrency,
                "missing": missing,
                "reported_at": now,
            }
            await session.execute(
                insert(WorkerPoolReport)
                .values(pool=pool.name, **values)
                .on_conflict_do_update(index_elements=[WorkerPoolReport.pool], set_=values)
            )
        await session.execute(
            delete(WorkerPoolReport).where(WorkerPoolReport.reported_at < now - REPORT_KEEP)
        )
        await session.commit()


async def keep_reporting(
    pools: Sequence[WorkerPool], *, interval: float = REPORT_INTERVAL_SECONDS
) -> None:
    """Report the pools now and every `interval`, whatever goes wrong."""
    while True:
        try:
            await report_pools(pools)
        except Exception as exc:
            logger.warning("Worker report not written: %s", type(exc).__name__)
        await asyncio.sleep(interval)
