"""Lead retention: the nightly deletion that GDPR.md promises."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from procrastinate import JobContext

# The whole model registry, not just LeadCandidate: SQLAlchemy configures mappers
# against all of it on first query, and a relationship naming an unimported model fails.
import app.models  # noqa: F401
from app.db import _session_factory
from app.jobs import DEFAULT_QUEUE, jobs_app
from app.leads import purge_expired

logger = logging.getLogger(__name__)


@jobs_app.periodic(cron="37 3 * * *")
@jobs_app.task(
    name="purge_lead_data",
    queue=DEFAULT_QUEUE,
    queueing_lock="purge_lead_data",
    pass_context=True,
)
async def purge_lead_data(context: JobContext, timestamp: int) -> None:
    """Delete lead candidates two years after their last contact and expired blocks.

    Idempotent: what is gone is not found again. Logs counts only — a company
    name in a log is lead data that the retention rule could not reach.
    """
    async with _session_factory() as session:
        counts = await purge_expired(session, datetime.now(UTC))
        await session.commit()
    logger.info(
        "Lead retention: deleted %d candidate(s), %d proposal(s) and %d expired block(s)",
        counts.candidates,
        counts.proposals,
        counts.blocks,
    )
