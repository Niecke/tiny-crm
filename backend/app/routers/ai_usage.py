"""GET /ai-usage — what the signed-in user's AI requests used (#701).

Session only (`current_active_user`): an API token cannot read it.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_usage import user_usage
from app.auth import current_active_user
from app.auth.users import User
from app.db import get_session
from app.schemas.ai_usage import UsageMonth

router = APIRouter(prefix="/ai-usage", tags=["ai-usage"])


@router.get("", response_model=list[UsageMonth])
async def read_ai_usage(
    months: int = Query(12, ge=1, le=24),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> list[UsageMonth]:
    """The user's own usage per month, newest first."""
    return await user_usage(session, user.id, datetime.now(UTC), months)
