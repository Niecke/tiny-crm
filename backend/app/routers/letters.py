"""The letters of a deal (#535).

A letter is written as Markdown, with the fields of a letter file, until it is
marked as sent. Sending freezes it and logs the `letter` interaction, which in
turn takes a draft deal into `lead` (`interactions.apply_create`).
"""

import re
import unicodedata
from datetime import UTC, datetime, time
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi_users.router.common import ErrorModel
from sqlalchemy import Date, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import require_live
from app.audit import check_version
from app.auth import current_active_user
from app.auth.users import User
from app.config import settings
from app.db import count_rows, get_session
from app.integrations import record_failure, record_ok
from app.leads import mark_leads_contacted
from app.letter_pdf import LetterRenderError, LetterTooComplex, letter_data, render_letter
from app.letter_sender import SenderMissing, load_sender
from app.letters import draft_from_deal, find_letter_interaction, to_markdown
from app.models.deal import OPEN_STAGES, Deal
from app.models.letter import Letter
from app.models.task import Task
from app.routers import interactions as interactions_router
from app.routers.briefing import current_time
from app.routers.interactions import follow_up_due, follow_up_title
from app.schemas.interaction import InteractionCreate
from app.schemas.letter import LetterCreate, LetterRead, LetterSend, LetterUpdate
from app.schemas.page import Page

router = APIRouter(prefix="/letters", tags=["letters"])

# What a duplicate carries over: the content, never the state of the sending.
_CONTENT_FIELDS = (
    "recipient_company",
    "recipient_contact",
    "recipient_address",
    "recipient_city",
    "subject",
    "language",
    "qr_code",
    "qr_url",
    "created_by",
    "body",
)


async def _get_owned(session: AsyncSession, letter_id: UUID, user: User) -> Letter:
    letter = await session.get(Letter, letter_id)
    if letter is None or letter.user_id != user.id:
        raise HTTPException(status_code=404, detail="Letter not found")
    return letter


async def _get_owned_deal(session: AsyncSession, deal_id: UUID, user: User) -> Deal:
    deal = await session.get(Deal, deal_id)
    if deal is None or deal.user_id != user.id:
        raise HTTPException(status_code=404, detail="Deal not found")
    return deal


def _require_contactable(deal: Deal) -> None:
    """Nobody may be written to who asked not to be, on the deal's own links."""
    if any(p is not None and p.do_not_contact for p in (deal.organization, deal.contact)):
        raise HTTPException(
            status_code=409,
            detail="The organization or contact of this deal is marked do not contact",
        )


def _require_open_deal(deal: Deal) -> None:
    """A new letter needs a live deal that is still being worked on. Open, not
    only draft: the second letter of a sequence is written while the deal is
    in `lead`."""
    require_live(deal, "Deal")
    if deal.stage not in OPEN_STAGES:
        raise HTTPException(status_code=409, detail="The deal is already decided")
    _require_contactable(deal)


def _require_editable(letter: Letter) -> None:
    if letter.is_sent:
        raise HTTPException(status_code=409, detail="This letter was sent and can no longer change")
    require_live(letter.deal, "Deal")


def _slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_")[:60] or "letter"


def _file_name(letter: Letter, extension: str = "md") -> str:
    """`source_file` if the letter came from a file, else `{date}_{company}.md`.
    `extension` replaces the one of an imported file."""
    if letter.source_file:
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", letter.source_file)
        return name if extension == "md" else f"{name.removesuffix('.md')}.{extension}"
    day = letter.letter_date or letter.sent_on or letter.created_at.date()
    return f"{day.isoformat()}_{_slug(letter.recipient_company)}.{extension}"


@router.get("/", response_model=Page[LetterRead])
async def list_letters(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    deal_id: UUID | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[LetterRead]:
    """The letters, newest first; `deal_id` keeps those of one deal."""
    query = select(Letter).where(Letter.user_id == user.id)
    if deal_id is not None:
        query = query.where(Letter.deal_id == deal_id)
    total = await count_rows(session, query)
    # id breaks ties, otherwise rows can repeat or vanish between pages.
    result = await session.execute(
        query.order_by(
            # A draft sorts by its creation day, as its row says "Created ...".
            func.coalesce(Letter.sent_on, cast(Letter.created_at, Date)).desc(),
            # Imported letters of one run share a created_at: their own dates tell them apart.
            func.coalesce(Letter.letter_date, cast(Letter.created_at, Date)).desc(),
            Letter.created_at.desc(),
            Letter.id.asc(),
        )
        .offset(skip)
        .limit(limit)
    )
    return Page[LetterRead](
        items=[LetterRead.model_validate(r) for r in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.post("/", response_model=LetterRead, status_code=201)
async def create_letter(
    body: LetterCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> LetterRead:
    """A new draft on the deal, filled in from it: company, contact, address,
    language, a salutation and a closing line."""
    deal = await _get_owned_deal(session, body.deal_id, user)
    _require_open_deal(deal)
    letter = Letter(user_id=user.id, deal_id=deal.id, **draft_from_deal(deal))
    session.add(letter)
    await session.commit()
    await session.refresh(letter)
    return LetterRead.model_validate(letter)


@router.get("/{letter_id}", response_model=LetterRead)
async def get_letter(
    letter_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> LetterRead:
    return LetterRead.model_validate(await _get_owned(session, letter_id, user))


@router.get("/{letter_id}/markdown")
async def download_letter(
    letter_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Response:
    """The letter as a file in the format `briefe/vorlage.md` has, which the
    letter generator reads."""
    letter = await _get_owned(session, letter_id, user)
    return Response(
        content=to_markdown(letter),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{_file_name(letter)}"'},
    )


@router.get(
    "/{letter_id}/pdf",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "The letter as a PDF"},
        404: {"model": ErrorModel, "description": "No such letter"},
        422: {
            "description": "Invalid ID, or the letter is too long or too deeply nested",
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            {"$ref": "#/components/schemas/ErrorModel"},
                            {"$ref": "#/components/schemas/HTTPValidationError"},
                        ]
                    }
                }
            },
        },
        500: {"model": ErrorModel, "description": "The render failed"},
        503: {
            "model": ErrorModel,
            "description": "No company or sender data, or the renderer is busy",
        },
        504: {"model": ErrorModel, "description": "The render took too long"},
    },
)
async def download_letter_pdf(
    letter_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
    now: datetime = Depends(current_time),
) -> Response:
    """The finished DIN 5008 letter, drafts and sent letters alike. Not stored:
    it is made on each request, in a separate process (app/letter_pdf.py). A
    sent letter keeps its text, but the company and sender data printed are
    always the current ones."""
    letter = await _get_owned(session, letter_id, user)
    try:
        sender, overrides = await load_sender(session, letter.user_id)
    except SenderMissing as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    today = now.astimezone(ZoneInfo(settings.briefing_timezone)).date()
    try:
        data = letter_data(letter, sender, today, overrides)
    except LetterTooComplex as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    file_name = _file_name(letter, "pdf")
    # Everything needed is read: give the connection back before the render,
    # which may wait for another one.
    await session.close()
    try:
        pdf = await render_letter(data)
    except LetterRenderError as exc:
        # A busy renderer is not a broken one.
        if not exc.busy:
            await record_failure("letter_pdf", str(exc))
        code = 503 if exc.busy else 504 if exc.timeout else 500
        raise HTTPException(status_code=code, detail=str(exc)) from None
    await record_ok("letter_pdf")
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{file_name}"'},
    )


@router.patch("/{letter_id}", response_model=LetterRead)
async def update_letter(
    letter_id: UUID,
    body: LetterUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> LetterRead:
    letter = await _get_owned(session, letter_id, user)
    _require_editable(letter)
    updates = body.model_dump(exclude_unset=True)
    check_version(letter, updates.pop("version", None), "Letter")
    for field, value in updates.items():
        setattr(letter, field, value)
    await session.commit()
    await session.refresh(letter)
    return LetterRead.model_validate(letter)


@router.post("/{letter_id}/send", response_model=LetterRead)
async def send_letter(
    letter_id: UUID,
    body: LetterSend,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
    now: datetime = Depends(current_time),
) -> LetterRead:
    """Mark the letter as sent: it is frozen, the sending is logged as a done
    outbound `letter` interaction, and a draft deal moves to `lead`.

    One transaction. The row lock makes a double click wait for the first
    request, which then finds the letter sent and gets 409.
    """
    letter = await session.scalar(
        select(Letter)
        .where(Letter.id == letter_id, Letter.user_id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if letter is None:
        raise HTTPException(status_code=404, detail="Letter not found")
    _require_editable(letter)
    deal = letter.deal
    _require_contactable(deal)
    check_version(letter, body.version, "Letter")

    missing = [
        name
        for name, value in (
            ("company", letter.recipient_company),
            ("subject", letter.subject),
            ("text", letter.body),
        )
        if not value.strip()
    ]
    if missing:
        raise HTTPException(
            status_code=422, detail=f"The letter needs a {', '.join(missing)} before it is sent"
        )
    zone = ZoneInfo(settings.briefing_timezone)
    today = now.astimezone(zone).date()
    sent_on = body.sent_on or today
    if sent_on > today:
        raise HTTPException(status_code=422, detail="The sent date cannot be in the future")

    interaction = await find_letter_interaction(session, user.id, sent_on, deal_ids=[deal.id])
    if interaction is None:
        # The current time for today, noon for an earlier day: the real hour of
        # a letter that went out last week is not known.
        occurred_at = (
            now if sent_on == today else datetime.combine(sent_on, time(12, 0), tzinfo=zone)
        )
        interaction = await interactions_router.apply_create(
            session,
            InteractionCreate(
                kind="letter",
                direction="outbound",
                subject=letter.subject,
                occurred_at=occurred_at.astimezone(UTC),
                done=True,
                deal_ids=[deal.id],
                contact_ids=[deal.contact_id] if deal.contact_id else [],
                organization_ids=[deal.organization_id] if deal.organization_id else [],
                follow_up_days=body.follow_up_days,
            ),
            user,
        )
    else:
        # A reused interaction was logged by hand: sending still takes a
        # drafted deal into the pipeline, as for a new one.
        interactions_router._advance_draft_deals(session, user, interaction, only=deal)
        if interaction.direction == "outbound":
            await mark_leads_contacted(session, user.id, [deal.id], interaction.occurred_at)
        has_task = await session.scalar(
            select(Task.id).where(Task.interaction_id == interaction.id).limit(1)
        )
        if body.follow_up_days is not None and has_task is None:
            # It was logged without the task the dialog offers.
            session.add(
                Task(
                    user_id=user.id,
                    title=follow_up_title(interaction),
                    due_date=follow_up_due(interaction.occurred_at, body.follow_up_days),
                    contact_id=deal.contact_id,
                    deal_id=deal.id,
                    interaction_id=interaction.id,
                )
            )
    letter.sent_on = sent_on
    letter.interaction_id = interaction.id
    if letter.letter_date is None:
        letter.letter_date = sent_on
    await session.commit()
    await session.refresh(letter)
    return LetterRead.model_validate(letter)


@router.post("/{letter_id}/duplicate", response_model=LetterRead, status_code=201)
async def duplicate_letter(
    letter_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> LetterRead:
    """A new editable draft with the content of this letter, on the same deal.
    The sent date, the letter date, the interaction and the source file stay
    behind."""
    letter = await _get_owned(session, letter_id, user)
    _require_open_deal(letter.deal)
    copy = Letter(
        user_id=user.id,
        deal_id=letter.deal_id,
        **{field: getattr(letter, field) for field in _CONTENT_FIELDS},
    )
    session.add(copy)
    await session.commit()
    await session.refresh(copy)
    return LetterRead.model_validate(copy)


@router.delete("/{letter_id}", status_code=204)
async def delete_letter(
    letter_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Delete a draft or a sent letter, so a wrongly imported one can go. The
    interaction that records the sending stays."""
    letter = await _get_owned(session, letter_id, user)
    require_live(letter.deal, "Deal")
    await session.delete(letter)
    await session.commit()
