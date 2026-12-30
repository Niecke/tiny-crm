"""Recording what each AI request cost, and adding it up (#701).

One row in `ai_usage` per HTTP request to a model. The caller opens `recorded()`
around the call and says who it is for; the client, which alone knows whether a
request really went out, marks it on the `AiCall` it is handed.

Nothing here keeps or logs a prompt, an answer, a key or an error's text.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.users import User
from app.config import ModelPrice, settings
from app.db import _session_factory
from app.models.ai_usage import AiUsage
from app.schemas.ai_usage import (
    ModelUsage,
    TenantUsageMonth,
    UsageMonth,
    UsageTotals,
    UserUsage,
)

logger = logging.getLogger(__name__)

# A record that takes longer is given up: the answer it is about is waiting.
RECORD_TIMEOUT_SECONDS = 5

Feature = Literal["business_card", "research", "research_test", "mail_evaluation"]


def cost_of(
    model: str,
    input_tokens: int | None,
    output_tokens: int | None,
    cached_input_tokens: int | None = None,
    *,
    price: ModelPrice | None = None,
) -> Decimal | None:
    """EUR for one request, or None without a price or without tokens. `price`
    wins over AI_PRICES_EUR."""
    price = price or settings.ai_prices_eur.get(model)
    if price is None or input_tokens is None or output_tokens is None:
        return None
    cached = min(cached_input_tokens or 0, input_tokens)
    cached_price = price.input if price.cached_input is None else price.cached_input
    cost = (
        (input_tokens - cached) * price.input + cached * cached_price + output_tokens * price.output
    ) / 1_000_000
    return cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


class _Computed:
    """`report` works the cost out itself."""


class AiCall:
    """What a client knows about its one request."""

    def __init__(self, model: str, price: ModelPrice | None = None) -> None:
        self.model = model
        self.price = price
        self.sent = False
        self.timeout = False
        self.failed = False
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None
        self.cached_input_tokens: int | None = None
        self.reasoning_tokens: int | None = None
        self.cost_eur: Decimal | None = None

    def started(self) -> None:
        """The request is about to go out: it gets a row, however it ends."""
        self.sent = True

    def timed_out(self) -> None:
        self.timeout = True

    def unusable(self) -> None:
        """The answer arrived and is no use, without an exception to say so."""
        self.failed = True

    def report(
        self,
        input_tokens: int | None,
        output_tokens: int | None,
        cached: int | None = None,
        reasoning: int | None = None,
        *,
        model: str | None = None,
        cost: Decimal | None | type[_Computed] = _Computed,
    ) -> None:
        """What the provider says the request used. `cost` is for a request
        that ran on several models, whose prices only the client can apply."""
        self.model = model or self.model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cached_input_tokens = cached
        self.reasoning_tokens = reasoning
        if cost is None or isinstance(cost, Decimal):
            self.cost_eur = cost
        else:
            self.cost_eur = cost_of(
                self.model, input_tokens, output_tokens, cached, price=self.price
            )


async def _write(row: AiUsage, *, required: bool) -> None:
    try:
        async with asyncio.timeout(RECORD_TIMEOUT_SECONDS), _session_factory() as session:
            session.add(row)
            await session.commit()
    except Exception as exc:
        # Only the type: a database error quotes its values.
        logger.error("AI usage of %s not recorded: %s", row.feature, type(exc).__name__)
        if required:
            raise


@asynccontextmanager
async def recorded(
    *,
    user_id: UUID | None,
    feature: Feature,
    provider: str,
    model: str,
    ref_type: str | None = None,
    ref_id: UUID | None = None,
    price: ModelPrice | None = None,
    required: bool = False,
) -> AsyncIterator[AiCall]:
    """Write one row when the block ends, if a request was sent in it. The
    exception, a cancellation too, always goes on.

    A row that cannot be written is logged and the answer is kept, unless
    `required`: then a block that succeeded raises.
    """
    call = AiCall(model, price)
    began = time.monotonic()
    failed = False
    try:
        yield call
    except BaseException:
        failed = True
        raise
    finally:
        if call.sent:
            row = AiUsage(
                user_id=user_id,
                feature=feature,
                provider=provider,
                model=call.model,
                input_tokens=call.input_tokens,
                cached_input_tokens=call.cached_input_tokens,
                output_tokens=call.output_tokens,
                reasoning_tokens=call.reasoning_tokens,
                cost_eur=call.cost_eur,
                status="timeout" if call.timeout else "error" if failed or call.failed else "ok",
                duration_ms=round((time.monotonic() - began) * 1000),
                ref_type=ref_type,
                ref_id=ref_id,
            )
            # An error already on its way is not replaced by one of ours.
            await _write(row, required=required and not failed)


# --- Adding it up ---------------------------------------------------------------


def month_start(now: datetime, months_back: int = 0) -> datetime:
    """Midnight on the 1st of `now`'s month in BRIEFING_TIMEZONE, or of one
    `months_back` before it. The month of the pages and of the mail AI cap."""
    local = now.astimezone(ZoneInfo(settings.briefing_timezone))
    year, month = divmod(local.year * 12 + local.month - 1 - months_back, 12)
    return local.replace(
        year=year, month=month + 1, day=1, hour=0, minute=0, second=0, microsecond=0
    )


@dataclass(frozen=True)
class _Group:
    """The rows of one month, user, feature, provider and model, added up."""

    month: str
    user_id: UUID | None
    feature: str
    provider: str
    model: str
    totals: UsageTotals


async def _groups(
    session: AsyncSession, now: datetime, months: int, user_id: UUID | None
) -> list[_Group]:
    # Truncated in local time: a request at 00:30 on the 1st is the new month's.
    month = func.date_trunc("month", func.timezone(settings.briefing_timezone, AiUsage.created_at))
    by = (month, AiUsage.user_id, AiUsage.feature, AiUsage.provider, AiUsage.model)
    query = (
        select(
            *by,
            func.count(),
            func.count().filter(AiUsage.status != "ok"),
            func.coalesce(func.sum(AiUsage.input_tokens), 0),
            func.coalesce(func.sum(AiUsage.output_tokens), 0),
            func.sum(AiUsage.cost_eur),
            # A failed request without tokens has nothing a price could apply to.
            func.count().filter(
                AiUsage.cost_eur.is_(None),
                or_(
                    AiUsage.status == "ok",
                    AiUsage.input_tokens.is_not(None),
                    AiUsage.output_tokens.is_not(None),
                ),
            ),
        )
        .where(AiUsage.created_at >= month_start(now, months - 1))
        .group_by(*by)
    )
    if user_id is not None:
        query = query.where(AiUsage.user_id == user_id)
    return [
        _Group(
            month=f"{start:%Y-%m}",
            user_id=user,
            feature=feature,
            provider=provider,
            model=model,
            totals=UsageTotals(
                requests=requests,
                failed=failed,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_eur=cost,
                unpriced=unpriced,
            ),
        )
        for (
            start,
            user,
            feature,
            provider,
            model,
            requests,
            failed,
            input_tokens,
            output_tokens,
            cost,
            unpriced,
        ) in await session.execute(query)
    ]


def _add(groups: Sequence[_Group]) -> UsageTotals:
    totals = [g.totals for g in groups]
    costs = [t.cost_eur for t in totals if t.cost_eur is not None]
    return UsageTotals(
        requests=sum(t.requests for t in totals),
        failed=sum(t.failed for t in totals),
        input_tokens=sum(t.input_tokens for t in totals),
        output_tokens=sum(t.output_tokens for t in totals),
        cost_eur=sum(costs, Decimal(0)) if costs else None,
        unpriced=sum(t.unpriced for t in totals),
    )


def _months(groups: list[_Group]) -> list[tuple[str, list[_Group]]]:
    """Newest first. A month without requests is not there."""
    found: dict[str, list[_Group]] = {}
    for group in groups:
        found.setdefault(group.month, []).append(group)
    return sorted(found.items(), reverse=True)


def _by_model(groups: list[_Group]) -> list[ModelUsage]:
    found: dict[tuple[str, str, str], list[_Group]] = {}
    for group in groups:
        found.setdefault((group.feature, group.provider, group.model), []).append(group)
    return [
        ModelUsage(feature=feature, provider=provider, model=model, **_add(rows).model_dump())
        for (feature, provider, model), rows in sorted(found.items())
    ]


async def user_usage(
    session: AsyncSession, user_id: UUID, now: datetime, months: int
) -> list[UsageMonth]:
    """One user's months."""
    return [
        UsageMonth(month=month, by_model=_by_model(groups), **_add(groups).model_dump())
        for month, groups in _months(await _groups(session, now, months, user_id))
    ]


async def tenant_usage(session: AsyncSession, now: datetime, months: int) -> list[TenantUsageMonth]:
    """The installation's months, with each user's share."""
    groups = await _groups(session, now, months, None)
    ids = {g.user_id for g in groups if g.user_id is not None}
    rows = await session.execute(
        select(User.id, User.name, User.email).where(User.id.in_(ids))  # type: ignore[attr-defined,call-overload]
    )
    names: dict[UUID, str] = {id: name or email for id, name, email in rows}

    def by_user(month: list[_Group]) -> list[UserUsage]:
        found: dict[UUID | None, list[_Group]] = {}
        for group in month:
            found.setdefault(group.user_id, []).append(group)
        usage = [
            UserUsage(
                user_id=user_id,
                name=None if user_id is None else names.get(user_id),
                **_add(rows).model_dump(),
            )
            for user_id, rows in found.items()
        ]
        # The rows without a user last.
        return sorted(usage, key=lambda u: (u.name is None, (u.name or "").casefold()))

    return [
        TenantUsageMonth(
            month=month,
            by_model=_by_model(month_groups),
            by_user=by_user(month_groups),
            **_add(month_groups).model_dump(),
        )
        for month, month_groups in _months(groups)
    ]
