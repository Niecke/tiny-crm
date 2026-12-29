"""The integrations on the System page: their state, and their tests (#605).

Nothing here returns a setting's value. The overview reads the database and
this process's settings only; the tests are the only calls to the outside.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import anthropic
import httpx2
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import InstrumentedAttribute

from app import jobs
from app.auth.users import User
from app.config import settings
from app.integrations import record_failure, record_ok
from app.mail import brevo_code
from app.models.google import GoogleAccount
from app.models.google_mail import GoogleMailSync
from app.models.integration import IntegrationOutcome, WorkerPoolReport
from app.models.letter_sender import CompanySettings
from app.models.research import ResearchSettings
from app.paperless_client import HttpPaperlessClient, PaperlessError
from app.schemas.integrations import (
    IntegrationKey,
    IntegrationRead,
    IntegrationState,
    MissingSetting,
    PoolRead,
)
from app.storage import OUTCOME_KEYS as OBJECT_STORE_KEYS
from app.storage import check_bucket, describe_error

logger = logging.getLogger(__name__)

# A pool that has not reported for this long is taken as gone. It reports every
# minute (app/integrations.py).
POOL_SILENT_AFTER = timedelta(minutes=3)

# Every queue a task is put on; one served by no pool would fill up unseen.
QUEUES = (jobs.MAIL_QUEUE, jobs.DEFAULT_QUEUE, jobs.CARDS_QUEUE, jobs.RESEARCH_QUEUE)

# The queue each integration's jobs run on: only a pool serving it can say what
# the integration lacks in the worker.
INTEGRATION_QUEUES = {
    "mail": jobs.MAIL_QUEUE,
    "briefing": jobs.MAIL_QUEUE,
    "slack": jobs.MAIL_QUEUE,
    "paperless": jobs.DEFAULT_QUEUE,
    "cards": jobs.CARDS_QUEUE,
    "research": jobs.RESEARCH_QUEUE,
    "mail_ai": jobs.RESEARCH_QUEUE,
}

TEST_TIMEOUT_SECONDS = 10
BREVO_SENDERS_URL = "https://api.brevo.com/v3/senders"

# Replaced by the tests; None talks to the network.
_test_transport: httpx2.AsyncBaseTransport | None = None


# --- The overview -------------------------------------------------------------


@dataclass(frozen=True)
class _Outcome:
    last_ok_at: datetime | None = None
    last_failed_at: datetime | None = None
    last_error: str | None = None
    # Set for a combined outcome, where `last_ok_at` may be another call's.
    part_failing: bool = False

    @property
    def failing(self) -> bool:
        return self.part_failing or (
            self.last_failed_at is not None
            and (self.last_ok_at is None or self.last_failed_at > self.last_ok_at)
        )


def _combine(outcomes: Sequence[_Outcome]) -> _Outcome:
    """One outcome for several keys: failing if any is, with the newest error."""
    failed = [o for o in outcomes if o.failing]
    ok = max((o.last_ok_at for o in outcomes if o.last_ok_at), default=None)
    if not failed:
        return _Outcome(last_ok_at=ok)
    newest = max(failed, key=lambda o: o.last_failed_at or datetime.min.replace(tzinfo=UTC))
    # The error outlives a later success of another key.
    return _Outcome(ok, newest.last_failed_at, newest.last_error, part_failing=True)


def _missing(api: Sequence[str], worker: Sequence[str]) -> list[MissingSetting]:
    both = [MissingSetting(name=name, where="both") for name in api if name in worker]
    only_api = [MissingSetting(name=name, where="api") for name in api if name not in worker]
    only_worker = [MissingSetting(name=name, where="worker") for name in worker if name not in api]
    return both + only_api + only_worker


def _entry(
    key: IntegrationKey,
    outcome: _Outcome,
    *,
    missing: list[MissingSetting] | None = None,
    unknown: bool = False,
    testable: bool = False,
    detail: str | None = None,
    pools: list[PoolRead] | None = None,
) -> IntegrationRead:
    state: IntegrationState
    if missing:
        state = "not_set_up"
    elif outcome.failing:
        state = "failing"
    elif unknown:
        state = "unknown"
    else:
        state = "set_up"
    failing = state == "failing"
    return IntegrationRead(
        key=key,
        state=state,
        missing=missing or [],
        last_ok_at=outcome.last_ok_at,
        last_failed_at=outcome.last_failed_at if failing else None,
        last_error=outcome.last_error if failing else None,
        testable=testable,
        detail=detail,
        pools=pools or [],
    )


def api_missing(key: str) -> list[str]:
    """The settings this process lacks to test `key`."""
    if key == "mail":
        return settings.missing_mail_settings()
    if key == "paperless":
        return settings.missing_paperless_settings()
    if key == "cards":
        return settings.missing_card_settings()
    return []


async def _accounts(
    session: AsyncSession,
    users: Sequence[UUID],
    failed_at: InstrumentedAttribute[datetime | None],
    error: InstrumentedAttribute[str | None],
    ok_at: InstrumentedAttribute[datetime | None] | None = None,
) -> tuple[_Outcome, str]:
    """The outcome kept per account, and how many accounts: never whose.

    An account is failing when it has an error. A Google sync that failed before
    `last_failed_at` existed, or in a pod of the previous release, has no time.

    Only those of `users`, the active ones: nobody else can clear a failure.
    """
    model = failed_at.class_
    active = model.user_id.in_(users)
    total, failing = (
        await session.execute(
            select(func.count(), func.count(error)).select_from(model).where(active)
        )
    ).one()
    last_ok = (
        await session.scalar(select(func.max(ok_at)).where(active)) if ok_at is not None else None
    )
    if total == 0:
        return _Outcome(), "No account connected"
    noun = "account" if total == 1 else "accounts"
    if not failing:
        return _Outcome(last_ok_at=last_ok), f"{total} {noun} connected"
    newest = (
        await session.execute(
            select(failed_at, error)
            .where(error.is_not(None), active)
            .order_by(failed_at.desc().nulls_last())
            .limit(1)
        )
    ).one()
    outcome = _Outcome(last_ok, newest[0], newest[1], part_failing=True)
    return outcome, f"{failing} of {total} {noun} failing"


def _worker(reports: Sequence[WorkerPoolReport]) -> IntegrationRead:
    if not reports:
        entry = _entry("worker", _Outcome())
        entry.state = "not_set_up"
        entry.detail = "No worker has reported yet"
        return entry
    silent_before = datetime.now(UTC) - POOL_SILENT_AFTER
    pools = [
        PoolRead(
            pool=report.pool,
            queues=report.queues,
            concurrency=report.concurrency,
            reported_at=report.reported_at,
            stale=report.reported_at < silent_before,
        )
        for report in sorted(reports, key=lambda r: r.pool)
    ]
    problems = [f"Pool {p.pool} has stopped reporting" for p in pools if p.stale]
    served = {queue for p in pools if not p.stale for queue in p.queues}
    # "*" would be procrastinate's "every queue"; WORKER_POOLS names them.
    problems += [f"No pool serves the queue {q}" for q in QUEUES if q not in served]
    outcome = _Outcome()
    if problems:
        # An unserved queue is a fault of the configuration: it has no time.
        silent = [p.reported_at for p in pools if p.stale]
        outcome = _Outcome(
            last_failed_at=max(silent, default=None),
            last_error="; ".join(problems)[:300],
            part_failing=True,
        )
    return _entry("worker", outcome, pools=pools)


async def overview(session: AsyncSession, user: User) -> list[IntegrationRead]:
    """Every integration, in the order the page lists them."""
    rows = {row.key: row for row in await session.scalars(select(IntegrationOutcome))}

    def outcome(*keys: str) -> _Outcome:
        return _combine(
            [
                _Outcome(row.last_ok_at, row.last_failed_at, row.last_error)
                for key in keys
                if (row := rows.get(key)) is not None
            ]
        )

    reports = list(await session.scalars(select(WorkerPoolReport)))
    no_report = not reports

    def worker_lacks(key: str) -> list[str]:
        """From the newest report of a pool serving the integration's queue, or
        of any pool if none does (the worker entry then shows the queue)."""
        queue = INTEGRATION_QUEUES[key]
        serving = [r for r in reports if queue in r.queues] or reports
        newest = max(serving, key=lambda r: r.reported_at, default=None)
        return newest.missing.get(key, []) if newest is not None else []

    def from_both(
        key: IntegrationKey, api: list[str], *, testable: bool = False
    ) -> IntegrationRead:
        missing = _missing(api, worker_lacks(key))
        return _entry(
            key,
            outcome(key),
            missing=missing,
            unknown=no_report,
            testable=testable and not api,
        )

    def from_api(names: list[str]) -> list[MissingSetting]:
        return [MissingSetting(name=name, where="api") for name in names]

    users = [user for user in await session.scalars(select(User)) if user.is_active]
    active_ids = [user.id for user in users]

    google_outcome, google_detail = await _accounts(
        session,
        active_ids,
        GoogleAccount.last_failed_at,
        GoogleAccount.last_error,
        GoogleAccount.last_synced_at,
    )
    gmail_outcome, gmail_detail = await _accounts(
        session,
        active_ids,
        GoogleMailSync.last_failed_at,
        GoogleMailSync.last_error,
        GoogleMailSync.last_synced_at,
    )
    if gmail_detail == "No account connected":
        gmail_detail = "No account reads mail"
    research_outcome, research_detail = await _accounts(
        session, active_ids, ResearchSettings.last_failed_at, ResearchSettings.last_error
    )
    research_api = settings.missing_research_settings()
    research = from_both("research", research_api)
    research = _entry(
        "research",
        research_outcome,
        missing=research.missing,
        unknown=no_report,
        # The test is of the admin's own provider (POST /research/settings/test).
        testable=not research_api and await session.get(ResearchSettings, user.id) is not None,
        detail=research_detail,
    )

    company = await session.get(CompanySettings, 1)

    # A delivery nobody uses any more has no later success to clear its failure,
    # so its outcome counts only while an active account uses it.
    by_mail = any(u.briefing_enabled and u.briefing_channel in ("email", "both") for u in users)
    by_slack = any(u.briefing_enabled and u.briefing_channel in ("slack", "both") for u in users)
    digest = any(u.weekly_digest_enabled for u in users)
    briefing_keys = [
        key
        for key, used in (
            ("briefing_mail", by_mail),
            ("briefing_slack", by_slack),
            ("weekly_digest", digest),
        )
        if used
    ]
    # "Send now" posts with the briefing switched off, so the channel alone counts.
    slack_keys = ["slack"] if any(u.briefing_channel in ("slack", "both") for u in users) else []

    # Mail is needed by whoever gets the briefing or digest by mail, and by an
    # installation that has no Slack to send it to instead.
    briefing_missing = _missing([], worker_lacks("briefing"))
    if by_mail or digest or worker_lacks("slack"):
        briefing_missing += _missing(settings.missing_mail_settings(), worker_lacks("mail"))

    return [
        from_both("mail", settings.missing_mail_settings(), testable=True),
        _entry(
            "gmail",
            gmail_outcome,
            missing=from_api(settings.missing_google_settings()),
            detail=gmail_detail,
        ),
        _entry(
            "mail_ai",
            outcome("mail_ai"),
            missing=_missing([], worker_lacks("mail_ai")),
            unknown=no_report,
        ),
        from_both("paperless", settings.missing_paperless_settings(), testable=True),
        research,
        from_both("cards", settings.missing_card_settings(), testable=True),
        _entry(
            "letter_pdf",
            outcome("letter_pdf"),
            missing=[MissingSetting(name="Account → Company", where="app")]
            if company is None
            else [],
        ),
        _entry(
            "google",
            google_outcome,
            missing=from_api(settings.missing_google_settings()),
            detail=google_detail,
        ),
        _entry(
            "briefing",
            outcome(*briefing_keys),
            missing=briefing_missing,
            unknown=no_report,
        ),
        _entry(
            "slack",
            outcome(*slack_keys),
            missing=[MissingSetting(name=n, where="worker") for n in worker_lacks("slack")],
            unknown=no_report,
        ),
        _entry("object_store", outcome(*OBJECT_STORE_KEYS), testable=True),
        _worker(reports),
    ]


# --- The tests ----------------------------------------------------------------


class CheckFailed(Exception):
    """A test found a fault. The text is safe to show."""


async def _check_mail() -> None:
    """Ask Brevo for the senders: checks the key, sends nothing."""
    assert settings.brevo_api_key is not None and settings.mail_from_address is not None
    try:
        async with httpx2.AsyncClient(
            transport=_test_transport, timeout=TEST_TIMEOUT_SECONDS
        ) as client:
            response = await client.get(
                BREVO_SENDERS_URL,
                headers={"api-key": settings.brevo_api_key, "accept": "application/json"},
            )
    except httpx2.HTTPError as exc:
        raise CheckFailed(f"Could not reach Brevo: {type(exc).__name__}") from None
    if response.status_code != 200:
        code = brevo_code(response)
        raise CheckFailed(
            f"Brevo answered HTTP {response.status_code}" + (f" {code}" if code else "")
        )
    try:
        inactive = any(
            sender["email"].lower() == settings.mail_from_address.lower()
            and sender["active"] is False
            for sender in response.json()["senders"]
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        raise CheckFailed("Brevo gave an unreadable answer") from None
    # An address that is not listed passes: it may belong to a domain sender.
    if inactive:
        raise CheckFailed("The sender in MAIL_FROM_ADDRESS is not active in Brevo")


async def _check_paperless() -> None:
    assert settings.paperless_api_url is not None
    assert settings.paperless_api_token is not None
    assert settings.paperless_public_url is not None
    client = HttpPaperlessClient(
        settings.paperless_api_url,
        settings.paperless_api_token,
        settings.paperless_public_url,
        transport=_test_transport,
    )
    try:
        await client.check()
    except PaperlessError as exc:
        raise CheckFailed(str(exc)) from None


async def _check_cards() -> None:
    """Look the model up: checks the key and the model, reads no card."""
    assert settings.anthropic_api_key is not None
    http_client = (
        httpx2.AsyncClient(transport=_test_transport) if _test_transport is not None else None
    )
    async with anthropic.AsyncAnthropic(
        api_key=settings.anthropic_api_key,
        timeout=TEST_TIMEOUT_SECONDS,
        max_retries=0,
        http_client=http_client,
    ) as client:
        try:
            await client.models.retrieve(settings.business_card_model)
        except anthropic.APIConnectionError as exc:
            raise CheckFailed(f"Could not reach Anthropic: {type(exc).__name__}") from None
        except anthropic.APIStatusError as exc:
            reason = {
                401: "Anthropic refused the API key",
                404: "Anthropic knows no such model as BUSINESS_CARD_MODEL",
            }.get(exc.status_code, "Anthropic refused the request")
            raise CheckFailed(f"{reason} (HTTP {exc.status_code})") from None


async def _check_object_store() -> None:
    try:
        await check_bucket()
    except (ClientError, BotoCoreError) as exc:
        raise CheckFailed(describe_error(exc)) from None


CHECKS: dict[str, Callable[[], Awaitable[None]]] = {
    "mail": _check_mail,
    "paperless": _check_paperless,
    "cards": _check_cards,
    "object_store": _check_object_store,
}


async def run_check(key: str) -> str | None:
    """Test `key` and record the outcome; the error, or None when it works."""
    try:
        async with asyncio.timeout(TEST_TIMEOUT_SECONDS):
            await CHECKS[key]()
    except CheckFailed as exc:
        error = str(exc)
    except TimeoutError:
        error = f"No answer within {TEST_TIMEOUT_SECONDS} seconds"
    except Exception as exc:
        logger.warning("Test of %s failed unexpectedly: %s", key, type(exc).__name__)
        error = f"Failed unexpectedly ({type(exc).__name__})"
    else:
        await record_ok(key)
        return None
    await record_failure(key, error)
    return error
