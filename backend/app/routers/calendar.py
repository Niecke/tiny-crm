"""The calendar feed itself: `GET /calendar/{token}.ics` (#132).

The token in the path is the only credential this route takes, and this route
is the only one that takes it (app/auth/calendar_feed.py). A bearer token or
cookie is ignored. Every miss — an unknown, replaced or deleted token, or an
inactive user — is a 404, so the answer says nothing about which it was.

Left out of the OpenAPI schema: the path holds a secret, and the answer is not
JSON. The access log redacts the path (app/access_log.py).
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import live
from app.auth.calendar_feed import find_feed
from app.auth.users import User
from app.calendar_feed import render_feed
from app.db import get_session
from app.models.interaction import Interaction

router = APIRouter(tags=["calendar"])

# `last_used_at` is written at most this often, so a calendar polling the feed
# is not a write per fetch. The same resolution as an API token's.
LAST_USED_RESOLUTION = timedelta(seconds=60)
# What the feed covers, around now. Enough for the recent past and everything
# planned; older history stays in the CRM.
WINDOW_PAST = timedelta(days=90)
WINDOW_FUTURE = timedelta(days=365)


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not found")


@router.get("/calendar/{token}.ics", include_in_schema=False)
async def calendar_feed(token: str, db: AsyncSession = Depends(get_session)) -> Response:
    feed = await find_feed(db, token)
    if feed is None:
        raise _not_found()
    user = await db.get(User, feed.user_id)
    if user is None or not user.is_active:
        raise _not_found()

    now = datetime.now(UTC)
    if feed.last_used_at is None or now - feed.last_used_at > LAST_USED_RESOLUTION:
        feed.last_used_at = now
        await db.commit()

    interactions = await db.scalars(
        select(Interaction)
        .where(
            Interaction.user_id == user.id,
            live(Interaction),
            Interaction.occurred_at >= now - WINDOW_PAST,
            Interaction.occurred_at <= now + WINDOW_FUTURE,
        )
        .order_by(Interaction.occurred_at, Interaction.id)
    )
    return Response(
        content=render_feed(interactions),
        media_type="text/calendar; charset=utf-8",
        headers={"Cache-Control": "private, max-age=300"},
    )
