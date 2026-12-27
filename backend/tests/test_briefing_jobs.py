"""The briefing and the weekly digest, as the worker sends them (#550).

The dispatchers are run by deferring them with a timestamp, as procrastinate
does at 07:00; `run_jobs` is the worker, the `outbox` is Brevo and `slack` is
the webhook. Slots are built from the real clock, because a delivery job older
than BRIEFING_MAX_AGE_SECONDS is dropped — which is itself under test.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import croniter  # type: ignore[import-untyped]
import pytest
from httpx2 import AsyncClient
from procrastinate.exceptions import ProcrastinateException
from procrastinate.testing import InMemoryConnector
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.users import User
from app.briefing import PermanentSlackError, TransientSlackError
from app.config import settings
from app.jobs import MAIL_QUEUE, jobs_app
from app.jobs import briefing as briefing_jobs
from app.jobs.briefing import (
    dispatch_briefings,
    dispatch_weekly_digests,
    send_briefing_mail,
    send_weekly_digest,
)
from app.models import Contact, IntegrationOutcome, Task
from tests.conftest import Account, Outbox

RunJobs = Callable[[], Awaitable[None]]
Sessions = async_sessionmaker[AsyncSession]

WEBHOOK = "https://hooks.slack.test/T0/B0/secret-token"


class Slack:
    """The webhook: keeps what is posted, and can fail the way Slack does."""

    def __init__(self) -> None:
        self.posted: list[tuple[str, dict[str, Any]]] = []
        self.error: Exception | None = None

    def __call__(self, webhook_url: str, payload: dict[str, Any]) -> None:
        if self.error is not None:
            raise self.error
        self.posted.append((webhook_url, payload))


@pytest.fixture
def slack(monkeypatch: pytest.MonkeyPatch) -> Slack:
    hook = Slack()
    monkeypatch.setattr(briefing_jobs, "post_to_slack", hook)
    monkeypatch.setattr(settings, "slack_webhook_url", WEBHOOK)
    monkeypatch.setattr(settings, "briefing_timezone", "Europe/Berlin")
    return hook


@pytest.fixture
def scheduled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "scheduled_briefings_enabled", True)


def _now() -> int:
    return int(datetime.now(UTC).timestamp())


async def _choose(sessions: Sessions, account: Account, **fields: Any) -> None:
    async with sessions() as session:
        user = await session.get(User, account.id)
        assert user is not None
        for name, value in fields.items():
            setattr(user, name, value)
        await session.commit()


def _jobs(queue: InMemoryConnector, task: str | None = None) -> list[dict[str, Any]]:
    return [dict(j) for j in queue.jobs.values() if task is None or j["task_name"] == task]


async def _morning(run_jobs: RunJobs) -> None:
    await dispatch_briefings.configure(task_kwargs={"timestamp": _now()}).defer_async()
    await run_jobs()


async def _monday(run_jobs: RunJobs) -> None:
    await dispatch_weekly_digests.configure(task_kwargs={"timestamp": _now()}).defer_async()
    await run_jobs()


# --- The briefing -------------------------------------------------------------


async def test_the_briefing_goes_by_mail_by_default_and_nowhere_else(
    alice: Account, outbox: Outbox, slack: Slack, scheduled: None, run_jobs: RunJobs
) -> None:
    await _morning(run_jobs)

    [mail] = outbox.sent
    assert mail.to_address == alice.email
    assert mail.subject.startswith("tinyCRM briefing · ")
    assert slack.posted == []


async def test_a_slack_user_gets_slack_and_no_mail(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
) -> None:
    await _choose(session_factory, alice, briefing_channel="slack")

    await _morning(run_jobs)

    assert outbox.sent == []
    [(url, payload)] = slack.posted
    assert url == WEBHOOK
    assert "blocks" in payload


async def test_both_gets_both(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
) -> None:
    await _choose(session_factory, alice, briefing_channel="both")

    await _morning(run_jobs)

    assert len(outbox.sent) == 1
    assert len(slack.posted) == 1


async def test_a_user_who_switched_the_briefing_off_gets_neither(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    await _choose(session_factory, alice, briefing_channel="both", briefing_enabled=False)

    await _morning(run_jobs)

    assert outbox.sent == [] and slack.posted == []
    assert _jobs(job_queue, "send_briefing_mail") == []
    assert _jobs(job_queue, "send_briefing_slack") == []


async def test_a_deactivated_user_gets_nothing(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
) -> None:
    await _choose(session_factory, alice, is_active=False)

    await _morning(run_jobs)

    assert outbox.sent == []


async def test_each_user_gets_their_own_briefing_and_only_theirs(
    session_factory: Sessions,
    alice: Account,
    bob: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
) -> None:
    async with session_factory() as session:
        session.add(
            Task(
                user_id=alice.id, title="Alice's secret", due_date=datetime(2020, 1, 1, tzinfo=UTC)
            )
        )
        await session.commit()

    await _morning(run_jobs)

    by_address = {mail.to_address: mail for mail in outbox.sent}
    assert set(by_address) == {alice.email, bob.email}
    assert "Alice's secret" in by_address[alice.email].text
    assert "Alice's secret" not in by_address[bob.email].text


async def test_with_scheduled_sending_off_nothing_is_queued_or_sent(
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _morning(run_jobs)
    await _monday(run_jobs)

    assert outbox.sent == [] and slack.posted == []
    assert _jobs(job_queue, "send_briefing_mail") == []
    assert _jobs(job_queue, "send_weekly_digest") == []
    assert "switched off" in caplog.text


def test_scheduled_sending_is_off_unless_asked_for() -> None:
    assert type(settings).model_fields["scheduled_briefings_enabled"].default is False


async def test_the_job_arguments_hold_no_address_name_or_webhook(
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    session_factory: Sessions,
) -> None:
    await _choose(session_factory, alice, briefing_channel="both")
    await _morning(run_jobs)
    await _monday(run_jobs)

    delivered = [j for j in _jobs(job_queue) if j["task_name"].startswith(("send_",))]
    assert len(delivered) == 3
    for job in delivered:
        assert set(job["args"]) == {"user_id", "slot"}
        assert alice.email not in str(job) and "secret-token" not in str(job)
        assert job["queue_name"] == MAIL_QUEUE


async def test_a_dispatcher_that_runs_twice_queues_each_delivery_once(
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    slot = _now()
    # Called as plain functions: the deliveries stay waiting, as when the
    # worker is behind and a slot is dispatched again.
    await briefing_jobs.dispatch_briefings(timestamp=slot)
    await briefing_jobs.dispatch_briefings(timestamp=slot)

    assert len(_jobs(job_queue, "send_briefing_mail")) == 1


# --- Failure ------------------------------------------------------------------


async def test_a_mail_that_cannot_be_delivered_for_good_is_a_failed_job_and_slack_still_goes(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    await _choose(session_factory, alice, briefing_channel="both")
    outbox.fail = True

    await _morning(run_jobs)

    [mail_job] = _jobs(job_queue, "send_briefing_mail")
    [slack_job] = _jobs(job_queue, "send_briefing_slack")
    assert mail_job["status"] == "failed" and mail_job["attempts"] == 1
    assert slack_job["status"] == "succeeded"
    assert len(slack.posted) == 1


async def test_a_slack_failure_does_not_resend_the_mail_when_it_is_retried(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    await _choose(session_factory, alice, briefing_channel="both")
    slack.error = TransientSlackError("Slack refused the message: HTTP 503")

    await _morning(run_jobs)

    [slack_job] = _jobs(job_queue, "send_briefing_slack")
    assert slack_job["status"] == "todo" and slack_job["attempts"] == 1
    assert len(outbox.sent) == 1

    slack.error = None
    for job in job_queue.jobs.values():
        job["scheduled_at"] = None
    await run_jobs()

    assert len(outbox.sent) == 1
    assert len(slack.posted) == 1


async def test_a_transient_mail_error_is_retried(
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    outbox.unreachable = True

    await _morning(run_jobs)

    [job] = _jobs(job_queue, "send_briefing_mail")
    assert job["status"] == "todo" and job["attempts"] == 1


async def test_a_permanent_slack_error_fails_the_job_without_the_webhook(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    await _choose(session_factory, alice, briefing_channel="slack")
    slack.error = PermanentSlackError("Slack refused the message: HTTP 404 no_service")

    await _morning(run_jobs)

    [job] = _jobs(job_queue, "send_briefing_slack")
    assert job["status"] == "failed" and job["attempts"] == 1
    assert "secret-token" not in str(job)


async def test_a_missing_webhook_fails_the_job_and_names_the_variable(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _choose(session_factory, alice, briefing_channel="slack")
    monkeypatch.setattr(settings, "slack_webhook_url", None)

    await _morning(run_jobs)

    [job] = _jobs(job_queue, "send_briefing_slack")
    assert job["status"] == "failed"
    assert "SLACK_WEBHOOK_URL" in caplog.text


async def test_missing_mail_settings_fail_the_job_and_name_the_variable(
    alice: Account,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # No `outbox`: the worker finds no sender, as in a pod without the Brevo key.
    await _morning(run_jobs)

    [job] = _jobs(job_queue, "send_briefing_mail")
    assert job["status"] == "failed"
    assert "BREVO_API_KEY" in caplog.text


# --- Late and changed ---------------------------------------------------------


async def test_a_delivery_more_than_an_hour_late_is_dropped_with_a_log_line(
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    caplog: pytest.LogCaptureFixture,
) -> None:
    late = datetime.now(UTC) - timedelta(seconds=settings.briefing_max_age_seconds + 60)
    await send_briefing_mail.defer_async(user_id=str(alice.id), slot=late.isoformat())
    await send_weekly_digest.defer_async(user_id=str(alice.id), slot=late.isoformat())
    await run_jobs()

    assert outbox.sent == []
    assert {j["status"] for j in _jobs(job_queue)} == {"succeeded"}
    assert "dropped: its slot was 61 minutes ago" in caplog.text


async def test_a_delivery_inside_the_hour_is_sent(
    alice: Account, outbox: Outbox, slack: Slack, run_jobs: RunJobs
) -> None:
    slot = datetime.now(UTC) - timedelta(seconds=settings.briefing_max_age_seconds - 60)
    await send_briefing_mail.defer_async(user_id=str(alice.id), slot=slot.isoformat())
    await run_jobs()

    assert len(outbox.sent) == 1


async def test_a_choice_changed_after_queueing_is_respected(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
) -> None:
    await dispatch_briefings.configure(task_kwargs={"timestamp": _now()}).defer_async()
    await run_jobs()  # queued and sent; now queue by hand and change before running
    outbox.sent.clear()
    await send_briefing_mail.defer_async(user_id=str(alice.id), slot=datetime.now(UTC).isoformat())
    await _choose(session_factory, alice, briefing_channel="slack")

    await run_jobs()

    assert outbox.sent == []


# --- The digest ---------------------------------------------------------------


async def test_the_digest_goes_by_mail_whatever_the_briefing_channel(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
) -> None:
    await _choose(session_factory, alice, briefing_channel="slack", briefing_enabled=False)

    await _monday(run_jobs)

    [mail] = outbox.sent
    assert mail.to_address == alice.email
    assert mail.subject.startswith("tinyCRM weekly digest")
    assert slack.posted == []
    for body in (mail.text, mail.html):
        links = set(re.findall(r"https://[^\s\"'<>)]+", body))
        assert {
            "https://crm.example.com/account#notifications",
            "https://crm.example.com/numbers#outreach",
        } <= links


async def test_a_user_who_switched_the_digest_off_gets_none_and_still_gets_the_briefing(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
) -> None:
    await _choose(session_factory, alice, weekly_digest_enabled=False)

    await _monday(run_jobs)
    assert outbox.sent == []
    await _morning(run_jobs)
    assert len(outbox.sent) == 1


async def test_the_digest_says_what_numbers_says(
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    client: AsyncClient,
) -> None:
    await _monday(run_jobs)

    [mail] = outbox.sent
    body = (await client.get("/metrics/dashboard", headers=alice.headers)).json()["outreach"]
    assert (
        f"Letters sent: {body['last_week']['letters_sent']} / "
        f"{body['last_90_days']['letters_sent']}" in mail.text
    )
    assert f"Overdue tasks: {body['overdue_tasks']}" in mail.text
    # The sequence figures (#548) come from the same numbers.
    assert f"Sequence steps due by Sunday: {body['sequence_steps_due']}" in mail.text
    assert (
        f"Sequences stopped by a reply: {body['last_week']['sequences_replied']} / "
        f"{body['last_90_days']['sequences_replied']}" in mail.text
    )
    assert "Sequences stopped by a reply" in mail.html
    # Nothing to divide by is not a rate of zero, and both counts are there.
    assert "Letter to reply: – · 0 of 0" in mail.text
    assert "Offer to won: – · 0 of 0" in mail.html


async def test_the_digest_lists_at_most_ten_due_contacts_and_counts_the_rest(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
    client: AsyncClient,
) -> None:
    async with session_factory() as session:
        session.add_all(
            Contact(
                user_id=alice.id,
                name=f"Contact {n:02d}",
                keep_in_touch_days=30,
                created_at=datetime(2026, 1, 1) + timedelta(days=n),
            )
            for n in range(12)
        )
        session.add(Contact(user_id=alice.id, name="Partner", relation_type="partner"))
        await session.commit()

    await _monday(run_jobs)

    [mail] = outbox.sent
    body = (await client.get("/metrics/dashboard", headers=alice.headers)).json()["outreach"]
    assert body["keep_in_touch_due"] == 12
    for text in (mail.text, mail.html):
        assert "Keep in touch: 12 due" in text
        assert "Contact 00" in text and "Contact 09" in text
        # Oldest first, ten of them; the other two are counted, not named.
        assert "Contact 10" not in text and "Contact 11" not in text
        assert "…and 2 more" in text
        assert "Active partnerships: 0 of 1 (goal 1–2)" in text
        assert "https://crm.example.com/keep-in-touch" in text


# --- Send now -----------------------------------------------------------------


async def test_send_now_queues_the_chosen_channel_and_works_with_scheduling_off(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
) -> None:
    await _choose(session_factory, alice, briefing_channel="both", briefing_enabled=False)

    response = await client.post("/users/me/briefing/send", headers=alice.headers)

    assert response.status_code == 202
    assert sorted(response.json()["queued"]) == ["send_briefing_mail", "send_briefing_slack"]
    # Queued, not sent: the worker does that.
    assert outbox.sent == [] and slack.posted == []
    await run_jobs()
    assert len(outbox.sent) == 1 and len(slack.posted) == 1


async def test_send_now_for_the_digest_is_mail(
    client: AsyncClient, alice: Account, outbox: Outbox, slack: Slack, run_jobs: RunJobs
) -> None:
    response = await client.post("/users/me/digest/send", headers=alice.headers)

    assert response.status_code == 202
    assert response.json() == {"queued": ["send_weekly_digest"]}
    await run_jobs()
    [mail] = outbox.sent
    assert mail.subject.startswith("tinyCRM weekly digest")


async def test_send_now_is_limited_to_once_a_minute_per_kind_and_user(
    client: AsyncClient, alice: Account, bob: Account, outbox: Outbox, slack: Slack
) -> None:
    first = await client.post("/users/me/briefing/send", headers=alice.headers)
    again = await client.post("/users/me/briefing/send", headers=alice.headers)
    other_kind = await client.post("/users/me/digest/send", headers=alice.headers)
    other_user = await client.post("/users/me/briefing/send", headers=bob.headers)

    assert first.status_code == 202
    assert again.status_code == 429
    assert 1 <= int(again.headers["Retry-After"]) <= settings.send_now_cooldown_seconds
    assert other_kind.status_code == 202
    assert other_user.status_code == 202


async def test_send_now_needs_a_login(client: AsyncClient) -> None:
    assert (await client.post("/users/me/briefing/send")).status_code == 401
    assert (await client.post("/users/me/digest/send")).status_code == 401


async def test_send_now_without_mail_configured_says_so(
    client: AsyncClient, alice: Account, job_queue: InMemoryConnector
) -> None:
    response = await client.post("/users/me/digest/send", headers=alice.headers)

    assert response.status_code == 409
    assert "BREVO_API_KEY" in response.json()["detail"]
    assert job_queue.jobs == {}


async def test_send_now_for_slack_only_needs_no_mail_settings(
    session_factory: Sessions, client: AsyncClient, alice: Account, slack: Slack
) -> None:
    await _choose(session_factory, alice, briefing_channel="slack")

    response = await client.post("/users/me/briefing/send", headers=alice.headers)

    assert response.status_code == 202
    assert response.json() == {"queued": ["send_briefing_slack"]}


async def test_send_now_for_slack_queues_even_without_a_webhook_in_the_api(
    session_factory: Sessions,
    client: AsyncClient,
    alice: Account,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The webhook is the worker's variable; the API cannot tell if it is set.
    monkeypatch.setattr(settings, "slack_webhook_url", None)
    await _choose(session_factory, alice, briefing_channel="slack")

    response = await client.post("/users/me/briefing/send", headers=alice.headers)

    assert response.status_code == 202


async def test_a_queue_that_cannot_be_reached_does_not_start_the_cooldown(
    client: AsyncClient, alice: Account, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any, **__: Any) -> list[str]:
        raise ProcrastinateException("no database")

    with monkeypatch.context() as patch:
        patch.setattr("app.routers.users.enqueue_now", broken)
        down = await client.post("/users/me/briefing/send", headers=alice.headers)
    again = await client.post("/users/me/briefing/send", headers=alice.headers)

    assert down.status_code == 503
    assert again.status_code == 202


# --- The schedule -------------------------------------------------------------


@pytest.mark.parametrize(
    "task, days",
    [("dispatch_briefings", {0, 1, 2, 3, 4}), ("dispatch_weekly_digests", {0})],
)
@pytest.mark.parametrize("around", [datetime(2026, 10, 1), datetime(2027, 3, 1)])
def test_the_slots_stay_at_seven_local_across_both_dst_switches(
    task: str, days: set[int], around: datetime
) -> None:
    [periodic] = [
        p for p in jobs_app.periodic_registry.periodic_tasks.values() if p.task.name == task
    ]
    assert periodic.tzinfo == ZoneInfo("Europe/Berlin")
    slots = croniter.croniter(periodic.cron, around.replace(tzinfo=periodic.tzinfo))

    seen = [slots.get_next(datetime) for _ in range(40)]

    assert {s.weekday() for s in seen} <= days
    assert {(s.hour, s.minute) for s in seen} == {(7, 0)}
    # The offset changes in between, so the UTC hour does too: that is the point.
    assert len({s.utcoffset() for s in seen}) == 2


async def _outcomes(sessions: Sessions) -> dict[str, bool]:
    """Each recorded key, and whether its last call failed."""
    async with sessions() as session:
        rows = await session.scalars(select(IntegrationOutcome))
        return {row.key: row.last_failed_at is not None for row in rows}


async def test_a_failed_slack_post_marks_slack_and_the_briefing_not_mail(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    slack: Slack,
    scheduled: None,
    run_jobs: RunJobs,
) -> None:
    await _choose(session_factory, alice, briefing_channel="both")
    slack.error = PermanentSlackError("Slack refused the message: HTTP 403")

    await _morning(run_jobs)

    assert await _outcomes(session_factory) == {
        "mail": False,
        "briefing_mail": False,
        "slack": True,
        "briefing_slack": True,
    }


async def test_a_send_now_says_nothing_about_the_schedule(
    session_factory: Sessions,
    alice: Account,
    outbox: Outbox,
    run_jobs: RunJobs,
) -> None:
    outbox.fail = True

    await send_briefing_mail.defer_async(
        user_id=str(alice.id), slot=datetime.now(UTC).isoformat(), manual=True
    )
    await run_jobs()

    assert await _outcomes(session_factory) == {"mail": True}


async def test_unconfigured_mail_is_named_in_the_outcome(
    session_factory: Sessions,
    alice: Account,
    scheduled: None,
    run_jobs: RunJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(briefing_jobs, "get_mail_sender", lambda: None)

    await _morning(run_jobs)

    async with session_factory() as session:
        row = await session.get(IntegrationOutcome, "briefing_mail")
    assert row is not None and row.last_error is not None
    assert row.last_error.startswith("mail is not configured in the worker")
