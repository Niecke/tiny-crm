"""Business card scans waiting to be read or reviewed (#287).

Plain `Base`, not `Record`: a draft has no archive, history or search. It is
gone once imported or discarded, and the worker sweeps what nobody reviews
(app/jobs/business_cards.py).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, LargeBinary, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class BusinessCardScanRow(Base):
    __tablename__ = "business_card_scans"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    # pending, reading, ready or failed.
    status: Mapped[str] = mapped_column(String, default="pending", server_default="pending")
    # The photos, only until the card is read. Deferred, so no query for a list
    # or a draft loads them by accident.
    front: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    back: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    # CardReading and CardReadUsage as JSON, once the scan is ready.
    reading: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # Why it failed, in words safe to show the operator.
    error: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
