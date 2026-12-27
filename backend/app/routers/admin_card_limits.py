"""GET|PUT /admin/card-limits — the limits on business-card scanning (#630).

For superusers only: they guard the installation's API bill and database, not
one user's rows.
"""

from dataclasses import asdict

from fastapi import APIRouter, Depends
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_superuser
from app.card_limits import Limits, card_limits
from app.config import settings
from app.db import get_session
from app.models.card_limits import CardLimits
from app.schemas.card_limits import CardLimitsRead, CardLimitsUpdate

router = APIRouter(
    prefix="/admin/card-limits", tags=["admin"], dependencies=[Depends(current_superuser)]
)


def _read(limits: Limits) -> CardLimitsRead:
    return CardLimitsRead(**asdict(limits), window_seconds=settings.rate_limit_window_seconds)


@router.get("", response_model=CardLimitsRead)
async def read_card_limits(session: AsyncSession = Depends(get_session)) -> CardLimitsRead:
    """The limits in force: the saved ones, else the defaults."""
    return _read(await card_limits(session))


@router.put("", response_model=CardLimitsRead)
async def put_card_limits(
    body: CardLimitsUpdate, session: AsyncSession = Depends(get_session)
) -> CardLimitsRead:
    """Replace the limits. They apply from the next request. The last save wins."""
    values = body.model_dump()
    stmt = insert(CardLimits).values(id=1, **values)
    await session.execute(stmt.on_conflict_do_update(index_elements=[CardLimits.id], set_=values))
    await session.commit()
    return _read(Limits(**values))
