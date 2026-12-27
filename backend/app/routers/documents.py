from __future__ import annotations

import json
import logging
from typing import cast
from urllib.parse import quote
from uuid import UUID, uuid4

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from procrastinate.exceptions import ProcrastinateException
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import archived_is, require_archived, require_live, set_archived
from app.audit import check_version, erase_history, record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.body_limit import DEFAULT_MAX_BODY_BYTES, max_body
from app.config import settings
from app.db import contains, count_rows, get_session
from app.jobs.paperless import defer_check, defer_send
from app.links import filter_by_link, load_scoped
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.document import (
    EXTENSIONS,
    Document,
    document_contacts,
    document_deals,
    document_organizations,
)
from app.models.organization import Organization
from app.models.paperless import RUNNING_STATUSES, PaperlessHandover
from app.models.project import Project, project_documents
from app.pdf_preview import render_preview
from app.ratelimit import limit_per_user
from app.schemas.document import DocumentRead, DocumentUpdate
from app.schemas.page import Page
from app.storage import (
    StorageEraseError,
    delete_object_all_versions,
    get_object_stream,
    put_object,
    put_object_stream,
)
from app.tag_filter import has_tags
from app.uploads import checked_size

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/documents", tags=["documents"])

# Everything a document can be filed against: the API field, the relationship
# it fills, the model its ids are checked against, and the join table plus its
# column for the list filter.
LINKS = (
    ("contact_ids", "contacts", Contact, document_contacts, "contact_id"),
    ("organization_ids", "organizations", Organization, document_organizations, "organization_id"),
    ("deal_ids", "deals", Deal, document_deals, "deal_id"),
    ("project_ids", "projects", Project, project_documents, "project_id"),
)


async def _get_owned(session: AsyncSession, document_id: UUID, user: User) -> Document:
    doc = await session.get(Document, document_id)
    if doc is None or doc.user_id != user.id:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


async def _apply_links(
    session: AsyncSession, doc: Document, values: dict[str, object], user_id: UUID
) -> None:
    """Replace whichever link lists the caller sent, leaving the rest alone."""
    for field, attribute, model, _table, _column in LINKS:
        if field not in values:
            continue
        ids = cast(list[UUID], values[field])
        setattr(doc, attribute, await load_scoped(session, model, ids, user_id))


_MAX_BYTES = 25 * 1024 * 1024  # 25 MB
# The file plus the form's other fields and the multipart framing.
_upload_body = max_body(_MAX_BYTES + DEFAULT_MAX_BODY_BYTES, "File exceeds 25 MB limit")

_TAGS = TypeAdapter(list[str])

_ALLOWED_FORMATS = {
    "application/pdf": "pdf",
    "text/markdown": "markdown",
    "text/plain": "txt",
    # browsers sometimes send these for .md files
    "text/x-markdown": "markdown",
}
_ALLOWED_EXTENSIONS = {".pdf": "pdf", ".md": "markdown", ".markdown": "markdown", ".txt": "txt"}


def _detect_format(filename: str, content_type: str) -> str | None:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return _ALLOWED_FORMATS.get(content_type) or _ALLOWED_EXTENSIONS.get(ext)


async def _render_preview(file: UploadFile, fmt: str) -> bytes | None:
    """First page of a PDF as JPEG, or None for the other formats and for a PDF
    that cannot be rendered within the limits (app/pdf_preview.py).

    pymupdf needs the whole document at once, so the body is materialised there,
    after the size check has passed and one upload at a time."""
    if fmt != "pdf":
        return None
    return await render_preview(file)


def _content_type(fmt: str) -> str:
    return {"pdf": "application/pdf", "markdown": "text/markdown", "txt": "text/plain"}[fmt]


async def store_pdf(
    user_id: UUID, title: str, data: bytes, preview_image: bytes | None, contacts: list[Contact]
) -> Document:
    """Put a PDF the app made itself, and its preview, into the object store.

    The caller renders the preview (app/pdf_preview.py), before it opens the
    transaction: a render can take long, and must not hold a database connection.

    Returns the unsaved row: the caller adds and commits it together with what
    it belongs to. If a put fails, whatever did arrive is removed again.
    """
    doc_id = uuid4()
    key = f"{user_id}/{doc_id}"
    preview_key = f"{key}_preview"
    try:
        await put_object(key, data, _content_type("pdf"))
        if preview_image:
            await put_object(preview_key, preview_image, "image/jpeg")
    except Exception:
        try:
            await delete_object_all_versions(key)
            await delete_object_all_versions(preview_key)
        except Exception:
            logger.exception("Could not clean up after a failed upload of %s", key)
        raise
    return Document(
        id=doc_id,
        user_id=user_id,
        title=title,
        tags=[],
        format="pdf",
        size=len(data),
        storage_key=key,
        preview_key=preview_key if preview_image else None,
        contacts=contacts,
    )


@router.get("/", response_model=Page[DocumentRead])
async def list_documents(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    search: str | None = None,
    # "Everything filed against this record" — the question a document that
    # could only belong to a project could not answer.
    contact_id: UUID | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    deal_id: UUID | None = Query(default=None),
    project_id: UUID | None = Query(default=None),
    # Every given tag, exactly as GET /tags returns it: see app/tag_filter.py.
    tag: list[str] | None = Query(default=None),
    archived: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[DocumentRead]:
    q = select(Document).where(Document.user_id == user.id, archived_is(Document, archived))
    if search:
        q = q.where(contains(Document.title, search))
    if (tagged := has_tags(Document.tags, tag)) is not None:
        q = q.where(tagged)
    for target_id, (_field, _attr, _model, table, column) in zip(
        (contact_id, organization_id, deal_id, project_id), LINKS, strict=True
    ):
        if target_id is not None:
            q = filter_by_link(q, table, "document_id", column, target_id)
    total = await count_rows(session, q)
    result = await session.execute(
        q.order_by(Document.created_at.desc(), Document.id.asc()).offset(skip).limit(limit)
    )
    return Page[DocumentRead](
        items=[DocumentRead.model_validate(d) for d in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


# Uploading and replacing store a file and render its preview: one budget for both.
_limit_uploads = Depends(limit_per_user("uploads", "rate_limit_uploads"))


@router.post("/", response_model=DocumentRead, status_code=201, dependencies=[_limit_uploads])
@_upload_body
async def upload_document(
    file: UploadFile,
    title: str = Form(...),
    description: str | None = Form(default=None),
    tags: str = Form(default="[]"),
    # JSON arrays in form fields, like `tags` — multipart has no native list
    # type, and attaching at upload time is the whole point: a contract is
    # filed against its deal as it arrives, not in a second step.
    contact_ids: str = Form(default="[]"),
    organization_ids: str = Form(default="[]"),
    deal_ids: str = Form(default="[]"),
    project_ids: str = Form(default="[]"),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Document:
    size = checked_size(file, _MAX_BYTES)

    fmt = _detect_format(file.filename or "", file.content_type or "")
    if fmt is None:
        raise HTTPException(status_code=422, detail="Unsupported file type — use pdf, md, or txt")

    try:
        parsed_tags = _TAGS.validate_json(tags or "[]")
    except ValidationError as error:
        raise HTTPException(
            status_code=422, detail="Malformed tags: expected a JSON array of strings"
        ) from error
    try:
        links = {
            field: [UUID(i) for i in json.loads(raw or "[]")]
            for field, raw in (
                ("contact_ids", contact_ids),
                ("organization_ids", organization_ids),
                ("deal_ids", deal_ids),
                ("project_ids", project_ids),
            )
        }
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=f"Malformed link list: {error}") from error

    # Resolved *before* anything reaches S3: a bad or someone else's id has to
    # fail while the only cost is a rejected request, not after the object is
    # already in the bucket with no row to ever delete it.
    linked = {
        attribute: await load_scoped(session, model, links[field], user.id)
        for field, attribute, model, _table, _column in LINKS
    }

    doc_id = uuid4()
    key = f"{user.id}/{doc_id}"

    # Nothing is written yet. Ending the transaction returns the connection to
    # the pool: uploads queuing for a render must not take all of them.
    await session.commit()

    await file.seek(0)
    await put_object_stream(key, file.file, _content_type(fmt))

    preview_image = await _render_preview(file, fmt)
    preview_key = f"{key}_preview" if preview_image else None
    if preview_image and preview_key:
        await put_object(preview_key, preview_image, "image/jpeg")

    doc = Document(
        id=doc_id,
        user_id=user.id,
        title=title,
        description=description,
        tags=parsed_tags,
        format=fmt,
        size=size,
        storage_key=key,
        preview_key=preview_key,
        **linked,
    )
    session.add(doc)
    await session.commit()
    await session.refresh(doc)
    return doc


@router.get("/{document_id}", response_model=DocumentRead)
async def get_document(
    document_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Document:
    return await _get_owned(session, document_id, user)


@router.get("/{document_id}/content")
async def get_document_content(
    document_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> StreamingResponse:
    # Archived or not: putting a contract away must not make it unreadable.
    doc = await _get_owned(session, document_id, user)

    safe_ascii = (
        "".join(
            c
            for c in doc.title.encode("ascii", "ignore").decode()
            if 32 <= ord(c) < 127 and c not in ('"', "\\")
        ).strip()
        or "document"
    )
    ext = EXTENSIONS[doc.format]
    encoded_filename = quote(f"{doc.title}.{ext}")
    return StreamingResponse(
        get_object_stream(doc.storage_key),
        media_type=_content_type(doc.format),
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"{safe_ascii}.{ext}\"; filename*=UTF-8''{encoded_filename}"
            )
        },
    )


@router.get("/{document_id}/preview")
async def get_document_preview(
    document_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> StreamingResponse:
    doc = await _get_owned(session, document_id, user)
    if not doc.preview_key:
        raise HTTPException(status_code=404, detail="No preview available")
    return StreamingResponse(get_object_stream(doc.preview_key), media_type="image/jpeg")


@router.put("/{document_id}/content", response_model=DocumentRead, dependencies=[_limit_uploads])
@_upload_body
async def replace_document_content(
    document_id: UUID,
    file: UploadFile,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Document:
    doc = await _get_owned(session, document_id, user)
    require_live(doc, "Document")

    size = checked_size(file, _MAX_BYTES)

    fmt = _detect_format(file.filename or "", file.content_type or "")
    if fmt is None:
        raise HTTPException(status_code=422, detail="Unsupported file type — use pdf, md, or txt")

    before = snapshot(doc)
    # As in upload_document: no database connection held during the render.
    await session.commit()
    # Put under the same key — versioned bucket keeps the old version
    await file.seek(0)
    await put_object_stream(doc.storage_key, file.file, _content_type(fmt))

    preview_image = await _render_preview(file, fmt)
    if preview_image:
        preview_key = f"{doc.storage_key}_preview"
        await put_object(preview_key, preview_image, "image/jpeg")
        doc.preview_key = preview_key
    else:
        doc.preview_key = None

    doc.format = fmt
    doc.size = size
    record_update(session, user, doc, before)
    # Paperless has, or is about to get, the file this one replaces. In SQL, not
    # on doc.paperless: that was read before the upload, and the worker writes it.
    await session.execute(
        update(PaperlessHandover)
        .where(
            PaperlessHandover.document_id == doc.id,
            PaperlessHandover.status.in_((*RUNNING_STATUSES, "done")),
        )
        .values(outdated=True)
    )
    await session.commit()
    await session.refresh(doc)
    return doc


@router.post("/{document_id}/paperless", response_model=DocumentRead, status_code=202)
async def send_document_to_paperless(
    document_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Document:
    """Queue the document's file for Paperless-ngx. The worker does the upload.

    Safe to repeat: a finished or running hand-over comes back as it is, and the
    worker looks for the same bytes in Paperless before it uploads.
    """
    doc = await _get_owned(session, document_id, user)
    require_live(doc, "Document")
    if missing := settings.missing_paperless_settings():
        raise HTTPException(
            status_code=503,
            detail=f"Sending to Paperless is not set up: {', '.join(missing)} not configured",
        )
    unreachable = "Could not queue the upload. Try again."
    status = doc.paperless.status if doc.paperless else None
    if status == "processing":
        # Repairs a check job that got lost.
        try:
            await defer_check(doc.id)
        except ProcrastinateException as error:
            raise HTTPException(status_code=503, detail=unreachable) from error
    if status in ("done", "uploading", "processing"):
        return doc

    fresh = {
        "status": "queued",
        "error": None,
        "task_id": None,
        "paperless_document_id": None,
        "outdated": False,
        "requested_at": func.now(),
        "sent_at": None,
    }
    await session.execute(
        insert(PaperlessHandover)
        .values(document_id=doc.id, **fresh)
        .on_conflict_do_update(
            index_elements=[PaperlessHandover.document_id],
            set_=fresh,
            # The worker may have moved on since it was read above.
            where=PaperlessHandover.status.in_(("queued", "failed")),
        )
    )
    # Commit, then defer: the job is visible to the worker at once (app/jobs/).
    await session.commit()
    try:
        await defer_send(doc.id)
    except ProcrastinateException as error:
        logger.error("Paperless upload of document %s not queued: %s", doc.id, error)
        await session.execute(
            update(PaperlessHandover)
            .where(PaperlessHandover.document_id == doc.id, PaperlessHandover.status == "queued")
            .values(status="failed", error=unreachable)
        )
        await session.commit()
        raise HTTPException(status_code=503, detail=unreachable) from error
    await session.refresh(doc)
    return doc


@router.patch("/{document_id}", response_model=DocumentRead)
async def update_document(
    document_id: UUID,
    body: DocumentUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Document:
    doc = await _get_owned(session, document_id, user)
    require_live(doc, "Document")
    updates = body.model_dump(exclude_unset=True)
    check_version(doc, updates.pop("version", None), "Document")
    before = snapshot(doc)
    await _apply_links(session, doc, updates, user.id)
    for field, value in updates.items():
        # The link lists are handled above; setattr would assign raw ids.
        if not field.endswith("_ids"):
            setattr(doc, field, value)
    record_update(session, user, doc, before)
    await session.commit()
    await session.refresh(doc)
    return doc


@router.post("/{document_id}/archive", response_model=DocumentRead)
async def archive_document(
    document_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Document:
    """Put the document away. The file stays in the bucket and stays readable.

    Only the row is marked: nothing is moved or removed in storage, so
    restoring is the same file under the same key.
    """
    doc = await _get_owned(session, document_id, user)
    await set_archived(session, doc, True, user)
    return doc


@router.post("/{document_id}/restore", response_model=DocumentRead)
async def restore_document(
    document_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Document:
    """Bring an archived document back, still filed where it was."""
    doc = await _get_owned(session, document_id, user)
    await set_archived(session, doc, False, user)
    return doc


@router.delete("/{document_id}", status_code=204)
async def delete_document(
    document_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Erase the document and its file for good. Only once it has been archived.

    Every stored version of the file goes, delete markers included: the ones
    PUT /content kept on purpose as well as the current one. The same for its
    preview image, under `<storage_key>_preview` whether or not the document
    still has one — a replacement without a preview leaves the old preview's
    versions behind under that key. Then the row and its change history.

    Storage first: if the store refuses, the request fails with 502 and the
    row stays, so the erase can simply be tried again (#143).
    """
    doc = await _get_owned(session, document_id, user)
    require_archived(doc, "Document")
    try:
        await delete_object_all_versions(doc.storage_key)
        await delete_object_all_versions(doc.preview_key or f"{doc.storage_key}_preview")
    except (StorageEraseError, ClientError) as error:
        logger.error("Erasing the file of document %s failed: %s", doc.id, error)
        raise HTTPException(
            status_code=502,
            detail="Could not erase the stored file. Nothing was deleted; try again.",
        ) from error
    await erase_history(session, doc)
    await session.delete(doc)
    await session.commit()
