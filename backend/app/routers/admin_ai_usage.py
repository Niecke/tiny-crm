"""GET /admin/ai-usage — the installation's AI usage, per user (#701).

For superusers only.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_usage import tenant_usage
from app.auth import current_superuser
from app.db import get_session
from app.schemas.ai_usage import TenantUsageMonth

router = APIRouter(
    prefix="/admin/ai-usage", tags=["admin"], dependencies=[Depends(current_superuser)]
)


@router.get("", response_model=list[TenantUsageMonth])
async def read_tenant_ai_usage(
    months: int = Query(12, ge=1, le=24), session: AsyncSession = Depends(get_session)
) -> list[TenantUsageMonth]:
    """Every user's usage per month, newest first."""
    return await tenant_usage(session, datetime.now(UTC), months)
