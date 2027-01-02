from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy import case, delete, not_, nulls_last, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import sequences
from app.archive import archived_is, require_archived, require_live, set_archived
from app.audit import check_version, erase_history, record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.body_limit import DEFAULT_MAX_BODY_BYTES, max_body
from app.briefing import DayWindow
from app.config import settings
from app.db import contains, count_rows, get_session, reserved_id
from app.importers.lead_generation import import_lead_generation_deals
from app.links import load_scoped
from app.models.contact import Contact
from app.models.deal import (
    ACTIVE_STAGES,
    DECIDED_STAGES,
    DEFAULT_STAGE_PROBABILITIES,
    FINISHED_STAGES,
    IN_PLAY_STAGES,
    OPEN_STAGES,
    WON_STAGES,
    Deal,
    DealStageEvent,
    overdue_on,
    revisit_due_on,
)
from app.models.organization import Organization
from app.models.stage_probability import StageProbability
from app.models.task import Task
from app.organization_scope import deals_of
from app.routers import tasks as tasks_router
from app.routers.briefing import current_time
from app.schemas.deal import (
    DealCreate,
    DealKind,
    DealRead,
    DealSort,
    DealStage,
    DealStageChange,
    DealStatus,
    DealUpdate,
    StageProbabilityRead,
    StageProbabilityUpdate,
)
from app.schemas.import_export import DealImportSummary
from app.schemas.page import Page
from app.schemas.task import TaskUpdate
from app.stage_probabilities import read_deal, stage_defaults
from app.uploads import checked_size

router = APIRouter(prefix="/deals", tags=["deals"])

# The pricing half of a deal. Kept together because they are validated as a set:
# which of them may be non-null depends entirely on value_type.
VALUE_FIELDS = (
    "value_type",
    "fixed_value",
    "rate",
    "rate_unit",
    "estimated_volume",
    "volume_unit",
)

# The public-tender half of a deal (#129). Everything here but `deal_kind` is
# only valid on a tender, and `fit` and `fit_reason` come as a pair.
TENDER_FIELDS = (
    "cpv_type",
    "procedure",
    "submission_deadline",
    "sme_suitable",
    "consortium_allowed",
    "multi_role",
    "fit",
    "fit_reason",
)

_STAGES_BY_STATUS: dict[str, tuple[str, ...]] = {
    "open": OPEN_STAGES,
    "active": ACTIVE_STAGES,
    "won": WON_STAGES,
    "finished": FINISHED_STAGES,
}


async def _get_owned(session: AsyncSession, deal_id: UUID, user: User) -> Deal:
    deal = await session.get(Deal, deal_id)
    if deal is None or deal.user_id != user.id:
        raise HTTPException(status_code=404, detail="Deal not found")
    return deal


async def _check_links(
    session: AsyncSession,
    contact_id: UUID | None,
    organization_id: UUID | None,
    user: User,
) -> Contact | None:
    """Refuse a contact or organization that is missing or someone else's.

    The FKs alone would accept any existing id, filing a deal against another
    tenant's customer — and leaking that customer's name back on every read.
    Same check contacts.py runs on organization_id, for the same reason.

    Returns the contact, checked, so a new deal can take its source from it.
    """
    contact = None
    if contact_id is not None:
        contact = await session.get(Contact, contact_id)
        if contact is None or contact.user_id != user.id:
            raise HTTPException(status_code=404, detail="Contact not found")
    if organization_id is not None:
        organization = await session.get(Organization, organization_id)
        if organization is None or organization.user_id != user.id:
            raise HTTPException(status_code=404, detail="Organization not found")
    return contact


# Everything that only means something while a deal is lost. apply_stage sets
# them together and clears them together.
LOST_FIELDS = ("lost_reason", "lost_category", "revisit_at")


def _reject_orphan_lost_fields(stage: str, sent: dict[str, Any]) -> None:
    """A lost reason, category or revisit date on a deal that is not lost is a
    contradiction, not a note. `sent` holds only what the caller sent."""
    if stage == "lost":
        return
    for field in LOST_FIELDS:
        if sent.get(field) is not None:
            raise HTTPException(
                status_code=422,
                detail=f"{field} is only valid with stage 'lost', not '{stage}'",
            )


def _fields_foreign_to(value_type: str) -> tuple[str, ...]:
    """The pricing fields that make no sense for this way of pricing a deal."""
    if value_type == "fixed":
        return ("rate", "rate_unit", "estimated_volume", "volume_unit")
    return ("fixed_value",)


def _reject_contradictory_value(
    value_type: str,
    fixed_value: Decimal | None,
    rate: Decimal | None,
    rate_unit: str | None,
    estimated_volume: Decimal | None,
    volume_unit: str | None,
) -> None:
    """Refuse a deal that claims to be priced two ways at once.

    A row carrying both a contract sum and a day rate cannot be summed into a
    pipeline without picking one and ignoring the other, which is the ambiguity
    value_type exists to remove.
    """
    supplied = {
        "fixed_value": fixed_value,
        "rate": rate,
        "rate_unit": rate_unit,
        "estimated_volume": estimated_volume,
        "volume_unit": volume_unit,
    }
    for field in _fields_foreign_to(value_type):
        if supplied[field] is not None:
            raise HTTPException(
                status_code=422,
                detail=f"{field} is not valid on a deal priced as '{value_type}'",
            )

    # A number with no unit cannot be multiplied by anything, and cannot be read
    # back either — "60" is not an estimate.
    if rate is not None and rate_unit is None:
        raise HTTPException(status_code=422, detail="rate_unit is required when a rate is given")
    if estimated_volume is not None and volume_unit is None:
        raise HTTPException(
            status_code=422,
            detail="volume_unit is required when an estimated volume is given",
        )


def _reject_contradictory_tender(deal_kind: str | None, **fields: Any) -> None:
    """Refuse tender facts on a direct deal, and a verdict without its reason.

    A deadline on a deal that is not a tender would never reach the briefing,
    which only looks at tenders — so it would be a deadline nobody is warned
    about, the one thing this exists to prevent.
    """
    if deal_kind is None:
        raise HTTPException(status_code=422, detail="deal_kind cannot be null")
    if deal_kind != "tender":
        for field in TENDER_FIELDS:
            if fields[field] is not None:
                raise HTTPException(
                    status_code=422,
                    detail=f"{field} is only valid on a deal of kind 'tender'",
                )
    # A verdict without a reason is unusable three months later; a reason with
    # no verdict explains nothing.
    if fields["fit"] is not None and fields["fit_reason"] is None:
        raise HTTPException(status_code=422, detail="fit_reason is required when fit is set")
    if fields["fit_reason"] is not None and fields["fit"] is None:
        raise HTTPException(status_code=422, detail="fit_reason is only valid with a fit")


def _merge_tender_fields(deal: Deal, updates: dict[str, Any]) -> None:
    """Validate the tender fields as they will be *after* this PATCH.

    Same shape as `_merge_value_fields`: a PATCH that sets only `fit` on a
    tender with no reason is refused although the request itself looks fine.
    Switching a tender to `direct` clears its tender facts in the same request;
    sending one of them alongside the switch still fails.
    """
    merged: dict[str, Any] = {
        field: updates.get(field, getattr(deal, field)) for field in ("deal_kind", *TENDER_FIELDS)
    }
    if updates.get("deal_kind", deal.deal_kind) == "direct" and deal.deal_kind != "direct":
        for field in TENDER_FIELDS:
            if field not in updates:
                merged[field] = None
                updates[field] = None
    _reject_contradictory_tender(**merged)


def _decided_side(stage: str) -> str | None:
    """Which way a decided stage went, or None while it is still being competed for."""
    if stage not in DECIDED_STAGES:
        return None
    return "lost" if stage == "lost" else "won"


def _require_personal(deal: Deal) -> None:
    """Refuse to change a deal whose personal data retention removed (#596)."""
    if deal.anonymized_at is not None:
        raise HTTPException(status_code=409, detail="Deal is anonymized")


def apply_stage(
    deal: Deal,
    stage: str,
    lost_reason: str | None,
    lost_category: str | None = None,
    revisit_at: date | None = None,
) -> None:
    """Move a deal to `stage` and bring everything that depends on it along.

    The single place a stage is ever assigned. Both PATCH and the stage endpoint
    route through here, so the two can never apply different rules — which is
    the whole reason the stage endpoint exists rather than a bare PATCH. Deals
    born from a watch sweep come through here too, so their first
    stage is recorded like any other.

    A new deal has no stage yet (None), so creating one counts as a move.
    """
    previous = deal.stage
    deal.stage = stage
    now = datetime.now(UTC)

    if stage in DECIDED_STAGES:
        # `closed_at` is when the deal was *decided*, so winning it stamps the
        # date and starting or finishing the work afterwards does not move it.
        # Flipping between won and lost is a new decision, so that does.
        if _decided_side(previous) != _decided_side(stage) or deal.closed_at is None:
            deal.closed_at = now
        # A settled deal is 100% or 0%. Anything else leaves a weighted pipeline
        # forecasting money that is already banked, or already gone.
        deal.probability = 0 if stage == "lost" else 100
        lost = stage == "lost"
        deal.lost_reason = lost_reason if lost else None
        deal.lost_category = lost_category if lost else None
        deal.revisit_at = revisit_at if lost else None
    else:
        # Back in play, so the decision, its reason and any plan to look at it
        # again go with it.
        deal.closed_at = None
        deal.lost_reason = None
        deal.lost_category = None
        deal.revisit_at = None
        # So does the 100/0 the decision pinned: the system set it, nobody
        # typed it, so the deal falls back to its stage default.
        if previous in DECIDED_STAGES:
            deal.probability = None

    # Only an actual move starts the clock. PATCH routes every edit through
    # here, and a deal whose title was fixed has not been in proposal any less
    # long for it.
    if stage != previous:
        deal.stage_changed_at = now
        deal.stage_events.add(
            DealStageEvent(
                from_stage=previous,
                to_stage=stage,
                changed_at=now,
                lost_reason=deal.lost_reason,
            )
        )


@router.get("/", response_model=Page[DealRead])
async def list_deals(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    search: str | None = Query(default=None),
    stage: DealStage | None = Query(default=None),
    # Coarser than `stage`: what am I competing for (`open`), what is on my
    # plate (`active` — open plus won and running), what came off (`won`), and
    # what is done with (`finished`).
    status: DealStatus | None = Query(default=None),
    contact_id: UUID | None = Query(default=None),
    organization_id: UUID | None = Query(default=None),
    # With `organization_id`: also the deals that have no organization but
    # belong to one of its contacts (#691).
    include_contacts: bool = Query(default=False),
    # In play, with no open task and nothing planned: the deals nothing in the
    # app would ever bring up again. Implies the stage-age order unless `sort`
    # says otherwise — the one that has sat longest is the one to rescue first.
    # Drafts are left out: there is nothing to follow up on before it is sent.
    stalled: bool = Query(default=False),
    # In play, with an expected close date before today: a forecast that has
    # expired (#117). Today is the briefing's — a calendar day in
    # BRIEFING_TIMEZONE — so this and the dashboard agree on what day it is.
    # The default order already puts the furthest past first.
    overdue: bool = Query(default=False),
    # Lost, with a revisit date today or earlier (#118), on the same day as
    # `overdue`. Oldest date first unless `sort` says otherwise.
    revisit: bool = Query(default=False),
    sort: DealSort | None = Query(default=None),
    # Only direct deals, or only public tenders.
    kind: DealKind | None = Query(default=None),
    archived: bool = Query(default=False),
    now: datetime = Depends(current_time),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[DealRead]:
    if include_contacts and organization_id is None:
        raise HTTPException(status_code=422, detail="include_contacts requires organization_id.")
    q = select(Deal).where(Deal.user_id == user.id, archived_is(Deal, archived))
    if search:
        # What the picker row shows: the organization and the contact as well.
        q = (
            q.outerjoin(Organization, Deal.organization_id == Organization.id)
            .outerjoin(Contact, Deal.contact_id == Contact.id)
            .where(
                or_(
                    contains(Deal.title, search),
                    contains(Organization.name, search),
                    contains(Contact.name, search),
                )
            )
        )
    if stage is not None:
        q = q.where(Deal.stage == stage)
    if kind is not None:
        q = q.where(Deal.deal_kind == kind)
    if status is not None:
        q = q.where(Deal.stage.in_(_STAGES_BY_STATUS[status]))
    if contact_id is not None:
        q = q.where(Deal.contact_id == contact_id)
    if organization_id is not None:
        if include_contacts:
            q = q.where(Deal.id.in_(deals_of(organization_id, user.id)))
        else:
            q = q.where(Deal.organization_id == organization_id)
    if stalled:
        q = q.where(Deal.stage.in_(IN_PLAY_STAGES), not_(Deal.has_next_step))
    today = DayWindow.containing(now, ZoneInfo(settings.briefing_timezone)).today
    if overdue:
        q = q.where(overdue_on(today))
    if revisit:
        q = q.where(revisit_due_on(today))

    total = await count_rows(session, q)
    by_revisit = revisit and sort is None
    if sort is None:
        sort = "stage_changed_at" if stalled else "expected_close_date"
    order: tuple[Any, ...]
    if by_revisit:
        order = (Deal.revisit_at.asc(),)
    elif sort == "stage_changed_at":
        # Longest in its current stage first — the deal that has gone quiet is
        # the one to look at. Never NULL, so no placement rule is needed.
        order = (Deal.stage_changed_at.asc(),)
    elif sort == "open_first":
        # Open, then won, then lost: open ones by expected close, decided ones
        # newest decision first.
        order = (
            case((Deal.stage.in_(OPEN_STAGES), 0), (Deal.stage.in_(WON_STAGES), 1), else_=2),
            case((Deal.stage.in_(OPEN_STAGES), Deal.expected_close_date)).asc().nulls_last(),
            Deal.closed_at.desc().nulls_last(),
        )
    else:
        # Soonest expected close first, because that is the order the operator
        # has to work them in. A deal with no date is not urgent, so it sorts
        # last rather than first, which is where NULLs would land on ASC.
        order = (nulls_last(Deal.expected_close_date.asc()),)
    # id breaks the tie so paging stays stable.
    result = await session.execute(q.order_by(*order, Deal.id.asc()).offset(skip).limit(limit))
    # One query per request, not per row.
    defaults = await stage_defaults(session, user.id)
    return Page[DealRead](
        items=[read_deal(d, defaults) for d in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


MAX_IMPORT_BYTES = 10 * 1024 * 1024  # 10 MB


@router.post("/import", response_model=DealImportSummary)
@max_body(MAX_IMPORT_BYTES + DEFAULT_MAX_BODY_BYTES, "File exceeds 10 MB limit")
async def import_deals(
    file: UploadFile = File(...),
    format: str = Query(default="lead_generation"),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> DealImportSummary:
    """Import deals from a batch CSV file.

    Supported formats:
    - `lead_generation` (v1): CSV produced by the cc lead_generation tool (hot_leads.csv).
    """
    if format not in ("lead_generation", "lead_generation_v1"):
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported format '{format}'. Supported formats: lead_generation",
        )

    checked_size(file, MAX_IMPORT_BYTES)
    try:
        content_bytes = await file.read()
        text = content_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=422, detail="File must be valid UTF-8 encoded CSV."
        ) from None

    return await import_lead_generation_deals(session, user, text)


def _stage_probabilities(defaults: dict[str, tuple[int, bool]]) -> list[StageProbabilityRead]:
    return [
        StageProbabilityRead.model_validate(
            {
                "stage": stage,
                "probability": probability,
                "is_default": is_default,
                "repo_default": DEFAULT_STAGE_PROBABILITIES[stage],
            }
        )
        for stage, (probability, is_default) in defaults.items()
    ]


# Declared before the /{deal_id} routes, which would otherwise try to read
# "stage-probabilities" as a deal id.
@router.get("/stage-probabilities", response_model=list[StageProbabilityRead])
async def get_stage_probabilities(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> list[StageProbabilityRead]:
    """The default win probability of each stage in play, in pipeline order.

    Applied to a deal with no probability of its own when a weighted figure is
    computed; never written into the deal. `is_default` is true while the
    stage still has the value recorded in the repo.
    """
    return _stage_probabilities(await stage_defaults(session, user.id))


@router.put("/stage-probabilities", response_model=list[StageProbabilityRead])
async def put_stage_probabilities(
    body: list[StageProbabilityUpdate],
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> list[StageProbabilityRead]:
    """Set the default probability of one or more stages in play.

    Stages left out keep theirs. A stage set to its repo value is stored as no
    row at all, so it reads as unchanged and follows the repo again. Changes no
    deal: one without a probability of its own picks the new default up the
    next time it is read.
    """
    # Last one wins if a stage is sent twice; one upsert cannot touch a row twice.
    sent = {entry.stage: entry.probability for entry in body}
    values = {s: p for s, p in sent.items() if p != DEFAULT_STAGE_PROBABILITIES[s]}
    back_to_repo = [s for s in sent if s not in values]
    if back_to_repo:
        await session.execute(
            delete(StageProbability).where(
                StageProbability.user_id == user.id, StageProbability.stage.in_(back_to_repo)
            )
        )
    if values:
        stmt = insert(StageProbability).values(
            [
                {"user_id": user.id, "stage": stage, "probability": probability}
                for stage, probability in values.items()
            ]
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=[StageProbability.user_id, StageProbability.stage],
                set_={"probability": stmt.excluded.probability},
            )
        )
    if sent:
        await session.commit()
    return _stage_probabilities(await stage_defaults(session, user.id))


async def _read(session: AsyncSession, deal: Deal, user: User) -> DealRead:
    return read_deal(deal, await stage_defaults(session, user.id))


@router.get("/{deal_id}", response_model=DealRead)
async def get_deal(
    deal_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> DealRead:
    return await _read(session, await _get_owned(session, deal_id, user), user)


async def apply_create(
    session: AsyncSession, body: DealCreate, user: User, *, id: UUID | None = None
) -> Deal:
    """Validate and add a deal without committing.

    Split from the route so that approving an agent proposal (#321) runs exactly
    this, in the same transaction that marks the proposal approved.
    """
    contact = await _check_links(session, body.contact_id, body.organization_id, user)
    _reject_orphan_lost_fields(body.stage, body.model_dump(include=set(LOST_FIELDS)))
    _reject_contradictory_value(
        body.value_type,
        body.fixed_value,
        body.rate,
        body.rate_unit,
        body.estimated_volume,
        body.volume_unit,
    )
    _reject_contradictory_tender(**body.model_dump(include={"deal_kind", *TENDER_FIELDS}))

    # stage and the lost fields are left for apply_stage, so the deal starts with
    # no stage and entering its first one is recorded like any later move.
    deal = Deal(
        **body.model_dump(exclude={"stage", *LOST_FIELDS}), user_id=user.id, **reserved_id(id)
    )
    # A deal made for a contact came from wherever the contact did, unless the
    # caller says otherwise — the operator is not asked twice (#118).
    if "source" not in body.model_fields_set and contact is not None:
        deal.source = contact.source
    # A deal can be entered already won, or already running — work agreed before
    # anyone opened the CRM — so the decided-stage bookkeeping runs on create.
    apply_stage(deal, body.stage, body.lost_reason, body.lost_category, body.revisit_at)

    session.add(deal)
    await session.flush()
    return deal


@router.post("/", response_model=DealRead, status_code=201)
async def create_deal(
    body: DealCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> DealRead:
    deal = await apply_create(session, body, user)
    await session.commit()
    # Reloads expected_value, which Postgres generates rather than the app.
    await session.refresh(deal)
    return await _read(session, deal, user)


async def apply_update(session: AsyncSession, deal_id: UUID, body: DealUpdate, user: User) -> Deal:
    """Validate and apply a deal change without committing; see apply_create."""
    deal = await _get_owned(session, deal_id, user)
    require_live(deal, "Deal")
    _require_personal(deal)

    # exclude_unset=True — only update fields the caller actually sent
    updates = body.model_dump(exclude_unset=True)
    check_version(deal, updates.pop("version", None), "Deal")
    if "contact_id" in updates or "organization_id" in updates:
        await _check_links(
            session,
            updates.get("contact_id"),
            updates.get("organization_id"),
            user,
        )

    _merge_value_fields(deal, updates)
    _merge_tender_fields(deal, updates)

    # stage and the lost fields are handed to apply_stage instead of being set
    # directly, so a stage change made through PATCH obeys the same rules as one
    # made through the stage endpoint.
    stage = updates.pop("stage", deal.stage)
    # Only what the caller actually sent is checked. A reason already on a deal
    # that is now being won or reopened gets cleared, not rejected; one not
    # sent on a deal that stays lost is kept.
    sent_lost = {field: updates.pop(field) for field in LOST_FIELDS if field in updates}
    _reject_orphan_lost_fields(stage, sent_lost)
    lost = {field: sent_lost.get(field, getattr(deal, field)) for field in LOST_FIELDS}

    before = snapshot(deal)
    previous_stage = deal.stage
    for field, value in updates.items():
        setattr(deal, field, value)
    # Runs last, so a probability sent alongside a close is overridden by the
    # 100/0 the decided stage implies rather than the other way round.
    apply_stage(deal, stage, lost["lost_reason"], lost["lost_category"], lost["revisit_at"])
    # A probability sent alongside a reopen is typed, so it outlives the reset
    # of the pinned 100/0 that apply_stage just did.
    if "probability" in updates and stage not in DECIDED_STAGES:
        deal.probability = updates["probability"]
    record_update(session, user, deal, before)
    if deal.stage != previous_stage:
        await sequences.stop_for_stage(session, user, deal)
    return deal


@router.patch("/{deal_id}", response_model=DealRead)
async def update_deal(
    deal_id: UUID,
    body: DealUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> DealRead:
    deal = await apply_update(session, deal_id, body, user)
    await session.commit()
    await session.refresh(deal)
    return await _read(session, deal, user)


def _merge_value_fields(deal: Deal, updates: dict[str, Any]) -> None:
    """Validate the pricing fields as they will be *after* this PATCH.

    A PATCH that sets `rate` on a fixed-price deal has to be refused even though
    the request itself mentions no value_type, so the check runs against the
    merged row rather than against what was sent.

    Switching value_type drops the other shape's fields in the same request:
    that is a deliberate re-pricing, not a contradiction. Sending the foreign
    field explicitly alongside the switch still fails.
    """
    merged: dict[str, Any] = {
        field: updates.get(field, getattr(deal, field)) for field in VALUE_FIELDS
    }

    new_type = merged["value_type"]
    if "value_type" in updates and updates["value_type"] != deal.value_type:
        for field in _fields_foreign_to(new_type):
            if field not in updates:
                merged[field] = None
                updates[field] = None

    _reject_contradictory_value(**merged)


@router.post("/{deal_id}/stage", response_model=DealRead)
async def change_stage(
    deal_id: UUID,
    body: DealStageChange,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> DealRead:
    """Move a deal along the pipeline.

    Its own endpoint rather than a PATCH field because moving stage is the one
    edit with consequences — it stamps `closed_at`, pins the probability and
    takes the lost reason, category and revisit date — and because it is what a kanban drag calls.

    A move to won or lost may also complete some of the deal's open tasks
    (`complete_task_ids`), in the same transaction: either both happen or
    neither. Each is completed as if ticked off; tasks already done or
    archived are left alone rather than refusing the move.
    """
    deal = await _get_owned(session, deal_id, user)
    require_live(deal, "Deal")
    _require_personal(deal)

    _reject_orphan_lost_fields(body.stage, body.model_dump(include=set(LOST_FIELDS)))
    if body.complete_task_ids and body.stage not in ("won", "lost"):
        raise HTTPException(
            status_code=422,
            detail="Tasks can only be completed with a move to won or lost.",
        )
    asked = await load_scoped(session, Task, body.complete_task_ids or [], user.id)
    if any(task.deal_id != deal.id for task in asked):
        raise HTTPException(status_code=422, detail="A task does not belong to this deal.")
    # Another tab may have finished or put away one of them meanwhile.
    open_task_ids = [task.id for task in asked if not task.done and task.archived_at is None]
    # A deal that is already lost and stays lost keeps whatever the body does
    # not mention, as PATCH does: re-sending only a reason must not silently
    # drop the category and the revisit date. Any other move takes the body.
    stays_lost = deal.stage == "lost" and body.stage == "lost"
    kept = {field for field in LOST_FIELDS if stays_lost and field not in body.model_fields_set}
    lost = {field: getattr(deal if field in kept else body, field) for field in LOST_FIELDS}
    before = snapshot(deal)
    previous_stage = deal.stage
    apply_stage(deal, body.stage, lost["lost_reason"], lost["lost_category"], lost["revisit_at"])
    record_update(session, user, deal, before)
    if deal.stage != previous_stage:
        # Before the tasks are completed: a sequence step among them is marked
        # done here, so completing it opens no next step.
        await sequences.stop_for_stage(session, user, deal, done_task_ids=open_task_ids)
    for task_id in open_task_ids:
        await tasks_router.apply_update(session, task_id, TaskUpdate(done=True), user)

    await session.commit()
    await session.refresh(deal)
    return await _read(session, deal, user)


@router.post("/{deal_id}/archive", response_model=DealRead)
async def archive_deal(
    deal_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> DealRead:
    """Put the deal away: off the board, out of the pipeline and its numbers.

    Not the same as losing it. A lost deal is an outcome and stays in the
    conversion figures; an archived one is a record that should not have been
    counted at all, and comes back with its stage and its history untouched.
    """
    deal = await _get_owned(session, deal_id, user)
    await set_archived(session, deal, True, user)
    return await _read(session, deal, user)


@router.post("/{deal_id}/restore", response_model=DealRead)
async def restore_deal(
    deal_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> DealRead:
    """Bring an archived deal back, in the stage it was put away in."""
    deal = await _get_owned(session, deal_id, user)
    await set_archived(session, deal, False, user)
    return await _read(session, deal, user)


@router.delete("/{deal_id}", status_code=204)
async def delete_deal(
    deal_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Erase the deal for good. Only once it has been archived."""
    deal = await _get_owned(session, deal_id, user)
    require_archived(deal, "Deal")
    await erase_history(session, deal)
    await session.delete(deal)
    await session.commit()
