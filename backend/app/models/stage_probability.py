"""The operator's default win probability per stage in play (#120).

Configuration, not a record: no archive, no history. A stage with no row uses
DEFAULT_STAGE_PROBABILITIES, so nothing has to be backfilled and a fresh
account starts from the values recorded in the repo.
"""

from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class StageProbability(Base):
    """One user's default probability for one stage in play."""

    __tablename__ = "stage_probabilities"
    __table_args__ = (
        CheckConstraint("probability BETWEEN 0 AND 100", name="ck_stage_probabilities_range"),
    )

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), primary_key=True
    )
    # One of IN_PLAY_STAGES, enforced by the schema, like Deal.stage.
    stage: Mapped[str] = mapped_column(String, primary_key=True)
    probability: Mapped[int]
