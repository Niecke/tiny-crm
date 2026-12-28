from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from sqlalchemy import (
    ColumnElement,
    DateTime,
    Select,
    String,
    case,
    cast,
    false,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import (
    archived_is,
    live,
    mark_archived,
    require_archived,
    require_live,
    set_archived,
)
from app.audit import AuditEvent, check_version, erase_history, record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.body_limit import DEFAULT_MAX_BODY_BYTES, max_body
from app.briefing import DayWindow
from app.config import settings
from app.db import contains, count_rows, get_session, reserved_id
from app.email_match import same_email
from app.google_sync import DELETED_TAG, queue_google_deletes
from app.importers.vcard import contact_to_vcard, contacts_to_vcards, import_vcards
from app.models.attention import (
    REPLY_DAYS,
    UNTOUCHED_DAYS,
    awaiting_reply,
    untouched,
    window_start,
)
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.document import Document, document_contacts
from app.models.interaction import Interaction, interaction_contacts
from app.models.note import Note
from app.models.organization import Organization
from app.models.project import Project
from app.models.task import Task
from app.routers.briefing import current_time
from app.routers.retention import record_retention
from app.schemas.contact import (
    ContactAttention,
    ContactCreate,
    ContactMerge,
    ContactRead,
    ContactSort,
    ContactSource,
    ContactUpdate,
    FreelancerAnswer,
    LifecycleStatus,
    RelationType,
)
from app.schemas.import_export import VCardImportSummary
from app.schemas.page import Page
from app.schemas.retention import RecordRetention
from app.schemas.timeline import TimelineItemRead, TimelineItemType
from app.tag_filter import has_tags
from app.uploads import checked_size

router = APIRouter(prefix="/contacts", tags=["contacts"])


async def _get_owned(session: AsyncSession, contact_id: UUID, user: User) -> Contact:
    contact = await session.get(Contact, contact_id)
    if contact is None or contact.user_id != user.id:
        raise HTTPException(status_code=404, detail="Contact not found")
    return contact


async def _check_organization(
    session: AsyncSession, organization_id: UUID | None, user: User
) -> None:
    """Refuse an organization_id that is missing or belongs to someone else.

    Without this the FK would accept any existing id, quietly filing a contact
    under another tenant's company — and leaking that company's name back on
    every read.
    """
    if organization_id is None:
        return
    organization = await session.get(Organization, organization_id)
    if organization is None or organization.user_id != user.id:
        raise HTTPException(status_code=404, detail="Organization not found")


def _reject_orphan_rate(known_day_rate: Decimal | None, rate_currency: str | None) -> None:
    """Refuse half of a rate.

    "800" is not a rate and "EUR" is not a number — the same rule the deals
    router applies to a volume with no unit. Neither half can be read back six
    months later without the other.
    """
    if known_day_rate is not None and rate_currency is None:
        raise HTTPException(
            status_code=422,
            detail="rate_currency is required when a known day rate is given",
        )
    if rate_currency is not None and known_day_rate is None:
        raise HTTPException(
            status_code=422,
            detail="rate_currency is only valid alongside a known day rate",
        )


def _merge_rate_fields(contact: Contact, updates: dict[str, Any]) -> None:
    """Validate the rate pair as it will be *after* this PATCH.

    A PATCH that sets only `known_day_rate` on a contact with no currency has
    to be refused even though the request never mentions a currency, so the
    check runs against the merged row rather than against what was sent.

    Clearing the rate clears the currency with it: a currency alone says
    nothing, and making the caller remember to send both would be a trap rather
    than a rule. Sending a currency explicitly alongside that clear still fails
    — that is a contradiction, not a tidy-up.
    """
    if "known_day_rate" in updates and updates["known_day_rate"] is None:
        updates.setdefault("rate_currency", None)
    _reject_orphan_rate(
        updates.get("known_day_rate", contact.known_day_rate),
        updates.get("rate_currency", contact.rate_currency),
    )


# What a customer or a partner is kept in touch for, unless the request says
# otherwise (#551). Nobody has to remember to switch it on for the people who
# bring the work.
KEEP_IN_TOUCH_DEFAULT_DAYS = 90
_CLOSE_RELATIONS = ("customer", "partner")


def _becomes_close(before: Contact | None, values: dict[str, Any]) -> bool:
    """Whether `values` makes the contact a customer or a partner.

    A real change: a contact that already was one, by type or by status, is not
    "becoming" one, so an interval that was switched off stays off.
    """
    if before is not None and (
        before.relation_type in _CLOSE_RELATIONS or before.lifecycle_status == "customer"
    ):
        return False
    return (
        values.get("relation_type") in _CLOSE_RELATIONS
        or values.get("lifecycle_status") == "customer"
    )


def with_default_interval(
    values: dict[str, Any], *, sent: bool, before: Contact | None = None
) -> dict[str, Any]:
    """`values`, with 90 days for a contact that has just become a customer or
    partner and whose request did not set the interval itself (`sent`).

    An explicit `null` is an answer, and so is an interval that is already
    there; only an empty one is filled.
    """
    if sent or (before is not None and before.keep_in_touch_days is not None):
        return values
    if _becomes_close(before, values):
        return {**values, "keep_in_touch_days": KEEP_IN_TOUCH_DEFAULT_DAYS}
    return values


@router.get("/", response_model=Page[ContactRead])
async def list_contacts(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    search: str | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    # Two orthogonal questions, so two filters: "how far along are we" and
    # "what is this party to me". Sent together they narrow rather than widen —
    # "partners we have not approached yet" is one request.
    lifecycle_status: LifecycleStatus | None = Query(default=None),
    relation_type: RelationType | None = Query(default=None),
    source: ContactSource | None = Query(default=None),
    country: str | None = Query(default=None, min_length=2, max_length=2),
    # Tri-state, because a bool could not ask for the never-asked ones — and
    # those are the list that produces the next approach.
    works_with_freelancers: FreelancerAnswer | None = Query(default=None),
    # Every given tag, exactly as GET /tags returns it: see app/tag_filter.py.
    tag: list[str] | None = Query(default=None),
    # Who has not answered, or who has gone quiet, as the dashboard counts them.
    attention: ContactAttention | None = Query(default=None),
    sort: ContactSort | None = Query(default=None),
    # The archive instead of the list, never the two mixed: see app/archive.py.
    archived: bool = Query(default=False),
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[ContactRead]:
    q = select(Contact).where(Contact.user_id == user.id, archived_is(Contact, archived))
    if search:
        # What the picker row shows: "Maria Huber · ACME" has to be found by ACME.
        q = q.outerjoin(Organization, Contact.organization_id == Organization.id).where(
            or_(
                contains(Contact.name, search),
                contains(Contact.job_title, search),
                contains(Organization.name, search),
            )
        )
    # "Everyone at ACME" — the question free-text company could never answer.
    if organization_id is not None:
        q = q.where(Contact.organization_id == organization_id)
    if lifecycle_status is not None:
        q = q.where(Contact.lifecycle_status == lifecycle_status)
    if relation_type is not None:
        q = q.where(Contact.relation_type == relation_type)
    if source is not None:
        q = q.where(Contact.source == source)
    if country is not None:
        # Stored upper-cased by the schema, so match that rather than trusting
        # however the caller happened to type it.
        q = q.where(Contact.country == country.upper())
    if works_with_freelancers is not None:
        if works_with_freelancers == "unknown":
            q = q.where(Contact.works_with_freelancers.is_(None))
        else:
            q = q.where(Contact.works_with_freelancers.is_(works_with_freelancers == "yes"))
    if (tagged := has_tags(Contact.tags, tag)) is not None:
        q = q.where(tagged)
    if attention is not None:
        day = DayWindow.containing(now, ZoneInfo(settings.briefing_timezone))
        if attention == "awaiting_reply":
            q = q.where(awaiting_reply(window_start(day, REPLY_DAYS), now))
        else:
            q = q.where(untouched(window_start(day, UNTOUCHED_DAYS), now))

    total = await count_rows(session, q)
    # Paging without a total order lets rows repeat or vanish between pages,
    # so every list sorts by something unique-enough plus id as a tiebreaker.
    order: list[Any] = [Contact.name.asc(), Contact.id.asc()]
    if sort == "last_contact":
        # The last time we spoke: a past interaction with them on it. A planned
        # one has not happened yet and an archived one was put away, so neither
        # counts. `done` is not checked: agent and API logs leave it false.
        # Never contacted sorts last, then by name.
        last_contact = (
            select(func.max(Interaction.occurred_at))
            .join(interaction_contacts, interaction_contacts.c.interaction_id == Interaction.id)
            .where(
                interaction_contacts.c.contact_id == Contact.id,
                Interaction.user_id == user.id,
                Interaction.occurred_at < now,
                Interaction.archived_at.is_(None),
            )
            .correlate(Contact)
            .scalar_subquery()
        )
        order.insert(0, last_contact.desc().nulls_last())
    result = await session.execute(q.order_by(*order).offset(skip).limit(limit))
    return Page[ContactRead](
        items=[ContactRead.model_validate(c) for c in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


MAX_IMPORT_BYTES = 10 * 1024 * 1024  # 10 MB


@router.get(
    "/vcard",
    response_class=Response,
    responses={
        200: {
            "content": {"text/vcard": {"schema": {"type": "string"}}},
            "description": "Export all contacts in vCard format.",
        }
    },
)
async def export_vcards(
    archived: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Response:
    """Export all active (or archived) contacts as a multi-vCard .vcf file."""
    q = (
        select(Contact)
        .where(Contact.user_id == user.id, archived_is(Contact, archived))
        .order_by(Contact.name.asc(), Contact.id.asc())
    )
    result = await session.execute(q)
    contacts = result.scalars().all()
    vcard_text = contacts_to_vcards(contacts)
    return Response(
        content=vcard_text,
        media_type="text/vcard; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="contacts.vcf"'},
    )


@router.post("/import/vcard", response_model=VCardImportSummary)
@max_body(MAX_IMPORT_BYTES + DEFAULT_MAX_BODY_BYTES, "File exceeds 10 MB limit")
async def import_contacts_vcard(
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> VCardImportSummary:
    """Import contacts from a vCard (.vcf) file."""
    checked_size(file, MAX_IMPORT_BYTES)
    try:
        content_bytes = await file.read()
        text = content_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=422, detail="File must be valid UTF-8 encoded vCard."
        ) from None

    return await import_vcards(session, user, text)


@router.get(
    "/{contact_id}/vcard",
    response_class=Response,
    responses={
        200: {
            "content": {"text/vcard": {"schema": {"type": "string"}}},
            "description": "Export single contact in vCard format.",
        }
    },
)
async def export_contact_vcard(
    contact_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Response:
    """Export a single contact as a .vcf file."""
    contact = await _get_owned(session, contact_id, user)
    vcard_text = contact_to_vcard(contact)
    # Headers are Latin-1, so the plain filename is ASCII only — str.isalnum()
    # alone would let "Jiří" through and fail the response. The real name
    # travels in filename*, as it does for a document download.
    safe_name = "".join(
        c for c in contact.name if c.isascii() and (c.isalnum() or c in ("-", "_", " "))
    ).strip()
    safe_name = safe_name.replace(" ", "_") or "contact"
    encoded_filename = quote(f"{contact.name.strip()}.vcf", safe="")
    return Response(
        content=vcard_text,
        media_type="text/vcard; charset=utf-8",
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"{safe_name}.vcf\"; filename*=UTF-8''{encoded_filename}"
            )
        },
    )


# How alike two names must be, as pg_trgm's similarity() (0–1), to warn that
# a contact may already exist. 0.5 catches a typo, a dropped letter, a doubled
# space or a change of case ("Ada Lovelac", "ada  lovelace") without flagging
# two people who merely share a first name. A warning, never a refusal (#141),
# so erring towards a false positive costs one glance; tests/
# test_contact_duplicates.py pins where the line falls.
NAME_SIMILARITY = 0.5
# A warning lists a handful, not a page: more than this and the name is too
# common for a list to help.
MAX_DUPLICATES = 10


@router.get("/duplicates", response_model=list[ContactRead])
async def find_duplicates(
    name: str | None = Query(default=None),
    email: str | None = Query(default=None),
    # The contact being edited or merged into, so it does not warn about itself.
    exclude_id: UUID | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> list[Contact]:
    """The caller's live contacts that may be the person about to be filed.

    Same email (either address, ignoring case and surrounding spaces) or a
    similar name. Email matches come first: an address is close to proof, a
    name only a hint. Nothing here stops a create — the forms call this to warn,
    and the human decides (#141).
    """
    clean_name = (name or "").strip().lower()
    clean_email = (email or "").strip().lower()
    if not clean_name and not clean_email:
        raise HTTPException(status_code=422, detail="Send a name, an email or both")

    email_match: ColumnElement[bool] = false()
    if clean_email:
        email_match = or_(
            same_email(Contact.email, clean_email),
            same_email(Contact.email_secondary, clean_email),
        )
    similarity = (
        func.similarity(func.lower(Contact.name), clean_name) if clean_name else literal(0.0)
    )
    name_match: ColumnElement[bool] = similarity >= NAME_SIMILARITY if clean_name else false()

    q = select(Contact).where(
        Contact.user_id == user.id, live(Contact), or_(email_match, name_match)
    )
    if exclude_id is not None:
        q = q.where(Contact.id != exclude_id)
    q = q.order_by(
        case((email_match, 0), else_=1),
        similarity.desc(),
        func.lower(Contact.name),
        Contact.id,
    ).limit(MAX_DUPLICATES)
    return list((await session.execute(q)).scalars().all())


@router.get("/{contact_id}", response_model=ContactRead)
async def get_contact(
    contact_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Contact:
    # Archived or not: the interactions and deals that name an archived contact
    # still link here, and a link that answered 404 would be the anonymised
    # history archiving exists to prevent.
    return await _get_owned(session, contact_id, user)


# One per timeline item type: (contact_id, user_id, archived) -> that type's rows.
TimelineBuilder = Callable[[UUID, UUID, bool], Select[Any]]


def _timeline_interactions(contact_id: UUID, user_id: UUID, archived: bool) -> Select[Any]:
    return (
        select(
            Interaction.id.label("id"),
            literal("interaction").label("item_type"),
            Interaction.occurred_at.label("timestamp"),
            Interaction.subject.label("title"),
            Interaction.notes.label("description"),
            func.jsonb_build_object(
                "kind",
                Interaction.kind,
                "direction",
                Interaction.direction,
                "done",
                Interaction.done,
                "duration_minutes",
                Interaction.duration_minutes,
                "tags",
                Interaction.tags,
            ).label("metadata"),
        )
        .join(interaction_contacts, interaction_contacts.c.interaction_id == Interaction.id)
        .where(
            interaction_contacts.c.contact_id == contact_id,
            Interaction.user_id == user_id,
            archived_is(Interaction, archived),
        )
    )


def _timeline_tasks(contact_id: UUID, user_id: UUID, archived: bool) -> Select[Any]:
    return select(
        Task.id.label("id"),
        literal("task").label("item_type"),
        func.coalesce(Task.completed_at, Task.due_date, Task.created).label("timestamp"),
        Task.title.label("title"),
        Task.description.label("description"),
        func.jsonb_build_object(
            "done",
            Task.done,
            "priority",
            Task.priority,
            "due_date",
            Task.due_date,
            "completed_at",
            Task.completed_at,
            "tags",
            Task.tags,
        ).label("metadata"),
    ).where(
        Task.contact_id == contact_id,
        Task.user_id == user_id,
        archived_is(Task, archived),
    )


def _timeline_deals(contact_id: UUID, user_id: UUID, archived: bool) -> Select[Any]:
    return select(
        Deal.id.label("id"),
        literal("deal").label("item_type"),
        func.coalesce(Deal.stage_changed_at, Deal.created_at).label("timestamp"),
        Deal.title.label("title"),
        Deal.notes.label("description"),
        func.jsonb_build_object(
            "stage",
            Deal.stage,
            "expected_value",
            Deal.expected_value,
            "currency",
            Deal.currency,
            "probability",
            Deal.probability,
        ).label("metadata"),
    ).where(
        Deal.contact_id == contact_id,
        Deal.user_id == user_id,
        archived_is(Deal, archived),
    )


def _timeline_documents(contact_id: UUID, user_id: UUID, archived: bool) -> Select[Any]:
    return (
        select(
            Document.id.label("id"),
            literal("document").label("item_type"),
            cast(Document.created_at, DateTime(timezone=True)).label("timestamp"),
            Document.title.label("title"),
            Document.description.label("description"),
            func.jsonb_build_object(
                "format",
                Document.format,
                "size",
                Document.size,
                "preview_key",
                Document.preview_key,
                "tags",
                Document.tags,
            ).label("metadata"),
        )
        .join(document_contacts, document_contacts.c.document_id == Document.id)
        .where(
            document_contacts.c.contact_id == contact_id,
            Document.user_id == user_id,
            archived_is(Document, archived),
        )
    )


def _timeline_notes(contact_id: UUID, user_id: UUID, archived: bool) -> Select[Any]:
    # The first line is the title, the rest the description, NULL without one.
    newline = literal("\n")
    at = func.strpos(Note.body, newline)
    # Without the blank lines around it, which would fill the preview.
    rest = case((at > 0, func.btrim(func.substr(Note.body, at + 1), " \t\r\n")))
    return select(
        Note.id.label("id"),
        literal("note").label("item_type"),
        Note.created_at.label("timestamp"),
        func.split_part(Note.body, newline, 1).label("title"),
        rest.label("description"),
        func.jsonb_build_object().label("metadata"),
    ).where(Note.contact_id == contact_id, Note.user_id == user_id, archived_is(Note, archived))


def _timeline_changes(contact_id: UUID, user_id: UUID, archived: bool) -> Select[Any]:
    # History is never archived, so `archived` does not filter it.
    return select(
        AuditEvent.id.label("id"),
        literal("change").label("item_type"),
        AuditEvent.created_at.label("timestamp"),
        case(
            (AuditEvent.action == "update", "Contact updated"),
            (AuditEvent.action == "archive", "Contact archived"),
            (AuditEvent.action == "restore", "Contact restored"),
            else_=AuditEvent.action,
        ).label("title"),
        cast(None, String).label("description"),
        func.jsonb_build_object(
            "action",
            AuditEvent.action,
            "actor_id",
            AuditEvent.actor_id,
            "changes",
            AuditEvent.changes,
        ).label("metadata"),
    ).where(
        AuditEvent.entity_type == "contact",
        AuditEvent.entity_id == contact_id,
        AuditEvent.user_id == user_id,
    )


_TIMELINE_BUILDERS: dict[TimelineItemType, TimelineBuilder] = {
    "interaction": _timeline_interactions,
    "task": _timeline_tasks,
    "deal": _timeline_deals,
    "document": _timeline_documents,
    "note": _timeline_notes,
    "change": _timeline_changes,
}


@router.get("/{contact_id}/timeline", response_model=Page[TimelineItemRead])
async def get_contact_timeline(
    contact_id: UUID,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    types: list[TimelineItemType] | None = Query(default=None),
    archived: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[TimelineItemRead]:
    """The contact's unified timeline, newest first.

    Merges interactions, tasks, deals, documents and contact field changes into
    a single reverse-chronological feed.
    """
    await _get_owned(session, contact_id, user)

    subqueries = [
        build(contact_id, user.id, archived)
        for item_type, build in _TIMELINE_BUILDERS.items()
        if not types or item_type in types
    ]

    u = union_all(*subqueries).subquery("timeline")
    count_q = select(func.count()).select_from(u)
    total = await session.scalar(count_q) or 0

    final_q = select(u).order_by(u.c.timestamp.desc(), u.c.id.desc()).offset(skip).limit(limit)
    result = await session.execute(final_q)
    items = [
        TimelineItemRead(
            id=row.id,
            item_type=row.item_type,
            timestamp=row.timestamp,
            title=row.title,
            description=row.description,
            metadata=row.metadata or {},
        )
        for row in result.all()
    ]
    return Page[TimelineItemRead](items=items, total=total, skip=skip, limit=limit)


async def apply_create(
    session: AsyncSession, body: ContactCreate, user: User, *, id: UUID | None = None
) -> Contact:
    """Validate and add a contact without committing.

    Split from the route so that approving an agent proposal (#321) runs exactly
    this, in the same transaction that marks the proposal approved.
    """
    await _check_organization(session, body.organization_id, user)
    _reject_orphan_rate(body.known_day_rate, body.rate_currency)
    values = with_default_interval(
        body.model_dump(), sent="keep_in_touch_days" in body.model_fields_set
    )
    contact = Contact(**values, user_id=user.id, **reserved_id(id))
    session.add(contact)
    await session.flush()
    return contact


@router.get("/{contact_id}/retention", response_model=RecordRetention)
async def get_contact_retention(
    contact_id: UUID,
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> RecordRetention:
    """Whether and when this record is due for deletion (GDPR.md section 3)."""
    contact = await _get_owned(session, contact_id, user)
    return await record_retention(session, contact, now)


@router.post("/", response_model=ContactRead, status_code=201)
async def create_contact(
    body: ContactCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Contact:
    contact = await apply_create(session, body, user)
    await session.commit()
    await session.refresh(contact)
    return contact


async def apply_update(
    session: AsyncSession, contact_id: UUID, body: ContactUpdate, user: User
) -> Contact:
    """Validate and apply a contact change without committing; see apply_create."""
    contact = await _get_owned(session, contact_id, user)
    require_live(contact, "Contact")
    updates = body.model_dump(exclude_unset=True)
    check_version(contact, updates.pop("version", None), "Contact")
    if "organization_id" in updates:
        await _check_organization(session, updates["organization_id"], user)
    if "known_day_rate" in updates or "rate_currency" in updates:
        _merge_rate_fields(contact, updates)
    updates = with_default_interval(updates, sent="keep_in_touch_days" in updates, before=contact)
    before = snapshot(contact)
    # exclude_unset=True — only update fields the caller actually sent
    for field, value in updates.items():
        setattr(contact, field, value)
    record_update(session, user, contact, before)
    return contact


@router.patch("/{contact_id}", response_model=ContactRead)
async def update_contact(
    contact_id: UUID,
    body: ContactUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Contact:
    contact = await apply_update(session, contact_id, body, user)
    await session.commit()
    await session.refresh(contact)
    return contact


# Kept or filled together: half a rate is refused everywhere else.
_RATE_PAIR = ("known_day_rate", "rate_currency")
# Merged as a set of two slots each, so an address is neither doubled nor lost.
_SLOT_PAIRS = (("email", "email_secondary"), ("phone", "phone_secondary"))
# Bookkeeping and identity, never copied from the duplicate.
_NOT_MERGED = frozenset(
    {"id", "user_id", "version", "created_at", "updated_at", "archived_at", "tags", "name"}
    # Set by the keep-in-touch list's own actions, about this contact alone.
    | {"keep_in_touch_snoozed_until", "keep_in_touch_stopped_on"}
    | {field for pair in _SLOT_PAIRS for field in pair}
)


async def apply_merge(
    session: AsyncSession, survivor_id: UUID, duplicate_id: UUID, user: User
) -> Contact:
    """Fold `duplicate_id` into `survivor_id` without committing (#141).

    Everything that pointed at the duplicate points at the survivor, the
    survivor's blanks are filled from the duplicate, and the duplicate is
    archived — not erased, so it can be looked at again. Its history and its
    Google link stay with it: history describes the record it was written
    about, and a contact can only have one Google link.
    """
    if survivor_id == duplicate_id:
        raise HTTPException(status_code=422, detail="A contact cannot be merged into itself")
    survivor = await _get_owned(session, survivor_id, user)
    duplicate = await _get_owned(session, duplicate_id, user)
    require_live(survivor, "Contact")
    require_live(duplicate, "Contact")

    # Through the ORM rather than bulk UPDATEs, so every moved record gets its
    # version bump — a form still open on the old contact is refused (409)
    # instead of putting the record back — and its own history entry.
    moved: list[Deal | Task | Note] = []
    for model in (Deal, Task, Note):
        moved.extend(
            await session.scalars(
                select(model).where(model.contact_id == duplicate.id, model.user_id == user.id)
            )
        )
    for row in moved:
        row_before = snapshot(row)
        # Both sides: the id is what the snapshot sees, the object what the
        # flush writes from once the relationship is loaded.
        row.contact_id = survivor.id
        row.contact = survivor
        record_update(session, user, row, row_before)
    filed: list[Interaction | Document | Project] = []
    for linked in (Interaction, Document, Project):
        filed.extend(
            await session.scalars(
                select(linked).where(
                    linked.user_id == user.id, linked.contacts.any(Contact.id == duplicate.id)
                )
            )
        )
    for linked_row in filed:
        linked_before = snapshot(linked_row)
        # An interaction that already names both keeps the survivor once.
        linked_row.contacts = list(
            dict.fromkeys(survivor if c.id == duplicate.id else c for c in linked_row.contacts)
        )
        record_update(session, user, linked_row, linked_before)

    before = snapshot(survivor)
    for field in before:
        if field in _NOT_MERGED or field in _RATE_PAIR:
            continue
        # A stopped survivor stays stopped: the duplicate's interval would
        # switch back on what the operator switched off.
        if field == "keep_in_touch_days" and survivor.keep_in_touch_stopped_on is not None:
            continue
        if getattr(survivor, field) is None:
            setattr(survivor, field, getattr(duplicate, field))
    if survivor.known_day_rate is None and survivor.rate_currency is None:
        survivor.known_day_rate = duplicate.known_day_rate
        survivor.rate_currency = duplicate.rate_currency
    for pair in _SLOT_PAIRS:
        # Compared the way the duplicate search compares them: case and spaces aside.
        held = {v.strip().lower() for f in pair if (v := getattr(survivor, f)) is not None}
        extra: list[str] = []
        for f in pair:
            value = getattr(duplicate, f)
            if value is not None and value.strip().lower() not in held:
                held.add(value.strip().lower())
                extra.append(value)
        # Kept where it is: only an empty slot takes one of the duplicate's.
        for f in pair:
            if getattr(survivor, f) is None and extra:
                setattr(survivor, f, extra.pop(0))
    # Google sync's own marker says the duplicate was deleted in Google; on the
    # survivor it would stop its first push (google_sync.py).
    survivor.tags = list(
        dict.fromkeys([*survivor.tags, *(t for t in duplicate.tags if t != DELETED_TAG)])
    )
    # Never blank, so the loop above does not fill it: kept if either was.
    survivor.retention_keep = survivor.retention_keep or duplicate.retention_keep
    record_update(session, user, survivor, before)

    mark_archived(session, duplicate, True, user)
    await session.flush()
    return survivor


@router.post("/{contact_id}/merge", response_model=ContactRead)
async def merge_contact(
    contact_id: UUID,
    body: ContactMerge,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Contact:
    """Merge a duplicate into this contact, which is the one kept."""
    contact = await apply_merge(session, contact_id, body.duplicate_id, user)
    await session.commit()
    await session.refresh(contact)
    return contact


@router.post("/{contact_id}/archive", response_model=ContactRead)
async def archive_contact(
    contact_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Contact:
    """Put the contact away, keeping everything that points at them.

    The interactions, deals and tasks that name this contact go on naming them.
    That is the difference from DELETE, which leaves each of those pointing at
    nobody.
    """
    contact = await _get_owned(session, contact_id, user)
    await set_archived(session, contact, True, user)
    return contact


@router.post("/{contact_id}/restore", response_model=ContactRead)
async def restore_contact(
    contact_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Contact:
    """Bring an archived contact back, exactly as it was put away."""
    contact = await _get_owned(session, contact_id, user)
    await set_archived(session, contact, False, user)
    return contact


@router.delete("/{contact_id}", status_code=204)
async def delete_contact(
    contact_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Erase the contact for good. Only once it has been archived.

    This is the erasure, not the tidy-up (#143): the row goes, and every task,
    deal and interaction that named this person stops naming anyone.
    """
    contact = await _get_owned(session, contact_id, user)
    require_archived(contact, "Contact")
    await erase_history(session, contact)
    await queue_google_deletes(session, user.id, [contact.id])
    await session.delete(contact)
    await session.commit()
