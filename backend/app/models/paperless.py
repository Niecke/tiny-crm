from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, false, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# `queued`: waiting for the worker. `uploading`: the POST is under way.
# `processing`: Paperless has the file and is consuming it. Then `done` or
# `failed`. The running ones are what a new file makes out of date and what the
# page polls on.
RUNNING_STATUSES = ("queued", "uploading", "processing")


class PaperlessHandover(Base):
    """A document's copy in Paperless-ngx, and how getting it there went (#481).

    A table of its own, not columns on `documents`: the worker writes here, and
    a write to the document would bump its `version` and `updated_at` — a 409
    for whoever has the edit form open.
    """

    __tablename__ = "paperless_handovers"

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str]
    # Paperless' consumption task, and the document it made of the file.
    task_id: Mapped[str | None]
    paperless_document_id: Mapped[int | None]
    error: Mapped[str | None]
    # The file was replaced since: Paperless holds the older one.
    outdated: Mapped[bool] = mapped_column(server_default=false())
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
