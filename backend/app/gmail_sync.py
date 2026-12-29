"""Reading a user's Gmail (#622): what the google-sync CronJob runs after the
contacts. Which mail becomes an interaction is app/mail_filing.py.

**One run** per user, under its own advisory lock:

1. Trade the refresh token of the Google connection for an access token.
2. New mail: everything Gmail added since the stored history cursor. The first
   run only takes the cursor. An expired one is replaced first, then the time
   since the last good run is searched.
3. Earlier mail: every live contact's address that has no
   `google_mail_backfills` row yet is searched, BACKFILL_DAYS back. Contacts are
   written in too many places to hook each, so the run compares instead.

Commits after each mail; the claim in `inbound_mails` is what keeps a mail from
being filed twice. The cursor is stored only once its mails are done, so a
failure means they are read again, not lost.

**Failure is loud**, as for the contacts: the reason goes to `last_error` and
the exception propagates, so the CronJob's run fails. Nothing here logs an
address, a subject or a body.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.archive import live
from app.auth.users import User
from app.db import try_one_at_a_time
from app.email_match import normalize_email
from app.gmail_client import GmailClient, HistoryExpired
from app.google_client import GoogleAuthError, GoogleError, PeopleClient
from app.google_sync import NotConnected, SyncBusy, describe, unseal
from app.mail_filing import file_message
from app.models.contact import Contact
from app.models.google import GoogleAccount
from app.models.google_mail import GoogleMailBackfill, GoogleMailSync

logger = logging.getLogger(__name__)

# How far back a new address is searched: the two years outreach is retained
# (GDPR.md, section 3).
BACKFILL_DAYS = 730
# After this long a run starts no further address; the next run goes on.
BACKFILL_SECONDS = 600
# An access token lasts an hour, and a large catch-up takes longer.
ACCESS_SECONDS = 2700

# These would change the meaning of a Gmail query, so an address holding one is
# never put into one.
_UNSEARCHABLE = re.compile(r"""[\s"'{}()]""")

_clock = time.monotonic


class _TurnedOff(Exception):
    """Reading was turned off, or Google disconnected, during the run; it may
    be on again since, for this or another account."""


def searchable(address: str) -> bool:
    return "@" in address and not _UNSEARCHABLE.search(address)


def lock_key(user_id: UUID) -> str:
    return f"gmail-sync:{user_id}"


async def contact_addresses(session: AsyncSession, user_id: UUID) -> set[tuple[UUID, str]]:
    """Every live contact with each of its addresses, normalized."""
    rows = await session.execute(
        select(Contact.id, Contact.email, Contact.email_secondary).where(
            Contact.user_id == user_id, live(Contact)
        )
    )
    return {
        (contact_id, address)
        for contact_id, *emails in rows
        for address in (normalize_email(email or "") for email in emails)
        if address
    }


async def _finished(session: AsyncSession, user_id: UUID) -> set[tuple[UUID, str]]:
    rows = await session.execute(
        select(GoogleMailBackfill.contact_id, GoogleMailBackfill.address).where(
            GoogleMailBackfill.user_id == user_id
        )
    )
    return {(contact_id, address) for contact_id, address in rows}


async def backfill_pending(session: AsyncSession, user_id: UUID) -> int:
    """How many addresses still wait for their earlier mail."""
    pending = await contact_addresses(session, user_id) - await _finished(session, user_id)
    return len({address for _, address in pending if searchable(address)})


class _Run:
    def __init__(
        self,
        session: AsyncSession,
        user: User,
        sync: GoogleMailSync,
        gmail: GmailClient,
        refresh: Callable[[], Awaitable[str]],
        access: str,
        own: set[str],
    ) -> None:
        self.session = session
        self.user = user
        self.sync = sync
        # What the run started with: turned off and on again is another row.
        self.instance = (sync.account_id, sync.created_at)
        self.gmail = gmail
        self.refresh = refresh
        self.access = access
        self.access_since = _clock()
        self.own = own
        self.filed = 0

    async def still_on(self) -> None:
        """Stop the run unless reading is as it started. The row is locked, so
        it stays that way until the commit."""
        # Not flushed: a new cursor must not reach a replacement's row.
        with self.session.no_autoflush:
            on = await self.session.scalar(
                select(GoogleMailSync.user_id)
                .where(
                    GoogleMailSync.user_id == self.user.id,
                    GoogleMailSync.account_id == self.instance[0],
                    GoogleMailSync.created_at == self.instance[1],
                )
                .with_for_update(read=True)
            )
        if on is None:
            raise _TurnedOff

    async def checkpoint(self) -> None:
        """Commit what is done so far, then take the run's lock again."""
        await self.still_on()
        await self.session.commit()
        if not await try_one_at_a_time(self.session, lock_key(self.user.id)):
            raise GoogleError("Another run of mail reading started meanwhile — it carries on")
        if _clock() - self.access_since > ACCESS_SECONDS:
            self.access = await self.refresh()
            self.access_since = _clock()

    async def file(self, message_id: str, contact: UUID | None = None) -> None:
        self.filed += await file_message(
            self.session,
            self.user,
            self.own,
            self.gmail,
            self.access,
            message_id,
            contact=contact,
        )
        await self.checkpoint()

    async def new_mail(self) -> None:
        cursor = self.sync.history_id
        if cursor is None:
            self.sync.history_id = await self.gmail.profile_history_id(self.access)
            await self.checkpoint()
            return
        try:
            added = await self.gmail.added_since(self.access, cursor)
            message_ids, newest = added.message_ids, added.history_id
        except HistoryExpired:
            logger.info("Gmail history of user %s expired; searching instead", self.user.id)
            # Taken before the search, so nothing falls between the two.
            newest = await self.gmail.profile_history_id(self.access)
            since = (self.sync.last_synced_at or self.sync.created_at) - timedelta(days=1)
            message_ids = await self.gmail.search(self.access, f"after:{int(since.timestamp())}")
        for message_id in message_ids:
            await self.file(message_id)
        self.sync.history_id = newest
        await self.checkpoint()

    async def backfill(self) -> None:
        started = _clock()
        wanted = await contact_addresses(self.session, self.user.id)
        finished = await _finished(self.session, self.user.id)
        # An address that left its contact is searched again if it comes back.
        if stale := finished - wanted:
            await self.session.execute(
                delete(GoogleMailBackfill).where(
                    tuple_(GoogleMailBackfill.contact_id, GoogleMailBackfill.address).in_(
                        list(stale)
                    )
                )
            )
            await self.checkpoint()
        after = int((datetime.now(UTC) - timedelta(days=BACKFILL_DAYS)).timestamp())
        unusable = 0
        for contact_id, address in sorted(wanted - finished):
            if address not in self.own:
                if not searchable(address):
                    unusable += 1
                    continue
                if _clock() - started > BACKFILL_SECONDS:
                    logger.info(
                        "Back-fill of user %s goes on in the next run: time is up", self.user.id
                    )
                    break
                query = f"{{from:{address} to:{address} cc:{address} bcc:{address}}} after:{after}"
                for message_id in await self.gmail.search(self.access, query):
                    await self.file(message_id, contact_id)
            # An own address is done without a search: its mail is not a contact's.
            await self.session.execute(
                insert(GoogleMailBackfill)
                .values(contact_id=contact_id, address=address, user_id=self.user.id)
                .on_conflict_do_nothing()
            )
            await self.checkpoint()
        if unusable:
            logger.info(
                "Back-fill of user %s left out %d address(es) no search can name",
                self.user.id,
                unusable,
            )


async def sync_mail(
    session: AsyncSession, user_id: UUID, people: PeopleClient, gmail: GmailClient
) -> None:
    """Read one user's new and earlier mail; see the module."""
    if not await try_one_at_a_time(session, lock_key(user_id)):
        raise SyncBusy
    sync = await session.get(GoogleMailSync, user_id)
    if sync is None:
        raise NotConnected
    account = await session.get(GoogleAccount, sync.account_id)
    user = await session.get(User, user_id)
    assert account is not None and user is not None, "the row cascades with both"
    instance = (sync.account_id, sync.created_at)

    try:
        refresh_token = unseal(account.refresh_token_sealed)
        if refresh_token is None:
            raise GoogleAuthError(
                "The stored Google authorization cannot be read (was "
                "GOOGLE_TOKEN_ENCRYPTION_KEY changed?) — reconnect Google"
            )
        access = await people.refresh(refresh_token)
        own = {
            normalize_email(address)
            for address in (*await gmail.own_addresses(access), account.email, user.email)
        }
        run = _Run(session, user, sync, gmail, lambda: people.refresh(refresh_token), access, own)
        await run.new_mail()
        await run.backfill()
        await run.still_on()
    except _TurnedOff:
        await session.rollback()
        logger.info("Mail reading of user %s was turned off or replaced during the run", user_id)
        return
    except Exception as exc:
        # Every finished mail is committed; the one that failed is read again.
        await session.rollback()
        failed = await session.get(GoogleMailSync, user_id)
        # A replacement's row says nothing about this run.
        if failed is not None and (failed.account_id, failed.created_at) == instance:
            failed.last_error = describe(exc)
            failed.last_failed_at = datetime.now(UTC)
        await session.commit()
        logger.warning("Mail reading of user %s failed: %s", user_id, describe(exc))
        raise

    sync.last_synced_at = datetime.now(UTC)
    sync.last_error = None
    sync.last_failed_at = None
    await session.commit()
    logger.info("Mail reading of user %s: %d mail(s) filed", user_id, run.filed)


async def sync_all_mail(
    session_factory: async_sessionmaker[AsyncSession], people: PeopleClient, gmail: GmailClient
) -> tuple[int, int]:
    """Read the mail of every active user who turned it on.

    Returns how many were read and how many failed. One user's failure does not
    stop the others.
    """
    async with session_factory() as session:
        user_ids = list(
            await session.scalars(
                select(GoogleMailSync.user_id)
                .join(User, User.id == GoogleMailSync.user_id)  # type: ignore[arg-type]
                .where(User.is_active.is_(True))  # type: ignore[attr-defined]
                .order_by(GoogleMailSync.user_id)
            )
        )
    synced = failed = 0
    for user_id in user_ids:
        async with session_factory() as session:
            try:
                await sync_mail(session, user_id, people, gmail)
            except SyncBusy:
                logger.info("Mail reading of user %s is already running; skipped", user_id)
            except Exception:
                failed += 1
            else:
                synced += 1
    return synced, failed
