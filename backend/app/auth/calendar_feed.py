"""The calendar feed token (T22, #132): one private `.ics` URL per user.

The design is in app/auth/sessions.py ("Not a session"); in short:

  * one random token per user (`secrets.token_urlsafe(32)`) in the feed URL's
    path, stored only as its SHA-256. It is 256 bits of randomness, not a
    password, so neither a slow hash nor a keyed one adds anything — and unlike
    an API token, rotating JWT_SECRET leaves every subscription working;
  * accepted by `GET /calendar/{token}.ics` (app/routers/calendar.py) alone.
    `current_active_user` and `current_token_user` do not know it, so it is
    never a bearer for anything;
  * read-only by construction: that route serves the feed and nothing else;
  * lives until replaced. "Reset link" replaces it, "Turn off" deletes it, and
    a password *reset* deletes it (app/auth/users.py). A password *change*
    leaves it, so a routine change does not break every calendar subscription.

One row per user, keyed by the user: a new token replaces the old one rather
than adding a second.
"""

import hashlib
import secrets
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CalendarFeed(Base):
    """A user's feed token. Deleted, not flagged, when the feed is turned off."""

    __tablename__ = "calendar_feeds"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    # SHA-256 hex of the raw token; the raw token is never stored.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def new_feed_token() -> str:
    return secrets.token_urlsafe(32)


def hash_feed_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


async def find_feed(db: AsyncSession, raw: str) -> CalendarFeed | None:
    """The feed `raw` names, if it is still the current one."""
    feed: CalendarFeed | None = await db.scalar(
        select(CalendarFeed).where(CalendarFeed.token_hash == hash_feed_token(raw))
    )
    return feed


async def delete_feed(db: AsyncSession, user_id: UUID) -> None:
    """Turn the feed of `user_id` off; its URL answers 404 from now on."""
    await db.execute(delete(CalendarFeed).where(CalendarFeed.user_id == user_id))
    await db.commit()
