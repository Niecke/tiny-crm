"""What one user may spend on business cards (#630).

A scan is a paid read, up to 10 MB of photos in Postgres and a job on the
`cards` queue; an import stores a document. A superuser sets the numbers
(PUT /admin/card-limits); until then the defaults here apply.
"""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.card_limits import CardLimits


@dataclass(frozen=True)
class Limits:
    # POST /business-cards/scan and /import per user and rate limit window.
    scans_per_window: int = 30
    imports_per_window: int = 30
    # Scans of one user waiting to be read (`pending` or `reading`).
    max_waiting_scans: int = 20


DEFAULT_CARD_LIMITS = Limits()


async def card_limits(session: AsyncSession) -> Limits:
    """The stored limits, else the defaults."""
    row = await session.get(CardLimits, 1)
    if row is None:
        return DEFAULT_CARD_LIMITS
    return Limits(row.scans_per_window, row.imports_per_window, row.max_waiting_scans)
