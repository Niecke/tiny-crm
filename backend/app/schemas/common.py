"""Field types shared by more than one schema.

An amount is spelled the same way wherever it appears. A second definition of
"money" would drift from the first, and then a day rate heard from a contact
and a rate quoted on a deal would validate differently while claiming to be the
same kind of number.
"""

from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from app.recurrence import as_aware

# ISO 4217, normalised to upper case so "eur" and "EUR" are one currency rather
# than two columns in a report.
Currency = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z]{3}$")]

# 14 digits with 2 after the point — up to 999,999,999,999.99, which is more
# headroom than a solo business needs and still fits Numeric(14, 2).
Money = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]


# A datetime in a request body. No UTC offset means UTC, and a date alone means
# 00:00 UTC (#711): a naive value cannot be compared with `datetime.now(UTC)` or
# a stored one. A value that has an offset is left as it was sent.
UtcDefaultDatetime = Annotated[datetime, AfterValidator(as_aware)]


class VersionedUpdate(BaseModel):
    """What every PATCH body starts from: the version it was edited from.

    Optional. Sent, it makes the save conditional — refused with 409 if the
    record was saved by someone else since it was loaded, instead of silently
    overwriting their change (#142). An edit form sends it; a one-field toggle
    like "done" does not need to.
    """

    version: int | None = None


def reject_explicit_null(body: BaseModel, fields: Iterable[str]) -> None:
    """Refuse a PATCH that sends `null` for a column that cannot hold one.

    Leaving the field out means "keep it"; `null` would be a 500 from the
    database instead of a 422 that says which field was wrong.
    """
    for field in fields:
        if field in body.model_fields_set and getattr(body, field) is None:
            raise ValueError(f"{field} cannot be null")
