"""AI research (#322): a user's provider settings, and the runs they start.

Session only (`current_active_user`): an API token can neither read the
settings nor spend the user's money. The research itself is app/research.py,
run by the worker (app/jobs/research.py).
"""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx2
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from procrastinate.exceptions import ProcrastinateException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_usage import recorded
from app.archive import require_live
from app.auth import current_active_user
from app.auth.throttle import claim_send_now
from app.auth.users import User
from app.config import settings
from app.db import count_rows, get_session
from app.jobs.research import run_research
from app.models.proposal import AgentProposal
from app.models.research import ACTIVE_STATUSES, ResearchRun, ResearchSettings
from app.proposals import entity_label, load_target
from app.research import note_outcome, provider_for, seal
from app.research_client import TEST_LLM_TIMEOUT_SECONDS, ResearchError, check_url
from app.schemas.research import (
    ProviderCheck,
    ResearchRunCreate,
    ResearchRunRead,
    ResearchSettingsRead,
    ResearchSettingsTest,
    ResearchSettingsUpdate,
    ResearchTarget,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/research", tags=["research"])

# An active run this old belongs to a worker that died: it must not keep the
# record blocked.
STALE_AFTER = timedelta(minutes=15)

TEST_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


def _require_server_key() -> None:
    if not settings.research_configured():
        raise HTTPException(
            status_code=503,
            detail="AI research is not set up: RESEARCH_ENCRYPTION_KEY not configured",
        )


def _read(row: ResearchSettings | None) -> ResearchSettingsRead:
    configured = settings.research_configured()
    if row is None:
        return ResearchSettingsRead(configured=configured)
    return ResearchSettingsRead(
        configured=configured,
        api_base_url=row.api_base_url,
        model_name=row.model_name,
        has_api_key=row.api_key_sealed is not None,
        search_provider="tavily" if row.search_provider == "tavily" else "none",
        has_search_api_key=row.search_api_key_sealed is not None,
    )


def _origin(url: str) -> tuple[str, str, int | None]:
    parsed = httpx2.URL(url)
    return parsed.scheme, parsed.host, parsed.port


async def _note_test(
    session: AsyncSession, user_id: UUID, error: str | None, version: datetime
) -> None:
    """Keep the test's result for the System page; never fails the test."""
    try:
        await note_outcome(session, user_id, error, version=version)
        await session.commit()
    except SQLAlchemyError as exc:
        logger.warning("Outcome of the research test not recorded: %s", type(exc).__name__)
        await session.rollback()


@router.get("/settings", response_model=ResearchSettingsRead)
async def get_settings(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ResearchSettingsRead:
    return _read(await session.get(ResearchSettings, user.id))


@router.put("/settings", response_model=ResearchSettingsRead)
async def save_settings(
    body: ResearchSettingsUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ResearchSettingsRead:
    """Save the provider. A key that is left out is kept; "" removes it."""
    _require_server_key()
    try:
        await check_url(body.api_base_url)
    except ResearchError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    row = await session.get(ResearchSettings, user.id)
    if row is None:
        row = ResearchSettings(user_id=user.id)
        session.add(row)
    elif (
        row.api_key_sealed is not None
        and body.api_key is None
        and _origin(row.api_base_url) != _origin(body.api_base_url)
    ):
        # Otherwise whoever holds the session could send the key to their own host.
        raise HTTPException(
            status_code=422,
            detail="The base URL points at another host: enter the API key again, "
            "or remove the settings first",
        )
    row.api_base_url = body.api_base_url
    row.model_name = body.model_name
    row.search_provider = body.search_provider
    # What failed was the old settings.
    row.last_failed_at = None
    row.last_error = None
    if body.api_key is not None:
        row.api_key_sealed = seal(body.api_key) if body.api_key else None
    if body.search_api_key is not None:
        row.search_api_key_sealed = seal(body.search_api_key) if body.search_api_key else None
    if row.search_provider == "tavily" and row.search_api_key_sealed is None:
        raise HTTPException(status_code=422, detail="Tavily needs a search API key")
    await session.commit()
    return _read(row)


@router.delete("/settings", status_code=204)
async def delete_settings(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Response:
    """Forget the provider and both keys."""
    row = await session.get(ResearchSettings, user.id)
    if row is not None:
        await session.delete(row)
        await session.commit()
    return Response(status_code=204)


@router.post("/settings/test", response_model=ResearchSettingsTest)
async def test_settings(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ResearchSettingsTest:
    """Try the saved settings: one tiny request to the LLM, one search. At most
    one test a minute."""
    _require_server_key()
    row = await session.get(ResearchSettings, user.id)
    if row is None:
        raise HTTPException(status_code=409, detail="RESEARCH_NOT_CONFIGURED")
    wait = await claim_send_now("research-test", user.id)
    if wait is not None:
        raise HTTPException(
            status_code=429, detail="TEST_TOO_SOON", headers={"Retry-After": str(wait)}
        )
    version = row.updated_at
    # Ends the read transaction: the database connection must not be held
    # through the slow calls below.
    await session.commit()
    try:
        provider = provider_for(row, llm_timeout=TEST_LLM_TIMEOUT_SECONDS)
    except ResearchError as exc:
        failed = ProviderCheck(ok=False, error=str(exc))
        searches = row.search_provider == "tavily"
        await _note_test(session, user.id, str(exc), version)
        return ResearchSettingsTest(llm=failed, search=failed if searches else None)
    try:
        async with recorded(
            user_id=user.id, feature="research_test", provider=provider.host, model=provider.model
        ) as call:
            await provider.client.complete_json(
                [{"role": "user", "content": "Connection test. Answer with ok set to true."}],
                TEST_SCHEMA,
                call,
            )
        llm = ProviderCheck(ok=True)
    except ResearchError as exc:
        llm = ProviderCheck(ok=False, error=str(exc))
    search = None
    if provider.searches:
        try:
            await provider.client.search("tinyCRM connection test")
            search = ProviderCheck(ok=True)
        except ResearchError as exc:
            search = ProviderCheck(ok=False, error=str(exc))
    error = llm.error or (search.error if search else None)
    await _note_test(session, user.id, error, version)
    return ResearchSettingsTest(llm=llm, search=search)


@router.post("/runs", response_model=ResearchRunRead, status_code=202)
async def start_run(
    body: ResearchRunCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ResearchRun:
    """Queue research on a contact or organization. One run per record at a time."""
    _require_server_key()
    row = await load_target(session, body.target_type, body.target_id, user)
    require_live(row, entity_label(body.target_type))
    if body.focus == "executives" and body.target_type != "organization":
        raise HTTPException(status_code=422, detail="Only an organization has executives")
    if await session.get(ResearchSettings, user.id) is None:
        raise HTTPException(status_code=409, detail="RESEARCH_NOT_CONFIGURED")
    active = await session.scalar(
        select(ResearchRun)
        .where(
            ResearchRun.user_id == user.id,
            ResearchRun.target_type == body.target_type,
            ResearchRun.target_id == body.target_id,
            ResearchRun.status.in_(ACTIVE_STATUSES),
        )
        .with_for_update()
    )
    if active is not None:
        if active.created_at > datetime.now(UTC) - STALE_AFTER:
            raise HTTPException(status_code=409, detail="RESEARCH_ALREADY_RUNNING")
        active.status = "failed"
        active.error = "The run never finished; the worker may have stopped"
        active.finished_at = datetime.now(UTC)
        # Before the insert, which the one-active-run index would refuse.
        await session.flush()
    run = ResearchRun(
        user_id=user.id,
        target_type=body.target_type,
        target_id=body.target_id,
        focus=body.focus,
    )
    session.add(run)
    try:
        # Committed before deferring: the worker may take the job at once.
        await session.commit()
    except IntegrityError:
        raise HTTPException(status_code=409, detail="RESEARCH_ALREADY_RUNNING") from None
    await session.refresh(run)
    try:
        await run_research.defer_async(run_id=str(run.id))
    except ProcrastinateException as exc:
        logger.error("Research run %s not queued: %s", run.id, type(exc).__name__)
        run.status = "failed"
        run.error = "The job queue could not be reached"
        run.finished_at = datetime.now(UTC)
        await session.commit()
        raise HTTPException(status_code=503, detail="QUEUE_UNAVAILABLE") from None
    return run


@router.get("/runs/latest", response_model=ResearchRunRead | None)
async def latest_run(
    target_type: ResearchTarget = Query(),
    target_id: UUID = Query(),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> ResearchRunRead | None:
    """The newest run for this record, or null."""
    await load_target(session, target_type, target_id, user)
    run: ResearchRun | None = await session.scalar(
        select(ResearchRun)
        .where(
            ResearchRun.user_id == user.id,
            ResearchRun.target_type == target_type,
            ResearchRun.target_id == target_id,
        )
        .order_by(ResearchRun.created_at.desc(), ResearchRun.id)
        .limit(1)
    )
    if run is None:
        return None
    pending = select(AgentProposal).where(
        AgentProposal.user_id == user.id,
        AgentProposal.status == "pending",
        AgentProposal.research_run_id == run.id,
    )
    read = ResearchRunRead.model_validate(run)
    read.pending_count = await count_rows(session, pending)
    return read
