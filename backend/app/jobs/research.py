"""One AI research run, done by the worker (#322).

The API writes the `research_runs` row and defers its id. Here the provider is
called with no transaction open, and then, in one transaction, the proposals are
staged and the run is marked done. That single commit is what makes a redelivery
safe: it finds a finished run and does nothing.

No automatic retry: every attempt costs the user's money, and they can start
another run from the record.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# The whole model registry: SQLAlchemy configures mappers against all of it.
import app.models  # noqa: F401
from app.archive import require_live
from app.auth.users import User
from app.db import _session_factory
from app.jobs import RESEARCH_QUEUE, jobs_app
from app.models.research import ACTIVE_STATUSES, ResearchRun, ResearchSettings
from app.proposals import entity_label, load_target
from app.research import note_outcome, provider_for, research, stage_findings, subject_of
from app.research_client import ResearchError
from app.schemas.research import ResearchFocus, ResearchTarget

logger = logging.getLogger(__name__)


async def _locked_run(session: AsyncSession, run_id: UUID) -> ResearchRun | None:
    """The run, locked, if there is still something to do for it."""
    run: ResearchRun | None = await session.scalar(
        select(ResearchRun).where(ResearchRun.id == run_id).with_for_update()
    )
    return run if run is not None and run.status in ACTIVE_STATUSES else None


async def _fail(run_id: UUID, error: str) -> None:
    async with _session_factory() as session:
        run = await _locked_run(session, run_id)
        if run is None:
            return
        run.status = "failed"
        run.error = error
        run.finished_at = datetime.now(UTC)
        await session.commit()


async def _note(user_id: UUID, error: str | None, version: datetime) -> None:
    """`note_outcome` in a transaction of its own; it never fails the run."""
    try:
        async with _session_factory() as session:
            await note_outcome(session, user_id, error, version=version)
            await session.commit()
    except Exception as exc:
        logger.warning("Outcome of AI research not recorded: %s", type(exc).__name__)


async def _run(run_id: UUID) -> None:
    async with _session_factory() as session:
        run = await _locked_run(session, run_id)
        if run is None:
            return
        user = await session.get(User, run.user_id)
        if user is None or not user.is_active:
            raise ResearchError("The account is not active")
        settings_row = await session.get(ResearchSettings, run.user_id)
        if settings_row is None:
            raise ResearchError("AI research is not set up any more")
        target_type = cast(ResearchTarget, run.target_type)
        focus = cast(ResearchFocus, run.focus)
        target_id = run.target_id
        row = await load_target(session, target_type, target_id, user)
        require_live(row, entity_label(target_type))
        subject = await subject_of(session, target_type, row)
        user_id = run.user_id
        version = settings_row.updated_at
        try:
            provider = provider_for(settings_row)
        except ResearchError as exc:
            # A key this worker cannot read. Noted below, once the lock is gone.
            unusable: ResearchError | None = exc
        else:
            unusable = None
            run.status = "running"
            await session.commit()
    if unusable is not None:
        await _note(user_id, str(unusable), version)
        raise unusable

    try:
        findings = await research(provider, subject, focus, user_id=user_id, run_id=run_id)
    except ResearchError as exc:
        if not exc.about_one_run:
            await _note(user_id, str(exc), version)
        raise
    # Without a call to the model, its key has not been shown to work.
    if findings.asked:
        await _note(user_id, None, version)

    async with _session_factory() as session:
        run = await _locked_run(session, run_id)
        if run is None:
            return
        user = await session.get(User, run.user_id)
        assert user is not None, "the run goes with its account"
        # Read again: the record may have changed or been archived meanwhile.
        row = await load_target(session, target_type, target_id, user)
        require_live(row, entity_label(target_type))
        run.proposal_count = await stage_findings(
            session, user, target_type, row, focus, findings, run.id
        )
        run.status = "succeeded"
        run.finished_at = datetime.now(UTC)
        await session.commit()


@jobs_app.task(name="run_research", queue=RESEARCH_QUEUE)
async def run_research(*, run_id: str) -> None:
    """Do the research `run_id` asks for and stage what it finds."""
    run = UUID(run_id)
    try:
        await _run(run)
    except ResearchError as exc:
        await _fail(run, str(exc))
    except HTTPException as exc:
        # From the record's own checks: gone, archived, or a change it refuses.
        await _fail(run, exc.detail if isinstance(exc.detail, str) else "The record refused it")
    except asyncio.CancelledError:
        await _fail(run, "Interrupted by a restart; start the research again")
        raise
    except Exception:
        await _fail(run, "Something went wrong")
        raise
    else:
        logger.info("Research run %s finished", run_id)
