"""Handing a document over to Paperless-ngx (#481), in two jobs.

    `send_to_paperless`     uploads the file, once
    `check_paperless_task`  waits until Paperless has consumed it

The check is a job of its own so that OCR never holds the default queue's slot:
between two looks it is only a row waiting in the queue.

Paperless accepts the same bytes twice, so the send is what keeps it to one
copy. It asks for the file's checksum first, and it records `uploading` before
the POST: a run that finds that state knows an earlier one died around the
upload and does not repeat it.

Both jobs take the document's id and nothing else; the file, its metadata and
the token are read when the job runs. Neither writes to `documents`.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from procrastinate import JobContext, RetryStrategy
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import update

# The whole model registry: SQLAlchemy configures mappers against all of it on
# first query, and a relationship naming an unimported model fails.
import app.models  # noqa: F401
from app.config import settings
from app.db import _session_factory
from app.integrations import record_failure, record_ok
from app.jobs import DEFAULT_QUEUE, jobs_app
from app.models.document import EXTENSIONS, Document
from app.models.paperless import RUNNING_STATUSES, PaperlessHandover
from app.paperless_client import (
    PaperlessClient,
    PaperlessError,
    TransientPaperlessError,
    UncertainUploadError,
    get_paperless_client,
)
from app.storage import get_object_stream

logger = logging.getLogger(__name__)

# One try and four retries, waiting 4, 16, 64 and 256 seconds. Only for errors
# after which the file is certainly not in Paperless.
SEND_ATTEMPTS = 4
SEND_RETRY = RetryStrategy(
    max_attempts=SEND_ATTEMPTS,
    exponential_wait=4,
    retry_exceptions={TransientPaperlessError},
)


class StillProcessing(Exception):
    """Paperless has not finished consuming the file."""


# Every 15 seconds for about ten minutes.
CHECK_ATTEMPTS = 40
CHECK_RETRY = RetryStrategy(
    max_attempts=CHECK_ATTEMPTS,
    wait=15,
    retry_exceptions={StillProcessing, TransientPaperlessError},
)

INTERRUPTED = "The upload was interrupted. Try again: it first checks whether the file arrived."
# Paperless does not take text/markdown; to it a Markdown file is plain text.
_CONTENT_TYPES = {"pdf": "application/pdf"}


async def defer_send(document_id: UUID) -> None:
    """Queue the upload. One already waiting does the same work."""
    lock = f"paperless:{document_id}"
    try:
        await send_to_paperless.configure(lock=lock, queueing_lock=lock).defer_async(
            document_id=str(document_id)
        )
    except AlreadyEnqueued:
        logger.info("Paperless upload of document %s is already queued", document_id)


async def defer_check(document_id: UUID) -> None:
    lock = f"paperless-check:{document_id}"
    try:
        await check_paperless_task.configure(lock=lock, queueing_lock=lock).defer_async(
            document_id=str(document_id)
        )
    except AlreadyEnqueued:
        logger.info("Paperless check of document %s is already queued", document_id)


async def _set(document_id: UUID, when: tuple[str, ...], **values: Any) -> bool:
    """Write to the handover if it is in one of the states `when`. False when it
    is not, or is gone with its document."""
    async with _session_factory() as session:
        found = await session.scalar(
            update(PaperlessHandover)
            .where(
                PaperlessHandover.document_id == document_id,
                PaperlessHandover.status.in_(when),
            )
            .values(**values)
            .returning(PaperlessHandover.document_id)
        )
        await session.commit()
    return found is not None


async def _fail(document_id: UUID, error: str) -> None:
    await _set(document_id, RUNNING_STATUSES, status="failed", error=error)


async def _load(document_id: UUID) -> Document | None:
    """The document with its handover and organizations, detached."""
    async with _session_factory() as session:
        return await session.get(Document, document_id)


def _client() -> PaperlessClient:
    client = get_paperless_client()
    if client is None:
        raise PaperlessError(
            "Paperless is not configured in the worker; set "
            + ", ".join(settings.missing_paperless_settings())
        )
    return client


def _filename(doc: Document) -> str:
    stem = re.sub(r"[\x00-\x1f\x7f/\\]", "_", doc.title).strip(" .") or "document"
    return f"{stem}.{EXTENSIONS[doc.format]}"


async def _recording_failure(
    work: Awaitable[None],
    document_id: UUID,
    *,
    last_attempt: bool,
    retried: tuple[type[Exception], ...],
) -> None:
    """Run `work`; before an exception that no retry follows, write `failed` to
    the handover. The exception goes on, so the job shows on the System page."""
    try:
        try:
            await work
        except PaperlessError as exc:
            if not exc.about_one_file:
                await record_failure("paperless", str(exc))
            raise
    except retried as exc:
        if last_attempt:
            if isinstance(exc, StillProcessing):
                reason = (
                    "Paperless has not finished processing the file. Look at its task list "
                    "before trying again."
                )
            else:
                reason = f"{exc}. Try again later."
            await _fail(document_id, reason)
        raise
    except UncertainUploadError as exc:
        await _fail(document_id, f"{exc}. Try again: it first checks whether the file arrived.")
        raise
    except PaperlessError as exc:
        await _fail(document_id, str(exc))
        raise
    except asyncio.CancelledError:
        # The worker is shutting down and aborts the job; nothing runs it again.
        await _fail(document_id, INTERRUPTED)
        raise
    except Exception:
        # Not one of our messages, so it is not shown: the log has it.
        await _fail(document_id, "Sending to Paperless failed. See the System page.")
        raise


@jobs_app.task(name="send_to_paperless", queue=DEFAULT_QUEUE, retry=SEND_RETRY, pass_context=True)
async def send_to_paperless(context: JobContext, *, document_id: str) -> None:
    """Upload the document's current file. Deferred by POST /documents/{id}/paperless."""
    target = UUID(document_id)
    await _recording_failure(
        _send(target),
        target,
        last_attempt=context.job.attempts >= SEND_ATTEMPTS,
        retried=(TransientPaperlessError,),
    )


async def _send(document_id: UUID) -> None:
    # Cleared before the file is read: a replacement from here on sets it again.
    await _set(document_id, ("queued",), outdated=False)
    doc = await _load(document_id)
    if doc is None or doc.paperless is None:
        return
    status = doc.paperless.status
    if status == "processing":
        await defer_check(document_id)
        return
    if status == "uploading":
        # An earlier run died around the POST. Never POST blindly here.
        await _fail(document_id, INTERRUPTED)
        return
    if status != "queued":
        return

    client = _client()
    # At most 25 MB, the upload cap (app/routers/documents.py).
    content = b"".join([chunk async for chunk in get_object_stream(doc.storage_key)])
    existing = await client.find_by_checksum(hashlib.sha256(content).hexdigest())
    if existing is not None:
        await _set(
            document_id, ("queued",), status="done", paperless_document_id=existing, error=None
        )
        logger.info("Document %s is already in Paperless as %s", document_id, existing)
        return

    tag = await client.ensure_tag(settings.paperless_tag)
    # Only when it is unambiguous: none is better than a guess.
    correspondent = (
        await client.ensure_correspondent(doc.organizations[0].name)
        if len(doc.organizations) == 1
        else None
    )
    created = doc.created_at
    created = created.replace(tzinfo=UTC) if created.tzinfo is None else created.astimezone(UTC)

    if not await _set(document_id, ("queued",), status="uploading"):
        return
    try:
        task_id = await client.upload(
            content=content,
            filename=_filename(doc),
            content_type=_CONTENT_TYPES.get(doc.format, "text/plain"),
            title=doc.title,
            created=created,
            correspondent=correspondent,
            tags=[tag],
        )
    except TransientPaperlessError:
        # The file certainly did not arrive, so a retry may POST again.
        await _set(document_id, ("uploading",), status="queued")
        raise
    # Only an accepted upload: a read that works says nothing about the right to add.
    await record_ok("paperless")
    if await _set(
        document_id,
        ("uploading",),
        status="processing",
        task_id=task_id,
        sent_at=datetime.now(UTC),
    ):
        logger.info("Document %s uploaded to Paperless", document_id)
        await defer_check(document_id)


@jobs_app.task(
    name="check_paperless_task", queue=DEFAULT_QUEUE, retry=CHECK_RETRY, pass_context=True
)
async def check_paperless_task(context: JobContext, *, document_id: str) -> None:
    """See whether Paperless has consumed the upload, and record the outcome."""
    target = UUID(document_id)
    await _recording_failure(
        _check(target),
        target,
        last_attempt=context.job.attempts >= CHECK_ATTEMPTS,
        retried=(StillProcessing, TransientPaperlessError),
    )


async def _check(document_id: UUID) -> None:
    doc = await _load(document_id)
    if doc is None or doc.paperless is None or doc.paperless.status != "processing":
        return
    task_id = doc.paperless.task_id
    assert task_id is not None, "processing is only set together with the task id"
    task = await _client().task(task_id)
    if task is not None and task.status == "success" and task.document_id is not None:
        await _set(
            document_id,
            ("processing",),
            status="done",
            paperless_document_id=task.document_id,
            error=None,
        )
    elif task is not None and task.status in ("success", "failure", "revoked"):
        await _set(
            document_id,
            ("processing",),
            status="failed",
            error="Paperless could not process the file. See its task list.",
        )
    else:
        raise StillProcessing(f"Paperless is still processing document {document_id}")
