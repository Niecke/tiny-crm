from datetime import datetime

from pydantic import BaseModel, EmailStr, Field

MAX_SENDERS = 10


class MailInboxStatus(BaseModel):
    """Whether the caller's inbox is on. Never carries the address."""

    configured: bool = Field(description="Whether this instance can receive mail at all.")
    enabled: bool
    senders: list[str] = Field(
        default=[], description="Other own addresses; the account email always counts."
    )
    created_at: datetime | None = None
    last_used_at: datetime | None = None


class MailInboxCreated(BaseModel):
    """The only response that ever carries the inbox address."""

    address: str = Field(description="The address to BCC. Shown once; only a hash is kept.")
    created_at: datetime


class MailInboxUpdate(BaseModel):
    senders: list[EmailStr] = Field(max_length=MAX_SENDERS)
