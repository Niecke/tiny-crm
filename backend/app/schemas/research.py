from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, StringConstraints

ResearchTarget = Literal["contact", "organization"]
ResearchFocus = Literal["full", "contact_details", "executives"]
ResearchStatus = Literal["queued", "running", "succeeded", "failed"]
SearchProvider = Literal["none", "tavily"]

# A key goes into an HTTP header: printable ASCII and nothing else. Empty is
# allowed, and clears the stored key.
ApiKey = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=500, pattern=r"^[\x20-\x7e]*$")
]


class ResearchSettingsUpdate(BaseModel):
    api_base_url: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    model_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    # Omitted or null: the stored key is kept. "": it is removed.
    api_key: ApiKey | None = None
    search_provider: SearchProvider = "none"
    search_api_key: ApiKey | None = None


class ResearchSettingsRead(BaseModel):
    """Never a key, only whether there is one."""

    # Whether the server has RESEARCH_ENCRYPTION_KEY: without it nothing can be saved.
    configured: bool
    api_base_url: str | None = None
    model_name: str | None = None
    has_api_key: bool = False
    search_provider: SearchProvider = "none"
    has_search_api_key: bool = False


class ProviderCheck(BaseModel):
    ok: bool
    error: str | None = None


class ResearchSettingsTest(BaseModel):
    llm: ProviderCheck
    # None when no search provider is chosen.
    search: ProviderCheck | None = None


class ResearchRunCreate(BaseModel):
    target_type: ResearchTarget
    target_id: UUID
    focus: ResearchFocus = "full"


class ResearchRunRead(BaseModel):
    id: UUID
    target_type: ResearchTarget
    target_id: UUID
    focus: ResearchFocus
    status: ResearchStatus
    # How many the run staged, and how many of those are still to be decided.
    proposal_count: int
    pending_count: int = 0
    error: str | None = None
    created_at: datetime
    finished_at: datetime | None = None

    model_config = {"from_attributes": True}
