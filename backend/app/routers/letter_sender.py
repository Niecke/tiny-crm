"""GET|PUT /users/me/letter-sender — what the signed-in user's letters are
signed with (#591). Session only, like the rest of /users/me."""

from fastapi import APIRouter, Depends
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_active_user
from app.auth.users import User
from app.db import get_session
from app.models.letter_sender import UserLetterSender
from app.schemas.letter_sender import UserLetterSenderRead, UserLetterSenderUpdate

router = APIRouter(prefix="/users/me/letter-sender", tags=["users"])


@router.get("", response_model=UserLetterSenderRead | None)
async def read_letter_sender(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> UserLetterSender | None:
    """The user's sender data, or null when nothing is saved yet."""
    return await session.get(UserLetterSender, user.id)


@router.put("", response_model=UserLetterSenderRead)
async def put_letter_sender(
    body: UserLetterSenderUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> UserLetterSender:
    """Replace the user's sender data. The last save wins."""
    values = body.model_dump()
    user_id = user.id
    stmt = insert(UserLetterSender).values(user_id=user_id, **values)
    await session.execute(
        stmt.on_conflict_do_update(index_elements=[UserLetterSender.user_id], set_=values)
    )
    await session.commit()
    return await session.get_one(UserLetterSender, user_id)
