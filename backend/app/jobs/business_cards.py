"""Business cards read in the worker (#287), and the sweep of what is left over.

The photos wait in the scan row, never in the job's arguments: those are rows in
`procrastinate_jobs` and so in the nightly backup. They are cleared in the same
statement that records the result, or the final failure.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from procrastinate import JobContext, RetryStrategy
from sqlalchemy import delete, select, update
from sqlalchemy.orm import undefer

# The whole model registry, not just the scan: SQLAlchemy configures mappers
# against all of it on first query, and a relationship naming an unimported model fails.
import app.models  # noqa: F401
from app.ai_usage import recorded
from app.business_cards import (
    CardImage,
    CardRead,
    CardReadError,
    CardServiceError,
    TransientCardReadError,
    get_card_reader,
    sniff_image_type,
)
from app.config import settings
from app.db import _session_factory
from app.integrations import recording
from app.jobs import CARDS_QUEUE, DEFAULT_QUEUE, jobs_app
from app.models.business_card import BusinessCardScanRow

logger = logging.getLogger(__name__)

# How long a scan may wait to be read before it is given up and its photos go.
UNREAD_LIMIT = timedelta(hours=1)
# How long a scan is kept at all, reviewed or not.
KEEP_SCANS = timedelta(days=7)

NOTHING_READ = "No name or company could be read from these photos — try a sharper photo"
NOT_CONFIGURED = "Business card scanning is not set up in the worker."
UNEXPECTED = "The card could not be read."
TOO_LATE = "The card was not read in time."

# One try and three more, waiting 14, 26 and 74 seconds between them. Only for
# errors that waiting can cure.
CARD_RETRY = RetryStrategy(
    # procrastinate counts the retries here, not the runs.
    max_attempts=3,
    wait=10,
    exponential_wait=4,
    retry_exceptions={TransientCardReadError},
)


async def _claim(scan_id: UUID) -> tuple[UUID, list[bytes]] | None:
    """Mark the scan as being read and return its user and photos, or None when
    there is nothing to do: it is gone, or already done."""
    async with _session_factory() as session:
        row = await session.scalar(
            select(BusinessCardScanRow)
            .where(
                BusinessCardScanRow.id == scan_id,
                BusinessCardScanRow.status.in_(("pending", "reading")),
            )
            .options(undefer(BusinessCardScanRow.front), undefer(BusinessCardScanRow.back))
            .with_for_update()
        )
        if row is None:
            return None
        photos = [photo for photo in (row.front, row.back) if photo is not None]
        row.status = "reading"
        user_id = row.user_id
        await session.commit()
    return user_id, photos


async def _settle(scan_id: UUID, **values: Any) -> None:
    """Write the outcome, unless the scan was discarded or swept meanwhile."""
    async with _session_factory() as session:
        await session.execute(
            update(BusinessCardScanRow)
            .where(BusinessCardScanRow.id == scan_id, BusinessCardScanRow.status == "reading")
            .values(**values)
        )
        await session.commit()


async def _fail(scan_id: UUID, error: str) -> None:
    await _settle(scan_id, status="failed", error=error, front=None, back=None)


async def _read(scan_id: UUID, user_id: UUID, photos: list[bytes]) -> CardRead:
    images = []
    for photo in photos:
        media_type = sniff_image_type(photo)
        # The API checked this on upload.
        assert media_type is not None
        images.append(CardImage(photo, media_type))
    async with get_card_reader() as reader:
        if reader is None:
            raise CardReadError(NOT_CONFIGURED)
        async with (
            recording("cards", CardServiceError, TransientCardReadError),
            recorded(
                user_id=user_id,
                feature="business_card",
                provider="anthropic",
                model=settings.business_card_model,
                ref_type="business_card_scan",
                ref_id=scan_id,
            ) as call,
        ):
            read = await reader.read(images, call)
            # Paid for, but nothing to file. Not raised here: the service itself
            # answered, so the integration's outcome stays a success.
            if not read.reading.names_someone:
                call.unusable()
    if not read.reading.names_someone:
        raise CardReadError(NOTHING_READ)
    if len(images) == 1:
        # The draft must not place a card in a photo that was never sent.
        read.reading.back_box = []
    return read


@jobs_app.task(name="read_business_card", queue=CARDS_QUEUE, retry=CARD_RETRY, pass_context=True)
async def read_business_card(context: JobContext, *, scan_id: str) -> None:
    """Read the card of one scan. Deferred by POST /business-cards/scan.

    A second delivery of the same job finds the scan done and does nothing. A
    failure is raised after it is recorded, so the job shows as failed on the
    System page.
    """
    key = UUID(scan_id)
    claimed = await _claim(key)
    if claimed is None:
        return
    try:
        read = await _read(key, *claimed)
    except TransientCardReadError as exc:
        assert context.job is not None
        if CARD_RETRY.get_retry_decision(exception=exc, job=context.job) is None:
            await _fail(key, str(exc))
        else:
            await _settle(key, status="pending")
        raise
    except CardReadError as exc:
        await _fail(key, str(exc))
        raise
    except Exception:
        await _fail(key, UNEXPECTED)
        raise
    await _settle(
        key,
        status="ready",
        reading=read.reading.model_dump(mode="json"),
        usage=read.usage.model_dump(mode="json"),
        front=None,
        back=None,
    )


@jobs_app.periodic(cron="*/10 * * * *")
@jobs_app.task(
    name="sweep_card_scans",
    queue=DEFAULT_QUEUE,
    queueing_lock="sweep_card_scans",
    pass_context=True,
)
async def sweep_card_scans(context: JobContext, timestamp: int) -> None:
    """Give up scans nobody read within an hour, and delete every scan after a week.

    On the default queue, so it still runs where no pool serves `cards`. Logs
    counts only.
    """
    now = datetime.now(UTC)
    async with _session_factory() as session:
        expired = await session.execute(
            delete(BusinessCardScanRow)
            .where(BusinessCardScanRow.created_at < now - KEEP_SCANS)
            .returning(BusinessCardScanRow.id)
        )
        deleted = len(expired.all())
        unread = await session.execute(
            update(BusinessCardScanRow)
            .where(
                BusinessCardScanRow.status.in_(("pending", "reading")),
                BusinessCardScanRow.created_at < now - UNREAD_LIMIT,
            )
            .values(status="failed", error=TOO_LATE, front=None, back=None)
            .returning(BusinessCardScanRow.id)
        )
        failed = len(unread.all())
        await session.commit()
    logger.info("Card scans: gave up %d unread, deleted %d old", failed, deleted)
