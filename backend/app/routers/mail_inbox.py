"""Turn the signed-in user's mail inbox on, replace its address, or turn it off (#463).

Session only (`current_active_user`): an API token cannot manage it. The mail
itself arrives at app/routers/inbound_mail.py; the design is in
app/auth/mail_inbox.py.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_active_user
from app.auth.mail_inbox import MailInbox, delete_inbox, hash_inbox_token, new_inbox_token
from app.auth.sessions import lock_open_session
from app.auth.users import User, current_session_id
from app.config import settings
from app.db import get_session
from app.email_match import normalize_email
from app.schemas.mail_inbox import (
    ForwardingConfirmation,
    MailInboxCreated,
    MailInboxStatus,
    MailInboxUpdate,
)

router = APIRouter(prefix="/users/me/mail-inbox", tags=["users"])


FORWARDING_SHOWN_FOR = timedelta(hours=24)


def _forwarding(inbox: MailInbox) -> ForwardingConfirmation | None:
    received = inbox.forwarding_received_at
    if received is None or datetime.now(UTC) - received >= FORWARDING_SHOWN_FOR:
        return None
    return ForwardingConfirmation(
        code=inbox.forwarding_code, link=inbox.forwarding_link, received_at=received
    )


def _status(inbox: MailInbox | None) -> MailInboxStatus:
    configured = not settings.missing_inbound_mail_settings()
    if inbox is None:
        return MailInboxStatus(configured=configured, enabled=False)
    return MailInboxStatus(
        configured=configured,
        enabled=True,
        senders=inbox.senders,
        created_at=inbox.created_at,
        last_used_at=inbox.last_used_at,
        forwarding=_forwarding(inbox),
    )


@router.get("", response_model=MailInboxStatus)
async def read_mail_inbox(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> MailInboxStatus:
    """Whether the inbox is on, from which addresses it files, and when it was used."""
    return _status(await session.get(MailInbox, user.id))


@router.post("", response_model=MailInboxCreated, status_code=status.HTTP_201_CREATED)
async def create_mail_inbox(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
    session_id: UUID = Depends(current_session_id),
) -> MailInboxCreated:
    """Turn the inbox on, or replace its address. The old one files nothing from now on.

    The address is in this response and nowhere else, ever.
    """
    if missing := settings.missing_inbound_mail_settings():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inbound mail is not configured; set " + ", ".join(missing),
        )
    # Re-check the session under a row lock so a concurrent password reset
    # cannot delete the inbox before this one is committed.
    if not await lock_open_session(session, session_id, user.id):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    old = await session.get(MailInbox, user.id)
    senders = list(old.senders) if old else []
    await session.execute(delete(MailInbox).where(MailInbox.user_id == user.id))
    raw = new_inbox_token()
    inbox = MailInbox(user_id=user.id, token_hash=hash_inbox_token(raw), senders=senders)
    session.add(inbox)
    await session.commit()
    await session.refresh(inbox)
    return MailInboxCreated(
        address=f"{raw}@{settings.inbound_mail_domain}", created_at=inbox.created_at
    )


@router.patch("", response_model=MailInboxStatus)
async def update_mail_inbox(
    body: MailInboxUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> MailInboxStatus:
    """Replace the list of other addresses the user sends from."""
    inbox = await session.get(MailInbox, user.id)
    if inbox is None:
        raise HTTPException(status_code=404, detail="Mail inbox is off")
    inbox.senders = list(dict.fromkeys(normalize_email(sender) for sender in body.senders))
    await session.commit()
    return _status(inbox)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mail_inbox(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Response:
    """Turn the inbox off. Turning off an inbox that is off is not an error."""
    await delete_inbox(session, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
