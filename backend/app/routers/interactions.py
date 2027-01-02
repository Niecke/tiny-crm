from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import sequences
from app.archive import archived_is, require_archived, require_live, set_archived
from app.audit import check_version, erase_history, record_update, snapshot
from app.auth import current_active_user
from app.auth.users import User
from app.db import contains, count_rows, get_session, reserved_id
from app.leads import mark_leads_contacted
from app.links import filter_by_link, load_scoped
from app.models.contact import Contact
from app.models.deal import Deal
from app.models.interaction import (
    Interaction,
    interaction_contacts,
    interaction_deals,
    interaction_organizations,
    interaction_projects,
)
from app.models.organization import Organization
from app.models.project import Project
from app.models.task import Task
from app.organization_scope import interactions_of
from app.recurrence import follow_up_due as follow_up_due  # re-exported: letters.py, tests
from app.routers.deals import apply_stage
from app.schemas.interaction import (
    OUTBOUND_KINDS,
    InteractionCreate,
    InteractionDirection,
    InteractionKind,
    InteractionRead,
    InteractionUpdate,
)
from app.schemas.page import Page
from app.tag_filter import has_tags

router = APIRouter(prefix="/interactions", tags=["interactions"])

# Everything an interaction can be about: the API field, the relationship it
# fills, the model its ids are checked against, and the join table plus its
# column for the list filter.
LINKS = (
    ("contact_ids", "contacts", Contact, interaction_contacts, "contact_id"),
    (
        "organization_ids",
        "organizations",
        Organization,
        interaction_organizations,
        "organization_id",
    ),
    ("deal_ids", "deals", Deal, interaction_deals, "deal_id"),
    ("project_ids", "projects", Project, interaction_projects, "project_id"),
)


async def _get_owned(session: AsyncSession, interaction_id: UUID, user: User) -> Interaction:
    interaction = await session.get(Interaction, interaction_id)
    if interaction is None or interaction.user_id != user.id:
        raise HTTPException(status_code=404, detail="Interaction not found")
    return interaction


async def _apply_links(
    session: AsyncSession, interaction: Interaction, values: dict[str, object], user_id: UUID
) -> None:
    """Replace whichever link lists the caller sent, leaving the rest alone."""
    for field, attribute, model, _table, _column in LINKS:
        if field not in values:
            continue
        # An explicit null clears the links, as an empty list does.
        ids = cast(list[UUID] | None, values[field]) or []
        rows = await load_scoped(session, model, ids, user_id)
        # The query returns rows in no particular order; keep the caller's, so
        # "the first contact" of a follow-up task is the one they picked first.
        position = {row_id: index for index, row_id in reversed(list(enumerate(ids)))}
        rows.sort(key=lambda row: position[row.id])
        setattr(interaction, attribute, rows)


@router.get("/", response_model=Page[InteractionRead])
async def list_interactions(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    search: str | None = None,
    contact_id: UUID | None = None,
    # "Every call about this deal" — with contacts as the only link, there was
    # no way to ask.
    organization_id: UUID | None = None,
    include_contacts: bool = False,
    deal_id: UUID | None = None,
    project_id: UUID | None = None,
    kind: InteractionKind | None = None,
    direction: InteractionDirection | None = None,
    upcoming: bool | None = None,
    # Inclusive bounds, so a client can fetch exactly one calendar window.
    occurred_after: AwareDatetime | None = None,
    occurred_before: AwareDatetime | None = None,
    # Every given tag, exactly as GET /tags returns it: see app/tag_filter.py.
    tag: list[str] | None = Query(default=None),
    archived: bool = False,
    # Only interactions linked to nothing: no contact, organization, deal or
    # project. They show up on no detail page, so this is how to find them.
    unlinked: bool = False,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Page[InteractionRead]:
    """List interactions, newest first.

    `upcoming=true` returns only planned (future) entries, oldest first so the
    next appointment comes up top; `upcoming=false` returns only the past log.
    `occurred_after` / `occurred_before` bound `occurred_at` inclusively.
    `unlinked=true` returns only interactions without any link.
    `direction` keeps only outbound, inbound or internal interactions.
    `include_contacts=true`, with `organization_id`, also returns what is linked
    only to one of the organization's contacts, each entry once.
    """
    if include_contacts and organization_id is None:
        raise HTTPException(status_code=422, detail="include_contacts requires organization_id.")
    query = select(Interaction).where(
        Interaction.user_id == user.id, archived_is(Interaction, archived)
    )
    if search:
        query = query.where(contains(Interaction.subject, search))
    if (tagged := has_tags(Interaction.tags, tag)) is not None:
        query = query.where(tagged)
    if kind:
        query = query.where(Interaction.kind == kind)
    if direction:
        query = query.where(Interaction.direction == direction)
    # With the contacts' entries too, the organization is not a plain link
    # filter.
    linked_organization = organization_id
    if include_contacts and organization_id is not None:
        query = query.where(Interaction.id.in_(interactions_of(organization_id, user.id)))
        linked_organization = None
    for target_id, (_field, _attr, _model, table, column) in zip(
        (contact_id, linked_organization, deal_id, project_id), LINKS, strict=True
    ):
        if target_id is not None:
            query = filter_by_link(query, table, "interaction_id", column, target_id)
    if unlinked:
        for _field, _attr, _model, table, _column in LINKS:
            # Correlate only to Interaction: when the same link table is
            # joined by a link-id filter above, auto-correlation would strip
            # it from the subquery and leave it without a FROM.
            query = query.where(
                ~exists().where(table.c.interaction_id == Interaction.id).correlate(Interaction)
            )
    now = datetime.now(UTC)
    if upcoming is True:
        query = query.where(Interaction.occurred_at >= now)
    elif upcoming is False:
        query = query.where(Interaction.occurred_at < now)
    if (
        occurred_after is not None
        and occurred_before is not None
        and occurred_after > occurred_before
    ):
        raise HTTPException(
            status_code=422, detail="occurred_after must not be after occurred_before."
        )
    if occurred_after is not None:
        query = query.where(Interaction.occurred_at >= occurred_after)
    if occurred_before is not None:
        query = query.where(Interaction.occurred_at <= occurred_before)

    total = await count_rows(session, query)

    # Ascending for planned entries so the next appointment comes up top,
    # descending everywhere else so the newest log entry does. id breaks ties,
    # otherwise rows can repeat or vanish between pages.
    if upcoming is True:
        query = query.order_by(Interaction.occurred_at.asc(), Interaction.id.asc())
    else:
        query = query.order_by(Interaction.occurred_at.desc(), Interaction.id.asc())

    result = await session.execute(query.offset(skip).limit(limit))
    return Page[InteractionRead](
        items=[InteractionRead.model_validate(i) for i in result.scalars().all()],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.get("/{interaction_id}", response_model=InteractionRead)
async def get_interaction(
    interaction_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> InteractionRead:
    return InteractionRead.model_validate(await _get_owned(session, interaction_id, user))


def _is_sent_outreach(interaction: Interaction) -> bool:
    """A letter or email that has actually gone out, not one still planned."""
    return interaction.kind in OUTBOUND_KINDS and interaction.done


def _is_sent_outbound(interaction: Interaction) -> bool:
    """Sent outreach that went out *from us*: what makes a linked lead contacted."""
    return _is_sent_outreach(interaction) and interaction.direction == "outbound"


async def _mark_leads(session: AsyncSession, user: User, interaction: Interaction) -> None:
    """Move the `checked` leads of the interaction's deals to `contacted`."""
    if _is_sent_outbound(interaction):
        await mark_leads_contacted(
            session, user.id, [d.id for d in interaction.deals], interaction.occurred_at
        )


def follow_up_title(interaction: Interaction) -> str:
    """The task title: `Follow up on outreach letter to Maria Muster (ACME)`.

    The organization is the first linked one, else the contact's own; whatever
    is unknown is left out rather than shown empty.
    """
    contact = interaction.contacts[0] if interaction.contacts else None
    if interaction.organizations:
        organization: Organization | None = interaction.organizations[0]
    else:
        organization = contact.organization if contact is not None else None
    title = f"Follow up on outreach {interaction.kind}"
    if contact is not None and organization is not None:
        return f"{title} to {contact.name} ({organization.name})"
    if contact is not None:
        return f"{title} to {contact.name}"
    if organization is not None:
        return f"{title} to {organization.name}"
    return title


def _advance_draft_deals(
    session: AsyncSession,
    user: User,
    interaction: Interaction,
    only: Deal | None = None,
) -> None:
    """Sending the outreach is what takes a drafted deal into the pipeline.

    Through `apply_stage` like the stage endpoint, so the move is on record.
    Deals already past `draft` are left where they are, and so are archived
    ones, which the stage endpoint refuses to move as well. With `only`, no
    other deal linked to the interaction moves.
    """
    for deal in interaction.deals:
        if only is not None and deal.id != only.id:
            continue
        if deal.stage != "draft" or deal.archived_at is not None:
            continue
        before = snapshot(deal)
        apply_stage(deal, "lead", None)
        record_update(session, user, deal, before)


async def apply_create(
    session: AsyncSession, body: InteractionCreate, user: User, *, id: UUID | None = None
) -> Interaction:
    """Validate and add an interaction without committing.

    Split from the route so that approving an agent proposal (#321) runs
    exactly this, inside its own transaction.
    """
    # InteractionCreate itself refuses follow_up_days on any other kind.
    link_fields = {field for field, *_ in LINKS}
    template = None
    if body.sequence_template_id is not None:
        # Before anything is added, so a foreign template is a plain 404.
        template = await sequences.get_owned_template(session, body.sequence_template_id, user)
    interaction = Interaction(
        **body.model_dump(exclude=link_fields | {"follow_up_days", "sequence_template_id"}),
        user_id=user.id,
        **reserved_id(id),
    )
    await _apply_links(session, interaction, body.model_dump(), user.id)
    session.add(interaction)
    if _is_sent_outreach(interaction):
        _advance_draft_deals(session, user, interaction)
    await session.flush()
    await _mark_leads(session, user, interaction)

    if template is not None:
        # The first linked deal, as for the follow-up task. Sent outreach is
        # the first step already done; a planned one is not.
        await sequences.enroll(
            session,
            user,
            interaction.deals[0],
            template,
            started_at=interaction.occurred_at,
            first_done_channel=interaction.kind if interaction.done else None,
        )
    await sequences.stop_for_reply(session, user, interaction)

    if body.follow_up_days is not None:
        # The links come from the relationships just loaded through
        # load_scoped, so they are the caller's own.
        session.add(
            Task(
                user_id=user.id,
                title=follow_up_title(interaction),
                due_date=follow_up_due(interaction.occurred_at, body.follow_up_days),
                contact_id=interaction.contacts[0].id if interaction.contacts else None,
                deal_id=interaction.deals[0].id if interaction.deals else None,
                interaction_id=interaction.id,
            )
        )
        await session.flush()
    return interaction


@router.post("/", response_model=InteractionRead, status_code=201)
async def create_interaction(
    body: InteractionCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> InteractionRead:
    interaction = await apply_create(session, body, user)
    await session.commit()
    await session.refresh(interaction)
    return InteractionRead.model_validate(interaction)


async def apply_update(
    session: AsyncSession, interaction_id: UUID, body: InteractionUpdate, user: User
) -> Interaction:
    """Validate and apply an interaction change without committing."""
    interaction = await _get_owned(session, interaction_id, user)
    require_live(interaction, "Interaction")
    updates = body.model_dump(exclude_unset=True)
    check_version(interaction, updates.pop("version", None), "Interaction")
    before = snapshot(interaction)
    was_sent = _is_sent_outreach(interaction)
    await _apply_links(session, interaction, updates, user.id)
    for field, value in updates.items():
        # The link lists are handled above; setattr would assign raw ids.
        if not field.endswith("_ids"):
            setattr(interaction, field, value)
    record_update(session, user, interaction, before)
    # Only the moment it goes out counts — after the links, so a deal linked
    # in the same save moves too. A later edit of a sent letter moves nothing.
    if not was_sent and _is_sent_outreach(interaction):
        _advance_draft_deals(session, user, interaction)
    # Whenever the saved state qualifies: only `checked` leads move, so a
    # repeat is harmless, and a deal linked later counts.
    await session.flush()
    await _mark_leads(session, user, interaction)
    # After links and fields are set. Safe on every save: only an inbound
    # entry from after the sequence started counts.
    await sequences.stop_for_reply(session, user, interaction)
    return interaction


@router.patch("/{interaction_id}", response_model=InteractionRead)
async def update_interaction(
    interaction_id: UUID,
    body: InteractionUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> InteractionRead:
    interaction = await apply_update(session, interaction_id, body, user)
    await session.commit()
    await session.refresh(interaction)
    return InteractionRead.model_validate(interaction)


@router.post("/{interaction_id}/archive", response_model=InteractionRead)
async def archive_interaction(
    interaction_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> InteractionRead:
    """Put the entry away: off every timeline, and out of the briefing if planned."""
    interaction = await _get_owned(session, interaction_id, user)
    await set_archived(session, interaction, True, user)
    return InteractionRead.model_validate(interaction)


@router.post("/{interaction_id}/restore", response_model=InteractionRead)
async def restore_interaction(
    interaction_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> InteractionRead:
    """Bring an archived entry back onto the timelines it was on."""
    interaction = await _get_owned(session, interaction_id, user)
    await set_archived(session, interaction, False, user)
    return InteractionRead.model_validate(interaction)


@router.delete("/{interaction_id}", status_code=204)
async def delete_interaction(
    interaction_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Erase the entry for good. Only once it has been archived."""
    interaction = await _get_owned(session, interaction_id, user)
    require_archived(interaction, "Interaction")
    await erase_history(session, interaction)
    await session.delete(interaction)
    await session.commit()
