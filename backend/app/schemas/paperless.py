from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from app.config import settings


class PaperlessStatus(BaseModel):
    """Whether documents can be handed over to Paperless-ngx at all."""

    configured: bool


class PaperlessHandoverRead(BaseModel):
    """A document's copy in Paperless, or how far getting it there is."""

    status: Literal["queued", "uploading", "processing", "done", "failed"]
    error: str | None
    # The file was replaced since: Paperless has the older one.
    outdated: bool
    sent_at: datetime | None
    paperless_document_id: int | None = Field(exclude=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url(self) -> str | None:
        """The document in Paperless' web interface (VPN only)."""
        if not settings.paperless_public_url or self.paperless_document_id is None:
            return None
        base = settings.paperless_public_url.rstrip("/")
        return f"{base}/documents/{self.paperless_document_id}"

    model_config = {"from_attributes": True}
