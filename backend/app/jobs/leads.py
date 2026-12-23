"""Retention: the nightly run that GDPR.md promises, and the approved deletions.

`purge_lead_data` marks outreach data that is due and deletes what needs no
approval (lead candidates, decided lead proposals, expired blocks).
`erase_approved` erases the marked parties the operator approved, one
transaction each. Both log ids and counts only — a name in a log is data that
the retention rule could not reach.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError
from procrastinate import JobContext
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select, update

# The whole model registry, not just LeadCandidate: SQLAlchemy configures mappers
# against all of it on first query, and a relationship naming an unimported model fails.
import app.models  # noqa: F401
from app.auth.users import User
from app.db import _session_factory
from app.jobs import DEFAULT_QUEUE, jobs_app
from app.leads import purge_expired
from app.models.retention import RetentionMark
from app.retention import erase_party, refresh_marks
from app.storage import StorageEraseError

logger = logging.getLogger(__name__)

ERASE_FILES_FAILED = "The stored files could not be erased. Nothing else was deleted."
ERASE_FAILED = "The deletion failed."


@jobs_app.periodic(cron="37 3 * * *")
@jobs_app.task(
    name="purge_lead_data",
    queue=DEFAULT_QUEUE,
    queueing_lock="purge_lead_data",
    pass_context=True,
)
async def purge_lead_data(context: JobContext, timestamp: int) -> None:
    """Mark outreach data due for deletion; delete expired lead candidates,
    lead proposals and blocks. Deletes and masks nothing of a marked party.

    Also queues the erase job again for approved marks that are still there:
    the retry of a failed one, and of one that was never queued. Idempotent.
    """
    now = datetime.now(UTC)
    added = removed = 0
    async with _session_factory() as session:
        for user_id in [user.id for user in await session.scalars(select(User))]:
            changes = await refresh_marks(session, user_id, now)
            added += len(changes.added)
            removed += len(changes.removed)
        # After the marks: a candidate of a marked organization waits with it.
        counts = await purge_expired(session, now)
        await session.commit()
        approved = list(
            await session.scalars(
                select(RetentionMark.user_id)
                .where(RetentionMark.approved_at.is_not(None))
                .distinct()
            )
        )
    for user_id in approved:
        await defer_erase(user_id)
    logger.info(
        "Lead retention: deleted %d candidate(s), %d proposal(s) and %d expired block(s); "
        "marked %d and unmarked %d for deletion",
        counts.candidates,
        counts.proposals,
        counts.blocks,
        added,
        removed,
    )


async def defer_erase(user_id: UUID) -> None:
    """Queue the deletion of what the user approved. One already waiting does
    the same work."""
    lock = f"retention:{user_id}"
    try:
        await erase_approved.configure(lock=lock, queueing_lock=lock).defer_async(
            user_id=str(user_id)
        )
    except AlreadyEnqueued:
        logger.info("Erase job for user %s is already queued", user_id)


@jobs_app.task(name="erase_approved", queue=DEFAULT_QUEUE)
async def erase_approved(*, user_id: str) -> None:
    """Erase every party the user approved. One that cannot be erased keeps its
    rows and says so on its mark; the others are still erased, and the job then
    fails, so it shows on the System page."""
    owner = UUID(user_id)
    async with _session_factory() as session:
        mark_ids = list(
            await session.scalars(
                select(RetentionMark.id)
                .where(RetentionMark.user_id == owner, RetentionMark.approved_at.is_not(None))
                .order_by(RetentionMark.marked_at, RetentionMark.id)
            )
        )
    erased = failed = 0
    for mark_id in mark_ids:
        async with _session_factory() as session:
            try:
                plan = await erase_party(session, owner, mark_id, datetime.now(UTC))
                await session.commit()
            except Exception as exc:
                # Whatever it was, this entry says so and the others still go.
                storage = isinstance(exc, StorageEraseError | ClientError | BotoCoreError)
                await session.rollback()
                await session.execute(
                    update(RetentionMark)
                    .where(RetentionMark.id == mark_id, RetentionMark.user_id == owner)
                    .values(error=ERASE_FILES_FAILED if storage else ERASE_FAILED)
                )
                await session.commit()
                logger.error(
                    "Erasing for user %s, mark %s failed: %s", user_id, mark_id, type(exc).__name__
                )
                failed += 1
                continue
        if plan is None:
            continue
        erased += 1
        logger.info(
            "Retention erased for user %s, mark %s: %s",
            user_id,
            mark_id,
            ", ".join(f"{len(ids)} {kind}" for kind, ids in plan.ids().items() if ids),
        )
        if plan.paperless_ids:
            logger.warning(
                "Delete these documents by hand in Paperless-ngx: %s",
                ", ".join(str(i) for i in plan.paperless_ids),
            )
    logger.info("Retention for user %s: %d erased, %d failed", user_id, erased, failed)
    if failed:
        raise RuntimeError(f"{failed} approved deletion(s) failed")
