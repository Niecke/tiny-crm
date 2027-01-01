"""Sending a mail to a contact (#625); the sending is app/mail_sending.py.

For the signed-in user only: not offered to the agent API or as a proposal.
"""

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_active_user
from app.auth.users import User
from app.config import settings
from app.db import get_session
from app.gmail_client import GmailClient, SendUncertain, get_gmail_client
from app.google_client import GoogleError, PeopleClient, get_people_client
from app.mail_sending import SentNotFiled, send_to_contact
from app.models.contact import Contact
from app.ratelimit import limit_per_user
from app.schemas.contact_mail import ContactMailCreate
from app.schemas.interaction import InteractionRead

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/contacts", tags=["contacts"])


@router.post(
    "/{contact_id}/mail",
    response_model=InteractionRead,
    status_code=201,
    dependencies=[Depends(limit_per_user("mail_sends", "rate_limit_mail_sends"))],
)
async def send_contact_mail(
    contact_id: UUID,
    body: ContactMailCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
    people: PeopleClient | None = Depends(get_people_client),
    gmail: GmailClient = Depends(get_gmail_client),
) -> InteractionRead:
    """Send a plain-text mail from the connected Google address to one of the
    contact's own addresses, and file it as an outbound email interaction."""
    contact = await session.get(Contact, contact_id)
    if contact is None or contact.user_id != user.id:
        raise HTTPException(status_code=404, detail="Contact not found")
    if people is None:
        missing = ", ".join(settings.missing_google_settings())
        raise HTTPException(
            status_code=503, detail=f"Sending mail is not set up: {missing} not configured"
        )
    user_id = user.id
    try:
        interaction = await send_to_contact(session, user, contact, body, people, gmail)
    except SendUncertain as exc:
        logger.warning("Google did not confirm a mail of user %s: %s", user_id, exc)
        raise HTTPException(
            status_code=502,
            detail="Google did not confirm the mail. Check the Sent folder in Gmail "
            "before sending it again.",
        ) from None
    except GoogleError as exc:
        logger.warning("Sending a mail of user %s failed: %s", user_id, exc)
        raise HTTPException(status_code=502, detail=f"The mail was not sent: {exc}") from None
    except SentNotFiled:
        raise HTTPException(
            status_code=502,
            detail="The mail was sent, but could not be filed here. Do not send it "
            "again; it is in the Sent folder in Gmail.",
        ) from None
    await session.refresh(interaction)
    return InteractionRead.model_validate(interaction)
