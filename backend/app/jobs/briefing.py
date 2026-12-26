"""The briefing and the weekly digest, sent by the worker (#550, #286).

    07:00 on weekdays   `dispatch_briefings`      one job per user and channel
    07:00 on Mondays    `dispatch_weekly_digests` one job per user

A dispatcher only selects who is due and defers; each delivery is a job of its
own, so one user's or one channel's failure neither stops nor resends another's
(the mail of a user whose Slack post failed is not sent a second time on the
retry), and every failure is a failed job on the System page.

The slots are in BRIEFING_TIMEZONE (procrastinate's `tzinfo`), so they stay at
07:00 local time across a DST switch. A slot the worker missed by more than ten
minutes is skipped by procrastinate, and a delivery job that waited more than
BRIEFING_MAX_AGE_SECONDS behind a stuck queue is dropped here: a morning
briefing that arrives at lunchtime is worse than none.

Everything runs on the mail queue, whose pool nothing slow can occupy.

Delivery is at-least-once: a worker killed between the send and recording it
leaves the job to be run again, and the recipient gets the message twice.
Nothing here can tell, and a duplicate briefing is the lesser evil.

The jobs' arguments are the account's id and the slot's time. The briefing,
the address and the webhook are loaded when the job runs, so a job row — and
the backup it ends up in — never holds a credential or a name.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from procrastinate import RetryStrategy
from procrastinate.exceptions import AlreadyEnqueued, ProcrastinateException
from procrastinate.tasks import Task
from sqlalchemy import select

# The whole model registry, not just User: SQLAlchemy configures mappers against
# all of it on first query, and a relationship naming an unimported model fails.
import app.models  # noqa: F401
from app.auth.users import User
from app.briefing import (
    DayWindow,
    PermanentSlackError,
    SlackDeliveryError,
    TransientSlackError,
    briefing_mail,
    gather_briefing,
    post_to_slack,
    render_slack,
)
from app.config import settings
from app.db import _session_factory
from app.digest import MAX_DUE_LISTED, weekly_digest_mail
from app.integrations import describe, record_failure, record_ok, recording
from app.jobs import MAIL_QUEUE, jobs_app
from app.keep_in_touch import load_due
from app.mail import (
    MailDeliveryError,
    MailNotConfiguredError,
    TransientMailError,
    get_mail_sender,
)
from app.metrics import outreach_metrics

logger = logging.getLogger(__name__)

# As MAIL_RETRY (app/jobs/mail.py), and for Slack's transient errors too: four
# retries, waiting 4, 16, 64 and 256 seconds. A refused sender, a revoked key
# or webhook fails the job at once, where it is visible instead of retried.
DELIVERY_RETRY = RetryStrategy(
    max_attempts=4,
    exponential_wait=4,
    retry_exceptions={TransientMailError, TransientSlackError},
)


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.briefing_timezone)


def _slot_lock(task: str, user_id: UUID, slot: datetime) -> str:
    """One waiting job per task, account and local day: a dispatcher that runs
    twice for a slot cannot queue the same delivery twice."""
    return f"{task}:{user_id}:{slot.astimezone(_tz()):%Y-%m-%d}"


def _manual_lock(task: str, user_id: UUID) -> str:
    return f"{task}:{user_id}:now"


# --- Dispatch ----------------------------------------------------------------


async def _active_users() -> list[User]:
    async with _session_factory() as session:
        users = await session.scalars(select(User).order_by(User.email))
        # Filtered here rather than in SQL: fastapi-users types `is_active` as
        # a plain bool under TYPE_CHECKING.
        return [user for user in users if user.is_active]


async def _defer(task: Task[Any, Any, Any], lock: str, *, user_id: UUID, slot: datetime) -> bool:
    """Queue one delivery. False when it could not be queued; a delivery that
    is already waiting counts as queued."""
    try:
        await task.configure(queueing_lock=lock).defer_async(
            user_id=str(user_id), slot=slot.isoformat()
        )
    except AlreadyEnqueued:
        logger.info("%s for user %s skipped: one is already queued", task.name, user_id)
    except ProcrastinateException as exc:
        logger.error("%s for user %s not queued: %s", task.name, user_id, type(exc).__name__)
        return False
    return True


def _all_queued(label: str, results: list[bool]) -> None:
    """Fail the dispatcher after the loop, not in it: one account that cannot be
    queued must not keep the others waiting, and the failure must still show."""
    failed = results.count(False)
    if failed:
        raise RuntimeError(f"{failed} {label} job(s) could not be queued")


@jobs_app.periodic(cron=settings.briefing_schedule, tzinfo=settings.briefing_timezone)
@jobs_app.task(name="dispatch_briefings", queue=MAIL_QUEUE, queueing_lock="dispatch_briefings")
async def dispatch_briefings(timestamp: int) -> None:
    """Queue today's briefing for every active account that has it switched on,
    one job per channel it chose."""
    if not settings.scheduled_briefings_enabled:
        logger.info("Scheduled briefings are switched off (SCHEDULED_BRIEFINGS_ENABLED)")
        return
    slot = datetime.fromtimestamp(timestamp, UTC)
    results: list[bool] = []
    for user in await _active_users():
        if not user.briefing_enabled:
            continue
        for channel, task in (("email", send_briefing_mail), ("slack", send_briefing_slack)):
            if user.briefing_channel not in (channel, "both"):
                continue
            lock = _slot_lock(task.name, user.id, slot)
            results.append(await _defer(task, lock, user_id=user.id, slot=slot))
    _all_queued("briefing", results)


@jobs_app.periodic(cron=settings.weekly_digest_schedule, tzinfo=settings.briefing_timezone)
@jobs_app.task(
    name="dispatch_weekly_digests", queue=MAIL_QUEUE, queueing_lock="dispatch_weekly_digests"
)
async def dispatch_weekly_digests(timestamp: int) -> None:
    """Queue the Monday digest for every active account that has it switched
    on, whatever channel its briefing goes to: the digest is mail only."""
    if not settings.scheduled_briefings_enabled:
        logger.info("Scheduled briefings are switched off (SCHEDULED_BRIEFINGS_ENABLED)")
        return
    slot = datetime.fromtimestamp(timestamp, UTC)
    results = [
        await _defer(
            send_weekly_digest,
            _slot_lock(send_weekly_digest.name, user.id, slot),
            user_id=user.id,
            slot=slot,
        )
        for user in await _active_users()
        if user.weekly_digest_enabled
    ]
    _all_queued("weekly digest", results)


# --- Send now ----------------------------------------------------------------


async def enqueue_now(user: User, *, digest: bool) -> list[str]:
    """Queue the current briefing, or the digest, for `user` at once: the
    "Send now" buttons on the account page. The same tasks the schedule uses, so
    a failure shows the same way; they work with scheduled sending switched off,
    and with the briefing or digest switched off for the account.

    Returns the names of the jobs queued. Raises ProcrastinateException when
    the queue cannot be reached.
    """
    now = datetime.now(UTC)
    if digest:
        tasks = [send_weekly_digest]
    else:
        tasks = [
            task
            for channel, task in (("email", send_briefing_mail), ("slack", send_briefing_slack))
            if user.briefing_channel in (channel, "both")
        ]
    for task in tasks:
        try:
            await task.configure(queueing_lock=_manual_lock(task.name, user.id)).defer_async(
                user_id=str(user.id), slot=now.isoformat(), manual=True
            )
        except AlreadyEnqueued:
            logger.info("%s for user %s: one is already waiting", task.name, user.id)
    return [task.name for task in tasks]


# --- Delivery ----------------------------------------------------------------


def _too_old(kind: str, user_id: str, slot: str) -> bool:
    age = (datetime.now(UTC) - datetime.fromisoformat(slot)).total_seconds()
    if age > settings.briefing_max_age_seconds:
        logger.warning(
            "%s for user %s dropped: its slot was %d minutes ago", kind, user_id, age // 60
        )
        return True
    return False


@asynccontextmanager
async def _delivery(key: str, *, manual: bool) -> AsyncIterator[None]:
    """Record that a scheduled delivery failed. A "Send now" says nothing about
    the schedule, so it records nothing under `key`."""
    try:
        yield
    except Exception as exc:
        if not manual:
            shown = (MailDeliveryError, MailNotConfiguredError, SlackDeliveryError)
            await record_failure(key, describe(exc, *shown))
        raise


async def _delivered(key: str, *, manual: bool) -> None:
    if not manual:
        await record_ok(key)


def _app_url() -> str:
    # `missing_mail_settings` names APP_URL; the sender check ran first.
    assert settings.app_url is not None
    return settings.app_url


@jobs_app.task(name="send_briefing_mail", queue=MAIL_QUEUE, retry=DELIVERY_RETRY)
async def send_briefing_mail(*, user_id: str, slot: str, manual: bool = False) -> None:
    """Mail `user_id` their briefing for the day of `slot`.

    The account is read again here: the choice may have changed since the job
    was queued, and a job for a user who has since switched mail off sends
    nothing. A "Send now" (`manual`) ignores the on/off switch, not the channel.
    """
    if _too_old("Briefing mail", user_id, slot):
        return
    async with _delivery("briefing_mail", manual=manual):
        sender = get_mail_sender()
        if sender is None:
            raise MailNotConfiguredError(
                "mail is not configured in the worker; set "
                + ", ".join(settings.missing_mail_settings())
            )
        async with _session_factory() as session:
            user = await session.get(User, UUID(user_id))
            if user is None or not user.is_active:
                logger.info("Briefing mail for user %s dropped: no such active account", user_id)
                return
            if user.briefing_channel not in ("email", "both") or not (
                manual or user.briefing_enabled
            ):
                logger.info("Briefing mail for user %s dropped: not wanted any more", user_id)
                return
            window = DayWindow.containing(datetime.fromisoformat(slot), _tz())
            mail = briefing_mail(await gather_briefing(session, user, window), _app_url())
        async with recording("mail", MailDeliveryError):
            await sender.send(mail)
        await _delivered("briefing_mail", manual=manual)
        logger.info("Briefing mail sent to user %s", user_id)


@jobs_app.task(name="send_briefing_slack", queue=MAIL_QUEUE, retry=DELIVERY_RETRY)
async def send_briefing_slack(*, user_id: str, slot: str, manual: bool = False) -> None:
    """Post `user_id`'s briefing for the day of `slot` to Slack. As the mail."""
    if _too_old("Briefing in Slack", user_id, slot):
        return
    async with _delivery("briefing_slack", manual=manual):
        webhook = settings.slack_webhook_url
        if not webhook:
            raise PermanentSlackError("SLACK_WEBHOOK_URL is not set in the worker")
        async with _session_factory() as session:
            user = await session.get(User, UUID(user_id))
            if user is None or not user.is_active:
                logger.info(
                    "Briefing in Slack for user %s dropped: no such active account", user_id
                )
                return
            if user.briefing_channel not in ("slack", "both") or not (
                manual or user.briefing_enabled
            ):
                logger.info("Briefing in Slack for user %s dropped: not wanted any more", user_id)
                return
            window = DayWindow.containing(datetime.fromisoformat(slot), _tz())
            payload = render_slack(
                await gather_briefing(session, user, window), app_url=settings.app_url
            )
        # urllib blocks; keep the loop free for the other pool slots.
        async with recording("slack", SlackDeliveryError):
            await asyncio.to_thread(post_to_slack, webhook, payload)
        await _delivered("briefing_slack", manual=manual)
        logger.info("Briefing posted to Slack for user %s", user_id)


@jobs_app.task(name="send_weekly_digest", queue=MAIL_QUEUE, retry=DELIVERY_RETRY)
async def send_weekly_digest(*, user_id: str, slot: str, manual: bool = False) -> None:
    """Mail `user_id` the outreach digest as of `slot`, whatever channel their
    briefing goes to."""
    if _too_old("Weekly digest", user_id, slot):
        return
    async with _delivery("weekly_digest", manual=manual):
        sender = get_mail_sender()
        if sender is None:
            raise MailNotConfiguredError(
                "mail is not configured in the worker; set "
                + ", ".join(settings.missing_mail_settings())
            )
        async with _session_factory() as session:
            user = await session.get(User, UUID(user_id))
            if user is None or not user.is_active:
                logger.info("Weekly digest for user %s dropped: no such active account", user_id)
                return
            if not (manual or user.weekly_digest_enabled):
                logger.info("Weekly digest for user %s dropped: not wanted any more", user_id)
                return
            moment = datetime.fromisoformat(slot)
            outreach = await outreach_metrics(session, user.id, moment, _tz())
            due = await load_due(
                session, user.id, DayWindow.containing(moment, _tz()), limit=MAX_DUE_LISTED
            )
            mail = weekly_digest_mail(user, outreach, _app_url(), due)
        async with recording("mail", MailDeliveryError):
            await sender.send(mail)
        await _delivered("weekly_digest", manual=manual)
        logger.info("Weekly digest sent to user %s", user_id)
