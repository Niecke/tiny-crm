"""From a filed mail to its proposals: the sweep and the job (#549)."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from httpx2 import AsyncClient
from procrastinate.testing import InMemoryConnector
from sqlalchemy import select, update

from app import ai_usage, inference_client
from app.auth.users import User
from app.config import settings
from app.inference_client import HttpInferenceClient, ProviderError, UnusableAnswer, Usage
from app.jobs import mail_ai as mail_ai_jobs
from app.models import AgentProposal, AiUsage, IntegrationOutcome, MailEvaluation
from tests.conftest import Account
from tests.fake_google import FakeGmail, FakeGoogle
from tests.fake_inference import FakeInference, action
from tests.gmail_helpers import Mailbox, Sessions

TEXT = "Please send the secret offer by Friday."
QUOTE = "send the secret offer"
Run = Any


@pytest.fixture
async def mailbox(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    gmail: FakeGmail,
    session_factory: Sessions,
) -> Mailbox:
    box = Mailbox(client, alice, google, gmail, session_factory)
    await box.turn_on()
    await box.contact()
    return box


@pytest.fixture
def suggest(inference: FakeInference) -> FakeInference:
    inference.actions = [action("task", QUOTE, title="Send the offer")]
    return inference


async def file_mail(mailbox: Mailbox, **values: Any) -> None:
    mailbox.gmail.add(text=TEXT, subject="Secret subject", **values)
    assert await mailbox.run() == (1, 0)


async def sweep(run_jobs: Run) -> None:
    await mail_ai_jobs.sweep_mail_evaluations(0)
    await run_jobs()


async def rows(mailbox: Mailbox) -> list[MailEvaluation]:
    async with mailbox.sessions() as session:
        return list(await session.scalars(select(MailEvaluation)))


async def proposals(mailbox: Mailbox) -> list[AgentProposal]:
    async with mailbox.sessions() as session:
        return list(await session.scalars(select(AgentProposal)))


async def usage(mailbox: Mailbox) -> list[AiUsage]:
    async with mailbox.sessions() as session:
        return list(await session.scalars(select(AiUsage).order_by(AiUsage.created_at)))


async def make_due(mailbox: Mailbox) -> None:
    async with mailbox.sessions() as session:
        await session.execute(update(MailEvaluation).values(next_attempt_at=datetime.now(UTC)))
        await session.commit()


def jobs(queue: InMemoryConnector, status: str) -> list[Any]:
    return [
        job
        for job in queue.jobs.values()
        if job["task_name"] == "evaluate_mail" and job["status"] == status
    ]


async def test_a_filed_mail_becomes_a_proposal(
    mailbox: Mailbox, suggest: FakeInference, run_jobs: Run, job_queue: InMemoryConnector
) -> None:
    await file_mail(mailbox)

    await sweep(run_jobs)

    [row] = await rows(mailbox)
    assert (row.status, row.attempts, row.proposal_count) == ("done", 1, 1)
    assert row.model == settings.mail_ai_model
    [spent] = await usage(mailbox)
    assert (spent.input_tokens, spent.output_tokens) == (1000, 100)
    assert (spent.cost_eur, spent.status) == (Decimal("0.000098"), "ok")
    assert (spent.feature, spent.provider) == ("mail_evaluation", "inference.hetzner.com")
    assert spent.user_id == mailbox.account.id
    [proposal] = await proposals(mailbox)
    [filed] = await mailbox.filed()
    assert (spent.ref_type, str(spent.ref_id)) == ("interaction", filed["id"])
    assert (proposal.source, str(proposal.interaction_id)) == ("mail-ai", filed["id"])
    [job] = jobs(job_queue, "succeeded")
    assert (job["queue_name"], job["priority"]) == ("research", -1)


async def test_running_again_asks_and_stages_nothing_more(
    mailbox: Mailbox, suggest: FakeInference, run_jobs: Run
) -> None:
    await file_mail(mailbox)
    await sweep(run_jobs)
    [row] = await rows(mailbox)

    await sweep(run_jobs)
    await mail_ai_jobs.evaluate_mail(evaluation_id=str(row.id))

    assert len(suggest.prompts) == 1
    assert len(await proposals(mailbox)) == 1


@pytest.mark.parametrize("off", ["mail_ai_enabled", "mail_ai_api_key"])
async def test_nothing_is_sent_when_switched_off(
    mailbox: Mailbox,
    suggest: FakeInference,
    run_jobs: Run,
    monkeypatch: pytest.MonkeyPatch,
    off: str,
) -> None:
    monkeypatch.setattr(settings, off, None if off.endswith("key") else False)
    await file_mail(mailbox)

    await sweep(run_jobs)

    assert not suggest.prompts and not await rows(mailbox)


async def test_switched_off_between_sweep_and_job(
    mailbox: Mailbox, suggest: FakeInference, run_jobs: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    await file_mail(mailbox)
    await mail_ai_jobs.sweep_mail_evaluations(0)
    monkeypatch.setattr(settings, "mail_ai_enabled", False)

    await run_jobs()

    assert not suggest.prompts


async def test_reading_turned_off_or_an_inactive_user(
    mailbox: Mailbox, suggest: FakeInference, run_jobs: Run
) -> None:
    await file_mail(mailbox)
    await mail_ai_jobs.sweep_mail_evaluations(0)
    response = await mailbox.client.delete("/google/mail", headers=mailbox.account.headers)
    assert response.status_code == 204

    await run_jobs()

    assert [row.status for row in await rows(mailbox)] == ["skipped"]
    assert not suggest.prompts


async def test_an_inactive_users_mail_gets_no_row(
    mailbox: Mailbox, suggest: FakeInference, run_jobs: Run
) -> None:
    await file_mail(mailbox)
    async with mailbox.sessions() as session:
        user = await session.get(User, mailbox.account.id)
        assert user is not None
        user.is_active = False
        await session.commit()

    await sweep(run_jobs)

    assert not await rows(mailbox) and not suggest.prompts


async def test_old_mail_is_left_alone_and_a_waiting_one_given_up(
    mailbox: Mailbox,
    suggest: FakeInference,
    run_jobs: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await file_mail(mailbox, sent_at=datetime.now(UTC) - timedelta(days=8))
    await sweep(run_jobs)
    assert not await rows(mailbox)

    await file_mail(mailbox, sent_at=datetime.now(UTC) - timedelta(days=6))
    suggest.error = ProviderError("The AI provider answered HTTP 503")
    await sweep(run_jobs)
    monkeypatch.setattr(mail_ai_jobs, "MAX_AGE", timedelta(days=5))
    await sweep(run_jobs)

    [row] = await rows(mailbox)
    assert (row.status, row.error) == ("failed", mail_ai_jobs.TOO_OLD)
    assert len(suggest.prompts) == 1


async def test_a_provider_fault_waits_longer_each_time(
    mailbox: Mailbox,
    suggest: FakeInference,
    run_jobs: Run,
    job_queue: InMemoryConnector,
) -> None:
    await file_mail(mailbox)
    suggest.error = ProviderError("The AI provider answered HTTP 401")
    waits = []
    for _ in range(3):
        started = datetime.now(UTC)
        await sweep(run_jobs)
        [row] = await rows(mailbox)
        waits.append(round((row.next_attempt_at - started).total_seconds() / 60))
        # Not due yet, so another sweep asks nothing.
        await sweep(run_jobs)
        await make_due(mailbox)

    assert waits == [5, 15, 45]
    assert (row.status, row.attempts) == ("pending", 3)
    assert len(jobs(job_queue, "failed")) == 3
    async with mailbox.sessions() as session:
        outcome = await session.get(IntegrationOutcome, "mail_ai")
    assert outcome is not None and outcome.last_error == "The AI provider answered HTTP 401"

    suggest.error = None
    await sweep(run_jobs)
    assert [row.status for row in await rows(mailbox)] == ["done"]


async def test_a_longer_retry_after_is_respected(
    mailbox: Mailbox, suggest: FakeInference, run_jobs: Run
) -> None:
    await file_mail(mailbox)
    suggest.error = ProviderError("The AI provider answered HTTP 429", retry_after=3600)

    await sweep(run_jobs)

    [row] = await rows(mailbox)
    assert row.next_attempt_at > datetime.now(UTC) + timedelta(minutes=59)


@pytest.mark.parametrize("how", ["schema", "cut off"])
async def test_the_second_unusable_answer_is_the_last(
    mailbox: Mailbox,
    suggest: FakeInference,
    run_jobs: Run,
    job_queue: InMemoryConnector,
    how: str,
) -> None:
    await file_mail(mailbox)
    if how == "schema":
        suggest.data = {"actions": [], "approve": True}
    else:
        suggest.error = UnusableAnswer("The AI provider's answer was cut off", Usage(1000, 100))

    for _ in range(3):
        await sweep(run_jobs)
        await make_due(mailbox)

    [row] = await rows(mailbox)
    assert (row.status, row.unusable_answers, row.error) == ("failed", 2, mail_ai_jobs.UNUSABLE)
    spent = await usage(mailbox)
    assert [(u.status, u.cost_eur) for u in spent] == [("error", Decimal("0.000098"))] * 2
    assert len(jobs(job_queue, "failed")) == 2
    assert not await proposals(mailbox)
    async with mailbox.sessions() as session:
        outcome = await session.get(IntegrationOutcome, "mail_ai")
    assert outcome is not None and outcome.last_ok_at is None
    assert outcome.last_error is not None and "answer" in outcome.last_error


async def test_killed_after_the_cost_was_recorded(
    mailbox: Mailbox,
    suggest: FakeInference,
    run_jobs: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await file_mail(mailbox)

    async def die(*_: Any) -> int:
        raise RuntimeError(TEXT)

    with monkeypatch.context() as patched:
        patched.setattr(mail_ai_jobs, "_stage", die)
        await sweep(run_jobs)
    [row] = await rows(mailbox)
    assert row.status == "pending" and len(await usage(mailbox)) == 1

    await make_due(mailbox)
    await sweep(run_jobs)

    [row] = await rows(mailbox)
    assert row.status == "done"
    assert [u.input_tokens for u in await usage(mailbox)] == [1000, 1000]
    assert len(await proposals(mailbox)) == 1


async def test_a_mail_archived_while_the_model_thinks(
    mailbox: Mailbox, suggest: FakeInference, run_jobs: Run
) -> None:
    await file_mail(mailbox)
    [filed] = await mailbox.filed()

    async def archive() -> None:
        response = await mailbox.client.post(
            f"/interactions/{filed['id']}/archive", headers=mailbox.account.headers
        )
        assert response.status_code == 200, response.text

    suggest.meanwhile = archive
    await sweep(run_jobs)

    assert [row.status for row in await rows(mailbox)] == ["skipped"]
    assert not await proposals(mailbox)


async def test_no_request_starts_once_the_cap_is_reached(
    mailbox: Mailbox,
    suggest: FakeInference,
    run_jobs: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await file_mail(mailbox)
    await sweep(run_jobs)
    monkeypatch.setattr(settings, "mail_ai_monthly_cap_eur", Decimal("0.000098"))
    await file_mail(mailbox)

    await sweep(run_jobs)

    assert len(suggest.prompts) == 1
    waiting = next(row for row in await rows(mailbox) if row.status == "pending")
    assert waiting.attempts == 0
    assert waiting.next_attempt_at > datetime.now(UTC) + timedelta(hours=5)
    async with mailbox.sessions() as session:
        outcome = await session.get(IntegrationOutcome, "mail_ai")
    assert outcome is not None and outcome.last_error == mail_ai_jobs.CAP_REACHED

    # Last month's spend does not count.
    async with mailbox.sessions() as session:
        await session.execute(
            update(AiUsage).values(created_at=datetime.now(UTC) - timedelta(days=32))
        )
        await session.commit()
    await make_due(mailbox)
    await sweep(run_jobs)

    assert len(suggest.prompts) == 2


async def test_the_cap_counts_the_month_of_the_request(
    mailbox: Mailbox,
    suggest: FakeInference,
    run_jobs: Run,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await file_mail(mailbox)
    await mail_ai_jobs.sweep_mail_evaluations(0)
    # Held back since last month, and sent now.
    async with mailbox.sessions() as session:
        await session.execute(
            update(MailEvaluation).values(created_at=datetime.now(UTC) - timedelta(days=32))
        )
        await session.commit()
    await run_jobs()
    monkeypatch.setattr(settings, "mail_ai_monthly_cap_eur", Decimal("0.000098"))
    await file_mail(mailbox)

    await sweep(run_jobs)

    assert len(suggest.prompts) == 1


async def test_a_cost_that_cannot_be_recorded_fails_the_job_before_anything_is_staged(
    mailbox: Mailbox,
    suggest: FakeInference,
    run_jobs: Run,
    job_queue: InMemoryConnector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await file_mail(mailbox)

    def refuse() -> None:
        raise ConnectionError(TEXT)

    monkeypatch.setattr(ai_usage, "_session_factory", refuse)
    await sweep(run_jobs)

    assert len(jobs(job_queue, "failed")) == 1
    assert [row.status for row in await rows(mailbox)] == ["pending"]
    assert not await proposals(mailbox)


async def test_a_timeout_is_recorded_without_tokens(
    mailbox: Mailbox, run_jobs: Run, mail_ai_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow")

    client = HttpInferenceClient(
        settings.mail_ai_base_url, "m", "sk", transport=httpx2.MockTransport(slow)
    )
    monkeypatch.setattr(inference_client, "build_client", lambda: client)
    await file_mail(mailbox)

    await sweep(run_jobs)

    [spent] = await usage(mailbox)
    assert (spent.status, spent.input_tokens, spent.cost_eur) == ("timeout", None, None)


async def test_the_log_has_cost_and_nothing_of_the_mail(
    mailbox: Mailbox,
    suggest: FakeInference,
    run_jobs: Run,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await file_mail(mailbox)
    suggest.error = ProviderError("The AI provider answered HTTP 500")
    with caplog.at_level(logging.INFO):
        await sweep(run_jobs)
        suggest.error = None
        await make_due(mailbox)
        await sweep(run_jobs)
        # An unexpected error, whose message holds the mail.
        await file_mail(mailbox)
        suggest.error = RuntimeError(TEXT)
        await sweep(run_jobs)

    [done] = [row for row in await rows(mailbox) if row.status == "done"]
    assert f"Mail evaluation {done.id}: model {settings.mail_ai_model}, 1000 input" in caplog.text
    assert "EUR 0.000098, 1 proposal(s)" in caplog.text
    for secret in ("secret offer", "Secret subject", "anna@acme", "sk-secret", "Anna"):
        assert secret not in caplog.text, secret


async def test_a_job_for_a_row_that_is_gone(inference: FakeInference, run_jobs: Run) -> None:
    await mail_ai_jobs.defer_evaluation(uuid.uuid4())
    await mail_ai_jobs.defer_evaluation(uuid.uuid4())

    await run_jobs()

    assert not inference.prompts
