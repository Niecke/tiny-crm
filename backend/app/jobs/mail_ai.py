"""AI evaluation of filed mails (#549). What is read and staged: app/mail_ai.py.

Mail is filed by the `google-sync` CronJob, which knows nothing of this. A sweep
in the worker finds the newly filed mails, writes one `mail_evaluations` row for
each and defers it. The row is also the retry mechanism: it says when to try
again, so a provider fault, a killed worker and a lost job are all picked up by
the next sweep, and procrastinate's own retry is not used.

The provider is called with no transaction open. What the request cost is
committed on its own in `ai_usage` (app/ai_usage.py), which the monthly cap
reads; then the proposals are staged and the row is marked done in one commit,
so a mail gets at most one set of proposals.

No log line and no error holds anything of a mail.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import UUID

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

# The whole model registry: SQLAlchemy configures mappers against all of it.
import app.models  # noqa: F401
from app import inference_client
from app.ai_usage import AiCall, cost_of, month_start, recorded
from app.archive import live
from app.auth.users import User
from app.config import ModelPrice, settings
from app.db import _session_factory
from app.inference_client import InferenceClient, ProviderError, UnusableAnswer, Usage
from app.integrations import record_failure, recording
from app.jobs import DEFAULT_QUEUE, RESEARCH_QUEUE, jobs_app
from app.mail_ai import (
    Action,
    accepted_actions,
    answer_schema,
    load_context,
    mail_of,
    messages_for,
    parse_answer,
    stage_actions,
)
from app.models.ai_usage import AiUsage
from app.models.filed_mail import InboundMail
from app.models.google_mail import GoogleMailSync
from app.models.interaction import Interaction
from app.models.mail_evaluation import MailEvaluation

logger = logging.getLogger(__name__)

# Older mail is not worth a suggestion, and keeps the back-fill out.
MAX_AGE = timedelta(days=7)
FIRST_WAIT = timedelta(minutes=5)
MAX_WAIT = timedelta(hours=6)
MAX_UNUSABLE_ANSWERS = 2
# Behind a research run somebody is waiting for.
PRIORITY = -1

TOO_OLD = "Not evaluated within 7 days"
UNUSABLE = "The AI provider sent no usable answer"
CAP_REACHED = "The monthly spend cap (MAIL_AI_MONTHLY_CAP_EUR) is reached"


class EvaluationError(RuntimeError):
    """Something else went wrong. Only the type: a message could quote the mail."""


@dataclass(frozen=True)
class _Request:
    messages: list[dict[str, str]]
    model: str
    user_id: UUID
    interaction_id: UUID


async def _cap_reached(session: AsyncSession) -> bool:
    spent: Decimal | None = await session.scalar(
        select(func.coalesce(func.sum(AiUsage.cost_eur), 0)).where(
            AiUsage.feature == "mail_evaluation",
            AiUsage.created_at >= month_start(datetime.now(UTC)),
        )
    )
    return (spent or Decimal(0)) >= settings.mail_ai_monthly_cap_eur


def _price() -> ModelPrice:
    """The mail AI has its own prices, which always apply: the cap needs a cost."""
    return ModelPrice(
        input=settings.mail_ai_input_price_eur, output=settings.mail_ai_output_price_eur
    )


async def _locked(session: AsyncSession, evaluation_id: UUID) -> MailEvaluation | None:
    """The evaluation, locked, if there is still something to do for it."""
    row: MailEvaluation | None = await session.scalar(
        select(MailEvaluation).where(MailEvaluation.id == evaluation_id).with_for_update()
    )
    return row if row is not None and row.status == "pending" else None


def _finish(row: MailEvaluation, status: str, error: str | None = None) -> None:
    row.status = status
    row.error = error
    row.finished_at = datetime.now(UTC)


async def _source(session: AsyncSession, row: MailEvaluation) -> tuple[User, Interaction] | None:
    """The user and the filed mail, if it is still to be evaluated."""
    user = await session.get(User, row.user_id)
    if user is None or not user.is_active:
        return None
    if await session.get(GoogleMailSync, row.user_id) is None:
        return None
    interaction: Interaction | None = await session.scalar(
        select(Interaction)
        .join(InboundMail, InboundMail.interaction_id == Interaction.id)
        .where(
            InboundMail.id == row.inbound_mail_id,
            Interaction.user_id == user.id,
            live(Interaction),
        )
    )
    if interaction is None or not (interaction.notes or "").strip():
        return None
    if not any(c.archived_at is None for c in interaction.contacts):
        return None
    return user, interaction


async def _claim(evaluation_id: UUID) -> _Request | None:
    """Count an attempt and build the request; None when there is nothing to ask."""
    capped = False
    async with _session_factory() as session:
        row = await _locked(session, evaluation_id)
        now = datetime.now(UTC)
        if row is None or row.next_attempt_at > now:
            return None
        request = None
        if await _cap_reached(session):
            row.next_attempt_at = now + MAX_WAIT
            capped = True
        elif (source := await _source(session, row)) is None:
            _finish(row, "skipped")
        elif source[1].occurred_at < now - MAX_AGE:
            _finish(row, "failed", TOO_OLD)
        else:
            user, interaction = source
            row.attempts += 1
            row.next_attempt_at = now + min(FIRST_WAIT * 3 ** min(row.attempts - 1, 10), MAX_WAIT)
            row.model = settings.mail_ai_model
            context = await load_context(session, user, interaction)
            request = _Request(
                messages_for(mail_of(interaction), context), row.model, user.id, interaction.id
            )
        await session.commit()
    if capped:
        logger.warning("Mail evaluation %s waits: %s", evaluation_id, CAP_REACHED)
        await record_failure("mail_ai", CAP_REACHED)
    return request


async def _count_unusable(evaluation_id: UUID) -> None:
    """Give up on a mail the model cannot answer for."""
    async with _session_factory() as session:
        row = await session.scalar(
            select(MailEvaluation).where(MailEvaluation.id == evaluation_id).with_for_update()
        )
        if row is None:
            return
        row.unusable_answers += 1
        if row.status == "pending" and row.unusable_answers >= MAX_UNUSABLE_ANSWERS:
            _finish(row, "failed", UNUSABLE)
        await session.commit()


async def _stage(evaluation_id: UUID, actions: list[Action]) -> int | None:
    async with _session_factory() as session:
        row = await _locked(session, evaluation_id)
        if row is None:
            return None
        # Read again: the records may have changed while the model was asked.
        source = await _source(session, row)
        if source is None:
            _finish(row, "skipped")
            await session.commit()
            return 0
        user, interaction = source
        interaction_id = interaction.id
        mail = mail_of(interaction)
        context = await load_context(session, user, interaction)
        accepted = accepted_actions(actions, mail, context)
        count = await stage_actions(session, user, interaction_id, accepted, context)
        row.proposal_count = count
        _finish(row, "done")
        await session.commit()
    return count


async def _delay(evaluation_id: UUID, seconds: float) -> None:
    """Wait at least as long as the provider asks."""
    async with _session_factory() as session:
        await session.execute(
            update(MailEvaluation)
            .where(MailEvaluation.id == evaluation_id)
            .values(
                next_attempt_at=func.greatest(
                    MailEvaluation.next_attempt_at,
                    datetime.now(UTC) + timedelta(seconds=seconds),
                )
            )
        )
        await session.commit()


def _log(evaluation_id: UUID, model: str, usage: Usage, proposals: int) -> None:
    logger.info(
        "Mail evaluation %s: model %s, %d input and %d output tokens, EUR %s, %d proposal(s)",
        evaluation_id,
        model,
        usage.input_tokens,
        usage.output_tokens,
        cost_of(model, usage.input_tokens, usage.output_tokens, price=_price()),
        proposals,
    )


def _report(call: AiCall, usage: Usage) -> None:
    call.report(
        usage.input_tokens,
        usage.output_tokens,
        usage.cached_input_tokens,
        usage.reasoning_tokens,
    )


async def _evaluate(evaluation_id: UUID) -> None:
    request = await _claim(evaluation_id)
    if request is None:
        return
    client: InferenceClient = inference_client.build_client()
    try:
        # An answer nobody can use is a failure of the integration too.
        async with (
            recording("mail_ai", ProviderError, UnusableAnswer),
            # Required: a lost row would weaken the cap, so the job fails before
            # anything is staged.
            recorded(
                user_id=request.user_id,
                feature="mail_evaluation",
                provider=urlsplit(settings.mail_ai_base_url).hostname or "unknown",
                model=request.model,
                ref_type="interaction",
                ref_id=request.interaction_id,
                price=_price(),
                required=True,
            ) as call,
        ):
            try:
                answer = await client.complete_json(request.messages, answer_schema(), call)
            except UnusableAnswer as exc:
                _report(call, exc.usage)
                raise
            _report(call, answer.usage)
            actions = parse_answer(answer.data)
            if actions is None:
                raise UnusableAnswer(
                    "The AI provider's answer does not match the schema", answer.usage
                )
    except ProviderError as exc:
        if exc.retry_after is not None:
            await _delay(evaluation_id, exc.retry_after)
        raise
    except UnusableAnswer as exc:
        await _count_unusable(evaluation_id)
        _log(evaluation_id, request.model, exc.usage, 0)
        raise
    count = await _stage(evaluation_id, actions)
    _log(evaluation_id, request.model, answer.usage, count or 0)


@jobs_app.task(name="evaluate_mail", queue=RESEARCH_QUEUE)
async def evaluate_mail(*, evaluation_id: str) -> None:
    """Ask the AI about one filed mail and stage what it suggests."""
    if settings.missing_mail_ai_settings():
        return
    try:
        await _evaluate(UUID(evaluation_id))
    except (ProviderError, UnusableAnswer):
        raise
    except Exception as exc:
        # The job's traceback is logged, and a database error quotes its values.
        raise EvaluationError(f"Mail evaluation failed ({type(exc).__name__})") from None


async def defer_evaluation(evaluation_id: UUID) -> None:
    """Queue one evaluation. One already waiting does the same work."""
    try:
        await evaluate_mail.configure(
            queueing_lock=f"mail-ai:{evaluation_id}", priority=PRIORITY
        ).defer_async(evaluation_id=str(evaluation_id))
    except AlreadyEnqueued:
        logger.info("Mail evaluation %s is already queued", evaluation_id)


async def _add_new(session: AsyncSession, now: datetime) -> None:
    """A row for each recently filed mail that has none, due at once."""
    found = await session.execute(
        select(InboundMail.id, InboundMail.user_id)
        .join(Interaction, Interaction.id == InboundMail.interaction_id)
        .join(User, User.id == InboundMail.user_id)  # type: ignore[arg-type]
        .join(GoogleMailSync, GoogleMailSync.user_id == InboundMail.user_id)
        .outerjoin(MailEvaluation, MailEvaluation.inbound_mail_id == InboundMail.id)
        .where(
            MailEvaluation.id.is_(None),
            live(Interaction),
            Interaction.occurred_at >= now - MAX_AGE,
            User.is_active.is_(True),  # type: ignore[attr-defined]
        )
    )
    # By this process's clock, as the sweep compares it; the database's is a
    # moment ahead of `now` here.
    rows = [
        {"inbound_mail_id": mail_id, "user_id": user_id, "next_attempt_at": now}
        for mail_id, user_id in found
    ]
    if rows:
        await session.execute(
            insert(MailEvaluation).on_conflict_do_nothing(index_elements=["inbound_mail_id"]),
            rows,
        )


@jobs_app.periodic(cron="*/5 * * * *")
@jobs_app.task(
    name="sweep_mail_evaluations", queue=DEFAULT_QUEUE, queueing_lock="sweep_mail_evaluations"
)
async def sweep_mail_evaluations(timestamp: int) -> None:
    """Find newly filed mails, give up on old ones, and queue what is due."""
    if settings.missing_mail_ai_settings():
        return
    now = datetime.now(UTC)
    cutoff = now - MAX_AGE
    async with _session_factory() as session:
        await _add_new(session, now)
        too_old = (
            select(InboundMail.id)
            .join(Interaction, Interaction.id == InboundMail.interaction_id)
            .where(Interaction.occurred_at < cutoff)
        )
        await session.execute(
            update(MailEvaluation)
            .where(MailEvaluation.status == "pending", MailEvaluation.inbound_mail_id.in_(too_old))
            .values(status="failed", error=TOO_OLD, finished_at=now)
        )
        due = list(
            await session.scalars(
                select(MailEvaluation.id)
                .where(MailEvaluation.status == "pending", MailEvaluation.next_attempt_at <= now)
                .order_by(MailEvaluation.next_attempt_at)
            )
        )
        await session.commit()
    # After the commit: a deferred job is visible to the worker at once.
    for evaluation_id in due:
        await defer_evaluation(evaluation_id)
