"""Per-stage default probabilities, and the effective probability they give a
deal (#120).

A deal's own `probability` is what the operator typed and stays untouched; the
default for its stage is applied only when a figure is computed. So a typed
estimate stays distinguishable from a default, and changing a default moves
every deal that relies on it at once.

The default comes from the user's StageProbability row, else from
DEFAULT_STAGE_PROBABILITIES in the repo. Only stages in play have one.
"""

from uuid import UUID

from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.deal import DEFAULT_STAGE_PROBABILITIES, Deal
from app.models.stage_probability import StageProbability
from app.schemas.deal import DealRead

# (probability, is_default) per stage in play, in pipeline order.
StageDefaults = dict[str, tuple[int, bool]]


async def stage_defaults(session: AsyncSession, user_id: UUID) -> StageDefaults:
    """The user's saved defaults merged over the repo's, in pipeline order."""
    rows = await session.execute(
        select(StageProbability.stage, StageProbability.probability).where(
            StageProbability.user_id == user_id
        )
    )
    saved: dict[str, int] = {stage: probability for stage, probability in rows}
    return {
        stage: (saved[stage], False) if stage in saved else (default, True)
        for stage, default in DEFAULT_STAGE_PROBABILITIES.items()
    }


def effective_probability_sql(user_id: UUID) -> ColumnElement[int]:
    """`Deal.probability`, else the user's default for the deal's stage, else
    the repo's. NULL for a stage with no default (draft, decided stages).

    A correlated subquery rather than a join, so a query can use it without
    reshaping its FROM clause.
    """
    saved = (
        select(StageProbability.probability)
        .where(StageProbability.user_id == user_id, StageProbability.stage == Deal.stage)
        .scalar_subquery()
    )
    repo = case(DEFAULT_STAGE_PROBABILITIES, value=Deal.stage)
    return func.coalesce(Deal.probability, saved, repo)


def read_deal(deal: Deal, defaults: StageDefaults) -> DealRead:
    """DealRead with the effective probability filled in from `defaults`."""
    read = DealRead.model_validate(deal)
    if deal.probability is not None:
        read.effective_probability = deal.probability
        read.probability_source = "typed"
    elif deal.stage in defaults:
        read.effective_probability = defaults[deal.stage][0]
        read.probability_source = "stage_default"
    return read
