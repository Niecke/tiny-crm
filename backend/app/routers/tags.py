"""Unique tags across active, or archived, records (#290)."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Select, func, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import archived_is
from app.auth import current_active_user
from app.auth.users import User
from app.db import get_session
from app.models.contact import Contact
from app.models.document import Document
from app.models.interaction import Interaction
from app.models.task import Task

router = APIRouter(prefix="/tags", tags=["tags"])


def _tag_query(model: Any, user_id: UUID, archived: bool) -> Select[tuple[str]]:
    return select(func.unnest(model.tags).label("tag")).where(
        model.user_id == user_id,
        archived_is(model, archived),
        func.cardinality(model.tags) > 0,
    )


@router.get("", response_model=list[str])
@router.get("/", response_model=list[str], include_in_schema=False)
async def list_tags(
    # The archive views filter archived records, so they need archived tags (#15).
    archived: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> list[str]:
    """All distinct tags in use across non-archived records, or archived ones."""
    u = union(
        _tag_query(Contact, user.id, archived),
        _tag_query(Task, user.id, archived),
        _tag_query(Interaction, user.id, archived),
        _tag_query(Document, user.id, archived),
    ).subquery()

    q = (
        select(u.c.tag)
        .where(u.c.tag.is_not(None), u.c.tag != "")
        .order_by(func.lower(u.c.tag).asc(), u.c.tag.asc())
    )
    result = await session.execute(q)
    return list(result.scalars().all())
