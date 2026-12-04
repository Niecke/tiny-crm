"""Turn the signed-in user's calendar feed on, reset its link, or turn it off (#132).

Session only (`current_active_user`): neither a feed token nor an API token can
manage the feed. The feed itself is served by app/routers/calendar.py; the
design is in app/auth/calendar_feed.py.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_active_user
from app.auth.calendar_feed import CalendarFeed, delete_feed, hash_feed_token, new_feed_token
from app.auth.sessions import lock_open_session
from app.auth.users import User, current_session_id
from app.db import get_session
from app.schemas.calendar_feed import CalendarFeedCreated, CalendarFeedStatus

router = APIRouter(prefix="/users/me/calendar-feed", tags=["users"])


@router.get("", response_model=CalendarFeedStatus)
async def read_calendar_feed(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> CalendarFeedStatus:
    """Whether the feed is on, and when it was made and last fetched."""
    feed = await session.get(CalendarFeed, user.id)
    if feed is None:
        return CalendarFeedStatus(enabled=False)
    return CalendarFeedStatus(
        enabled=True, created_at=feed.created_at, last_used_at=feed.last_used_at
    )


@router.post("", response_model=CalendarFeedCreated, status_code=status.HTTP_201_CREATED)
async def create_calendar_feed(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
    session_id: UUID = Depends(current_session_id),
) -> CalendarFeedCreated:
    """Turn the feed on, or replace its link. The old link stops working at once.

    The token is in this response and nowhere else, ever.
    """
    # Re-check the session under a row lock so a concurrent password reset
    # cannot delete the feed before this one is committed.
    if not await lock_open_session(session, session_id, user.id):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    raw = new_feed_token()
    await session.execute(delete(CalendarFeed).where(CalendarFeed.user_id == user.id))
    feed = CalendarFeed(user_id=user.id, token_hash=hash_feed_token(raw))
    session.add(feed)
    await session.commit()
    await session.refresh(feed)
    return CalendarFeedCreated(token=raw, path=f"/calendar/{raw}.ics", created_at=feed.created_at)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_calendar_feed(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Response:
    """Turn the feed off. Turning off a feed that is off is not an error."""
    await delete_feed(session, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
