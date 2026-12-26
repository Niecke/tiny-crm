"""The limits on business-card scanning (#630), set on the System page.

Configuration, not a record, like CompanySettings: one row for the whole
installation, the last save wins. With no row the defaults in
app/card_limits.py apply.
"""

from sqlalchemy import CheckConstraint, SmallInteger
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CardLimits(Base):
    """A single row with id 1."""

    __tablename__ = "card_limits"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_card_limits_single_row"),
        CheckConstraint(
            "scans_per_window >= 1 AND imports_per_window >= 1 AND max_waiting_scans >= 1",
            name="ck_card_limits_positive",
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    scans_per_window: Mapped[int]
    imports_per_window: Mapped[int]
    max_waiting_scans: Mapped[int]
