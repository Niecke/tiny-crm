"""Everything one account has stored, as one ZIP (#143).

The operator's copy of their own data: every record, archived ones included,
its change history, and the current file of every document. One JSON file per
record type, each a list of rows in the shape the API returns them in, so an
amount stays a string and a date stays ISO 8601.

What is left out, on purpose: credentials and sessions (password hash, MFA
secret and recovery codes, API-token hashes, refresh sessions, Google OAuth
tokens and the Google sync and Gmail reading bookkeeping, the AI research
settings with their keys). None of it is data *about* anyone, and a copy of it
in a downloaded file is a copy that can leak. The log of AI research runs is
left out too; what a run proposed is among the proposals. So are the log of AI
requests with their tokens and cost (`ai_usage`), the record of
filed mails (`inbound_mails`: hashes only), the state of their AI
evaluation (`mail_evaluations`) and the unused `mail_inboxes`. The
mails themselves are interactions and are exported as such.

The archive is written to a spooled temporary file: in memory while small, on
disk past SPOOL_BYTES, so a large document store does not have to fit in RAM.
"""

from __future__ import annotations

import json
import logging
import re
import tempfile
import zipfile
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any

from botocore.exceptions import ClientError
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import AuditEvent
from app.auth.api_tokens import ApiToken
from app.auth.users import User
from app.models.business_card import BusinessCardScanRow
from app.models.contact import Contact
from app.models.deal import Deal, DealStageEvent
from app.models.document import EXTENSIONS, Document
from app.models.interaction import Interaction
from app.models.lead import LeadBlock, LeadCandidate
from app.models.letter import Letter
from app.models.letter_sender import UserLetterSender
from app.models.note import Note
from app.models.organization import Organization
from app.models.profile import Profile
from app.models.project import Project
from app.models.proposal import AgentProposal
from app.models.sequence import SequenceEnrollment, SequenceTemplate
from app.models.task import Task
from app.models.watch import Watch, WatchCheck
from app.routers import organizations, projects, proposals, sequences, watches
from app.schemas.audit import AuditEventRead
from app.schemas.contact import ContactRead
from app.schemas.deal import DealRead
from app.schemas.document import DocumentRead
from app.schemas.interaction import InteractionRead
from app.schemas.lead import LeadBlockRead, LeadCandidateRead
from app.schemas.letter import LetterRead
from app.schemas.letter_sender import UserLetterSenderRead
from app.schemas.note import NoteRead
from app.schemas.profile import ProfileRead
from app.schemas.sequence import SequenceTemplateRead
from app.schemas.task import TaskRead
from app.schemas.watch import WatchCheckRead
from app.storage import get_object_stream
from app.version import APP_VERSION, GIT_COMMIT

logger = logging.getLogger(__name__)

SPOOL_BYTES = 10 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
FORMAT_VERSION = 1

Row = dict[str, Any]


def _dump(items: Sequence[BaseModel]) -> list[Row]:
    return [item.model_dump(mode="json") for item in items]


def _file_name(doc: Document) -> str:
    """The title as a file name inside the ZIP: no path separators, no control
    characters, never empty."""
    stem = re.sub(r"[\x00-\x1f\x7f/\\]", "_", doc.title).strip(" .") or "document"
    return f"{stem}.{EXTENSIONS[doc.format]}"


async def _records(session: AsyncSession, user: User) -> dict[str, list[Row]]:
    """Every row the user owns, per type. No live() filter: archived rows are
    the user's data as much as the ones in use."""
    uid = user.id

    async def rows(model: Any) -> Sequence[Any]:
        result = await session.execute(select(model).where(model.user_id == uid).order_by(model.id))
        return result.scalars().all()

    org_rows = await session.execute(
        select(Organization)
        .where(Organization.user_id == uid)
        .add_columns(organizations._contact_count_column())
        .order_by(Organization.id)
    )
    watch_rows = await session.execute(
        select(Watch)
        .where(Watch.user_id == uid)
        .add_columns(watches._count_column("found"), watches._count_column(None))
        .order_by(Watch.id)
    )
    proposal_rows = await session.execute(
        select(AgentProposal)
        .where(AgentProposal.user_id == uid)
        .add_columns(ApiToken.name)
        .outerjoin(ApiToken, ApiToken.id == AgentProposal.api_token_id)
        .order_by(AgentProposal.id)
    )
    stage_events = await session.execute(
        select(DealStageEvent)
        .join(Deal, Deal.id == DealStageEvent.deal_id)
        .where(Deal.user_id == uid)
        .order_by(DealStageEvent.changed_at, DealStageEvent.id)
    )

    # One row or none, keyed by the user: not something `rows` can order.
    letter_senders = await session.execute(
        select(UserLetterSender).where(UserLetterSender.user_id == uid)
    )

    return {
        "contacts": _dump([ContactRead.model_validate(r) for r in await rows(Contact)]),
        "organizations": _dump(
            [organizations._to_read(org, count) for org, count in org_rows.all()]
        ),
        "deals": _dump([DealRead.model_validate(r) for r in await rows(Deal)]),
        "deal_stage_events": [
            {
                "id": str(e.id),
                "deal_id": str(e.deal_id),
                "from_stage": e.from_stage,
                "to_stage": e.to_stage,
                "changed_at": e.changed_at.isoformat(),
                "lost_reason": e.lost_reason,
            }
            for e in stage_events.scalars().all()
        ],
        "letters": _dump([LetterRead.model_validate(r) for r in await rows(Letter)]),
        "letter_sender": _dump(
            [UserLetterSenderRead.model_validate(r) for r in letter_senders.scalars().all()]
        ),
        "tasks": _dump([TaskRead.model_validate(r) for r in await rows(Task)]),
        "interactions": _dump([InteractionRead.model_validate(r) for r in await rows(Interaction)]),
        "projects": _dump([projects._to_read(r) for r in await rows(Project)]),
        "profiles": _dump([ProfileRead.model_validate(r) for r in await rows(Profile)]),
        "documents": _dump([DocumentRead.model_validate(r) for r in await rows(Document)]),
        "watches": _dump(
            [watches._to_read(w, found, checks) for w, found, checks in watch_rows.all()]
        ),
        "watch_checks": _dump([WatchCheckRead.model_validate(r) for r in await rows(WatchCheck)]),
        "notes": _dump([NoteRead.model_validate(r) for r in await rows(Note)]),
        # Drafts not yet reviewed. Without the photos, which are only kept until
        # read and which rows() does not load (they are deferred).
        "business_card_scans": [
            {
                "id": str(s.id),
                "status": s.status,
                "created_at": s.created_at.isoformat(),
                "reading": s.reading,
            }
            for s in await rows(BusinessCardScanRow)
        ],
        "lead_candidates": _dump(
            [LeadCandidateRead.model_validate(r) for r in await rows(LeadCandidate)]
        ),
        "lead_blocks": _dump([LeadBlockRead.model_validate(r) for r in await rows(LeadBlock)]),
        "proposals": _dump([proposals._read(p, name, {}) for p, name in proposal_rows.all()]),
        "sequence_templates": _dump(
            [SequenceTemplateRead.model_validate(r) for r in await rows(SequenceTemplate)]
        ),
        "sequence_enrollments": _dump(
            await sequences.read_enrollments(session, await rows(SequenceEnrollment))
        ),
        "history": _dump([AuditEventRead.model_validate(r) for r in await rows(AuditEvent)]),
    }


def _profile(user: User) -> Row:
    # Named fields only, never the row: the user table also holds the
    # password hash and the MFA secret.
    return {
        "id": str(user.id),
        "email": user.email,
        "name": user.name,
        "password_changed_at": (
            user.password_changed_at.isoformat() if user.password_changed_at else None
        ),
        "mfa_enabled_at": user.mfa_enabled_at.isoformat() if user.mfa_enabled_at else None,
    }


def _write_json(archive: zipfile.ZipFile, name: str, data: object) -> None:
    archive.writestr(name, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


async def build_export(session: AsyncSession, user: User) -> tempfile.SpooledTemporaryFile[bytes]:
    """The whole export, positioned at its start. The caller closes it."""
    records = await _records(session, user)
    documents = (
        (
            await session.execute(
                select(Document).where(Document.user_id == user.id).order_by(Document.id)
            )
        )
        .scalars()
        .all()
    )

    out: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(max_size=SPOOL_BYTES)
    missing: list[str] = []
    try:
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            _write_json(archive, "profile.json", _profile(user))
            for name, rows in records.items():
                _write_json(archive, f"{name}.json", rows)

            for doc in documents:
                stream = get_object_stream(doc.storage_key)
                try:
                    first = await anext(stream, b"")
                except ClientError as error:
                    # A row whose file is gone from the bucket must not make
                    # the whole export impossible; it is named in the
                    # manifest instead of being dropped without a word.
                    logger.warning("Export: file of document %s not readable: %s", doc.id, error)
                    missing.append(str(doc.id))
                    continue
                path = f"documents/{doc.id}/{_file_name(doc)}"
                with archive.open(path, "w", force_zip64=True) as target:
                    target.write(first)
                    async for chunk in stream:
                        target.write(chunk)

            _write_json(
                archive,
                "manifest.json",
                {
                    "format_version": FORMAT_VERSION,
                    "exported_at": datetime.now(UTC).isoformat(),
                    "app_version": APP_VERSION,
                    "git_commit": GIT_COMMIT,
                    "user_id": str(user.id),
                    "counts": {name: len(rows) for name, rows in records.items()},
                    "documents_missing_file": missing,
                },
            )
    except BaseException:
        out.close()
        raise
    out.seek(0)
    return out


def iter_file(file: tempfile.SpooledTemporaryFile[bytes]) -> Iterator[bytes]:
    """Stream the finished archive out, closing (and so deleting) it after."""
    try:
        while chunk := file.read(CHUNK_BYTES):
            yield chunk
    finally:
        file.close()
