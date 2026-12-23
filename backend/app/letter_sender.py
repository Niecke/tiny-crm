"""The sender of a letter (#591): the company settings plus the letter owner's
own data, and the one-time seed of both from the deprecated LETTER_SENDER."""

import asyncio
import logging
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import User
from app.config import LetterSender, settings
from app.db import _session_factory, one_at_a_time
from app.letter_pdf import PrivacyOverrides
from app.models.letter_sender import CompanySettings, UserLetterSender
from app.schemas.letter_sender import CompanySettingsRead, UserLetterSenderRead

logger = logging.getLogger(__name__)

SEED_TIMEOUT_SECONDS = 10

NO_COMPANY = (
    "PDF download is not set up: an admin must fill in the company data under Account → Company"
)
NO_PERSONAL = (
    "PDF download is not set up for you: fill in your sender data under Account → Letter sender"
)

PERSONAL_FIELDS = tuple(UserLetterSenderRead.model_fields)
# The company's part of `LetterSender`: the notice overrides are not in it.
COMPANY_FIELDS = tuple(f for f in LetterSender.model_fields if f not in PERSONAL_FIELDS)


class SenderMissing(Exception):
    """The company or the user has not filled in their data yet."""


async def load_sender(
    session: AsyncSession, user_id: UUID
) -> tuple[LetterSender, PrivacyOverrides]:
    """What `user_id`'s letters are printed with. Raises `SenderMissing`."""
    company = await session.get(CompanySettings, 1)
    if company is None:
        raise SenderMissing(NO_COMPANY)
    personal = await session.get(UserLetterSender, user_id)
    if personal is None:
        raise SenderMissing(NO_PERSONAL)
    sender = LetterSender(
        **CompanySettingsRead.model_validate(company).model_dump(include=set(COMPANY_FIELDS)),
        **UserLetterSenderRead.model_validate(personal).model_dump(),
    )
    overrides = PrivacyOverrides(
        url=company.datenschutz_url,
        text_de=company.datenschutz_hinweis,
        text_en=company.datenschutz_hinweis_en,
    )
    return sender, overrides


async def _seed_user(session: AsyncSession, email: str) -> User | None:
    """The one account LETTER_SENDER's person is. Never all of them: every
    letter carrying the same name is what #591 fixes."""
    users = list(
        (await session.execute(select(User).where(User.is_active.is_(True))))  # type: ignore[attr-defined]
        .scalars()
        .all()
    )
    wanted = email.strip().lower()
    for matches in (
        [u for u in users if u.email.lower() == wanted],
        [u for u in users if u.is_superuser],
        users,
    ):
        if len(matches) == 1:
            return matches[0]
    return None


async def seed_from_settings(session: AsyncSession) -> None:
    """Fill the empty tables from LETTER_SENDER, each on its own, values as
    they are. A table with a row is never touched."""
    sender = settings.letter_sender
    if sender is None:
        return
    # Several API replicas start side by side.
    await one_at_a_time(session, "letter-sender-seed")
    seeded = []
    if await session.scalar(select(CompanySettings.id).limit(1)) is None:
        company = sender.model_dump(include=set(COMPANY_FIELDS))
        # Unless it names an owner, its one person is the company's owner too.
        company["firmeninhaber"] = sender.firmeninhaber or sender.inhaber
        session.add(CompanySettings(id=1, **company))
        seeded.append("the company settings")
    if await session.scalar(select(UserLetterSender.user_id).limit(1)) is None:
        user = await _seed_user(session, sender.email)
        if user is None:
            logger.warning(
                "LETTER_SENDER: no single account to give the personal data to; "
                "each user fills it in under Account → Letter sender"
            )
        else:
            session.add(
                UserLetterSender(user_id=user.id, **sender.model_dump(include=set(PERSONAL_FIELDS)))
            )
            seeded.append(f"the letter sender of user {user.id}")
    await session.commit()
    if seeded:
        logger.info("Seeded from LETTER_SENDER: %s", ", ".join(seeded))
    logger.warning(
        "LETTER_SENDER is deprecated and ignored once the tables have data; "
        "edit the data under Account → Company and Account → Letter sender"
    )


async def seed_at_startup() -> None:
    """`seed_from_settings`, never in the way of the API starting.

    On a fresh chart install the schema arrives only once the backend is Ready,
    so failing here would deadlock the install (#461). The next start seeds.
    """
    if settings.letter_sender is None:
        return
    try:
        async with asyncio.timeout(SEED_TIMEOUT_SECONDS):
            async with _session_factory() as session:
                await seed_from_settings(session)
    # A refused connect (server starting up, too many clients) is not wrapped
    # by SQLAlchemy.
    except (SQLAlchemyError, OSError, asyncpg.PostgresError, asyncpg.InterfaceError) as exc:
        # The type only: the message of a database error can quote the values.
        logger.warning(
            "Could not seed from LETTER_SENDER (%s), will try again at the next start",
            type(exc).__name__,
        )
