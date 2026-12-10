"""GET /admin/jobs — is the worker alive, and what failed (#207).

Read-only and for superusers: the queue belongs to the installation, not to one
user's rows. The queries live in app/jobs/status.py.
"""

from fastapi import APIRouter, Depends, Query
from procrastinate.jobs import Status
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_superuser
from app.db import get_session
from app.jobs.status import jobs_summary, list_jobs
from app.schemas.admin_jobs import JobRead, JobsSummary

router = APIRouter(prefix="/admin/jobs", tags=["admin"], dependencies=[Depends(current_superuser)])


@router.get("/summary", response_model=JobsSummary)
async def get_jobs_summary(session: AsyncSession = Depends(get_session)) -> JobsSummary:
    """Counts per queue and the workers' heartbeats.

    A queue is listed once it has a job waiting, running or failed, or one that
    succeeded in the last 24 hours.
    """
    return await jobs_summary(session)


@router.get("", response_model=list[JobRead])
async def get_jobs(
    status: Status = Query(default=Status.FAILED),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
) -> list[JobRead]:
    """Jobs in one status, the most recently finished first. Never their arguments."""
    return await list_jobs(session, status, limit)
