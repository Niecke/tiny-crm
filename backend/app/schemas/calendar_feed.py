from datetime import datetime

from pydantic import BaseModel, Field


class CalendarFeedStatus(BaseModel):
    """Whether the caller's feed is on. Never carries the token."""

    enabled: bool
    created_at: datetime | None = None
    last_used_at: datetime | None = None


class CalendarFeedCreated(BaseModel):
    """The only response that ever carries the feed token."""

    token: str = Field(description="The raw feed token. Shown once; only its hash is kept.")
    path: str = Field(
        description="The feed's path on the API, `/calendar/<token>.ics`. Shown once."
    )
    created_at: datetime
