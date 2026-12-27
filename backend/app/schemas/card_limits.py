"""The limits on business-card scanning (#630).

The bounds are on `Update` only, which replaces everything.
"""

from pydantic import BaseModel, ConfigDict, Field


class CardLimitsRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    scans_per_window: int
    imports_per_window: int
    max_waiting_scans: int
    # RATE_LIMIT_WINDOW_SECONDS, which the two budgets count in. Not set here.
    window_seconds: int


class CardLimitsUpdate(BaseModel):
    scans_per_window: int = Field(ge=1, le=1000)
    imports_per_window: int = Field(ge=1, le=1000)
    # Each waiting scan holds up to 10 MB of photos in Postgres.
    max_waiting_scans: int = Field(ge=1, le=100)
