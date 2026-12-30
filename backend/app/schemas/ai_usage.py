"""What GET /ai-usage and GET /admin/ai-usage answer (#701)."""

from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel


class UsageTotals(BaseModel):
    requests: int
    # Ended in an error or a timeout.
    failed: int
    input_tokens: int
    output_tokens: int
    # Of the requests that have one; null if none has.
    cost_eur: Decimal | None
    # Requests that should have a cost and have none, so `cost_eur` is incomplete.
    unpriced: int


class ModelUsage(UsageTotals):
    feature: str
    provider: str
    model: str


class UserUsage(UsageTotals):
    # Both null for a system job or a deleted user.
    user_id: UUID | None
    # The name, else the e-mail address.
    name: str | None


class UsageMonth(UsageTotals):
    # "2026-12", in BRIEFING_TIMEZONE.
    month: str
    by_model: list[ModelUsage]


class TenantUsageMonth(UsageMonth):
    by_user: list[UserUsage]
