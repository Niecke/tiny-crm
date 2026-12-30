"""What the agent endpoint and the review endpoints share (#321).

An agent stages a change as an `AgentProposal`; the operator approves it, and
only then does it reach the CRM. Both sides need the same few things — check a
payload against the entity's own schema, find the target, resolve names for
display, apply the change — so they live here, and neither router imports the
other. That keeps the boundary from #320 intact: app/routers/agent.py never
sees a session credential, and app/routers/proposals.py never sees a token.

Applying goes through `apply_create` / `apply_update` in the session routers
and `mark_archived`: the code the web client itself runs, with the same
validation, history entries, stage events and recurrence. They do not commit,
so the caller can mark the proposal approved in the same transaction.
"""

import json
from typing import Any, cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import mark_archived, require_live
from app.audit import check_version
from app.auth.users import User
from app.db import one_at_a_time
from app.lead_privacy import redact_person_names
from app.leads import domain_key, lead_lock_key, same_company
from app.models import (
    Contact,
    Deal,
    Document,
    Interaction,
    Organization,
    Profile,
    Project,
    Task,
)
from app.models.lead import LeadCandidate
from app.models.proposal import AgentProposal
from app.models.sequence import SequenceEnrollment, SequenceTemplate
from app.routers import (
    contacts,
    deals,
    interactions,
    leads,
    organizations,
    profiles,
    projects,
    sequences,
    tasks,
)
from app.schemas.contact import ContactCreate, ContactRead, ContactUpdate
from app.schemas.deal import DealCreate, DealRead, DealUpdate
from app.schemas.interaction import InteractionCreate, InteractionRead, InteractionUpdate
from app.schemas.lead import LeadCandidateCreate, LeadCandidateRead
from app.schemas.organization import OrganizationCreate, OrganizationRead, OrganizationUpdate
from app.schemas.profile import ProfileCreate, ProfileRead, ProfileUpdate
from app.schemas.project import ProjectCreate, ProjectRead, ProjectUpdate
from app.schemas.proposal import EntityType, ProposalAction, ProposalSource
from app.schemas.sequence import SequenceEnrollmentCreate, SequenceEnrollmentRead
from app.schemas.task import TaskCreate, TaskRead, TaskUpdate

# entity type -> (Create, Update, Read) schemas.
# A lead candidate and a sequence enrollment have no Update schema: they can only
# be proposed as a create.
SCHEMAS: dict[EntityType, tuple[type[BaseModel], type[BaseModel] | None, type[BaseModel]]] = {
    "contact": (ContactCreate, ContactUpdate, ContactRead),
    "organization": (OrganizationCreate, OrganizationUpdate, OrganizationRead),
    "deal": (DealCreate, DealUpdate, DealRead),
    "task": (TaskCreate, TaskUpdate, TaskRead),
    "interaction": (InteractionCreate, InteractionUpdate, InteractionRead),
    "lead_candidate": (LeadCandidateCreate, None, LeadCandidateRead),
    "sequence_enrollment": (SequenceEnrollmentCreate, None, SequenceEnrollmentRead),
    "profile": (ProfileCreate, ProfileUpdate, ProfileRead),
    "project": (ProjectCreate, ProjectUpdate, ProjectRead),
}

# Types that exist only as a create: there is nothing to edit or archive.
CREATE_ONLY: frozenset[EntityType] = frozenset({"lead_candidate", "sequence_enrollment"})

# Create proposals of these types must link to at least one other record (#417):
# an interaction or task about nothing shows up on no contact, deal or project
# page, so an agent's misspelt link field would otherwise go unnoticed.
_REQUIRED_LINKS: dict[EntityType, tuple[str, ...]] = {
    "interaction": ("contact_ids", "organization_ids", "deal_ids", "project_ids"),
    "task": ("contact_id", "deal_id", "interaction_id", "project_ids"),
}

# entity type -> (ORM class, the attribute that names a row, label for errors).
MODELS: dict[EntityType, tuple[Any, str, str]] = {
    "contact": (Contact, "name", "Contact"),
    "organization": (Organization, "name", "Organization"),
    "deal": (Deal, "title", "Deal"),
    "task": (Task, "title", "Task"),
    "interaction": (Interaction, "subject", "Interaction"),
    "lead_candidate": (LeadCandidate, "company_name", "Lead candidate"),
    "sequence_enrollment": (SequenceEnrollment, "template_name", "Sequence"),
    "profile": (Profile, "name", "Profile"),
    "project": (Project, "name", "Project"),
}

# Payload fields that hold the id of another record, and what they point at.
# `*_id` holds one id, `*_ids` a list.
_REFERENCE_MODELS: dict[str, Any] = {
    "organization": Organization,
    "contact": Contact,
    "deal": Deal,
    "interaction": Interaction,
    "project": Project,
    "task": Task,
    "document": Document,
    "sequence_template": SequenceTemplate,
}
# The entity type of a proposal whose reserved id may stand in for each model.
# Tasks are left out on purpose: a project's `task_ids` names existing tasks only,
# and a pending task points at its project instead, so dependencies cannot loop.
_REFERENCE_ENTITY_TYPES: dict[Any, EntityType] = {
    Organization: "organization",
    Contact: "contact",
    Deal: "deal",
    Interaction: "interaction",
    Project: "project",
}
_REFERENCE_LABELS = {
    Organization: "name",
    Contact: "name",
    Deal: "title",
    Interaction: "subject",
    Project: "name",
    Task: "title",
    Document: "title",
    SequenceTemplate: "name",
}


def _reference_model(field: str) -> Any | None:
    for suffix in ("_ids", "_id"):
        if field.endswith(suffix):
            return _REFERENCE_MODELS.get(field.removesuffix(suffix))
    return None


def _reference_ids(values: dict[str, Any]) -> dict[Any, set[UUID]]:
    """Every id in `values` that names another record, grouped by model."""
    found: dict[Any, set[UUID]] = {}
    for field, value in values.items():
        model = _reference_model(field)
        if model is None or value is None:
            continue
        raw = value if isinstance(value, list) else [value]
        for item in raw:
            try:
                found.setdefault(model, set()).add(UUID(str(item)))
            except ValueError:
                continue
    return found


def validate_payload(
    entity_type: EntityType, action: ProposalAction, payload: dict[str, Any]
) -> dict[str, Any]:
    """The payload, checked against the entity's own schema and normalised.

    The result is what gets stored: JSON-safe and holding only the fields that
    were sent, so approving it later means exactly what the agent asked for.
    """
    if entity_type in CREATE_ONLY and action != "create":
        raise HTTPException(
            status_code=422,
            detail=f"A {entity_label(entity_type).lower()} can only be proposed as a create",
        )
    if action == "archive":
        if payload:
            raise HTTPException(status_code=422, detail="An archive takes no payload")
        return {}
    if "version" in payload:
        raise HTTPException(
            status_code=422,
            detail="version cannot be proposed; it is checked when the change is approved",
        )
    create_schema, update_schema, _read = SCHEMAS[entity_type]
    if action == "update" and not payload:
        raise HTTPException(status_code=422, detail="An update needs at least one field")
    schema = create_schema if action == "create" else update_schema
    assert schema is not None  # an update of a create-only type was refused above
    # The schemas ignore unknown fields, which suits the web forms but turned a
    # misspelt field (`contact_id` for `contact_ids`) into a silently dropped
    # one (#417). Refuse them here, in pydantic's own error shape, together
    # with any invalid values so one round trip names every problem. Every
    # `loc` starts with "payload", the request field the errors are about.
    errors: list[dict[str, Any]] = [
        {
            "type": "extra_forbidden",
            "loc": ["payload", name],
            "msg": "Extra inputs are not permitted",
            "input": payload[name],
        }
        for name in sorted(set(payload) - set(schema.model_fields))
    ]
    # The link rule is checked on the raw payload, so a missing link is named
    # in the same list as every other problem rather than in a second round.
    links = _REQUIRED_LINKS.get(entity_type) if action == "create" else None
    if links and not any(payload.get(field) for field in links):
        article = "An" if entity_type[0] in "aeiou" else "A"
        errors.append(
            {
                "type": "missing_link",
                "loc": ["payload"],
                "msg": f"{article} {entity_type} proposal needs at least one of {', '.join(links)}",
                "input": None,
            }
        )
    try:
        model = schema.model_validate(payload)
    except ValidationError as exc:
        for error in json.loads(exc.json(include_url=False, include_context=False)):
            error["loc"] = ["payload", *error["loc"]]
            errors.append(error)
    if errors:
        raise HTTPException(status_code=422, detail=errors)
    return model.model_dump(mode="json", exclude_unset=True)


async def load_target(
    session: AsyncSession, entity_type: EntityType, target_id: UUID, user: User
) -> Any:
    """The record, or 404 — whether it is missing or someone else's."""
    model, _attr, label = MODELS[entity_type]
    row = await session.get(model, target_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail=f"{label} not found")
    return row


def entity_label(entity_type: EntityType) -> str:
    """ "Contact", "Deal"… — how errors name the kind of record."""
    return MODELS[entity_type][2]


def label_of(entity_type: EntityType, row: Any) -> str:
    return str(getattr(row, MODELS[entity_type][1]))


async def check_references(
    session: AsyncSession, payload: dict[str, Any], user: User
) -> list[UUID]:
    """404 for any id in the payload that is missing or belongs to someone else.

    Run at submission so another tenant's id is never stored, and so the
    operator is never shown a name it should not see. The routers check again
    on approval, since things change in between.

    An id that names no record may be the reserved `entity_id` of one of the
    caller's pending create proposals of the matching type (#539). Returns the
    ids of those proposals — what the payload depends on.
    """
    parents: set[UUID] = set()
    for field, value in payload.items():
        model = _reference_model(field)
        if model is None or value is None:
            continue
        ids = {UUID(str(item)) for item in (value if isinstance(value, list) else [value])}
        if not ids:
            continue
        rows = await session.execute(
            select(model.id).where(model.id.in_(ids), model.user_id == user.id)
        )
        missing = ids - set(rows.scalars().all())
        if missing:
            reserved = await pending_reservations(session, missing, user)
            wanted_type = _REFERENCE_ENTITY_TYPES.get(model)
            if (
                any(p.entity_type != wanted_type or wanted_type is None for p in reserved.values())
                or set(reserved) != missing
            ):
                raise HTTPException(status_code=404, detail=f"Unknown id in {field}")
            parents.update(p.id for p in reserved.values())
    return sorted(parents)


MAX_PENDING_LEAD_PROPOSALS = 200


async def check_not_already_proposed(
    session: AsyncSession, payload: dict[str, Any], user: User
) -> None:
    """409 when a pending lead-candidate proposal of this user is the same company.

    Called at submission only, and before `check_applies`: its savepoint rolls
    back, and PostgreSQL releases a lock taken inside a rolled-back savepoint, so
    the lock must be taken outside it to last until commit. Not called on
    approval, where the proposal would match itself. Limit: a reviewer who edits
    a pending proposal into the same company as another pending one is not
    checked here; approving the second then fails with 409 "Already a lead
    candidate", so no duplicate row is written.
    """
    await one_at_a_time(session, lead_lock_key(user.id))
    new = LeadCandidateCreate.model_validate(payload)
    new_domain = domain_key(new.domain)
    pending = await session.scalars(
        select(AgentProposal).where(
            AgentProposal.user_id == user.id,
            AgentProposal.status == "pending",
            AgentProposal.entity_type == "lead_candidate",
            AgentProposal.action == "create",
        )
    )
    pending_rows = list(pending)
    if len(pending_rows) >= MAX_PENDING_LEAD_PROPOSALS:
        raise HTTPException(
            status_code=429,
            detail=(
                f"More than {MAX_PENDING_LEAD_PROPOSALS} lead proposals are waiting for "
                "approval; review them before proposing more"
            ),
        )
    for other in pending_rows:
        old = other.proposed_payload
        if same_company(
            name_a=new.company_name,
            firmenbuch_a=new.firmenbuch_number,
            postcode_a=new.postal_code,
            name_b=str(old.get("company_name", "")),
            firmenbuch_b=old.get("firmenbuch_number"),
            postcode_b=old.get("postal_code"),
        ) or (new_domain is not None and domain_key(old.get("domain")) == new_domain):
            raise HTTPException(
                status_code=409,
                detail=f"Already proposed and waiting for approval: {new.company_name}",
            )


async def pending_reservations(
    session: AsyncSession, entity_ids: set[UUID], user: User
) -> dict[UUID, AgentProposal]:
    """The caller's pending create proposals that reserved any of `entity_ids`."""
    if not entity_ids:
        return {}
    rows = await session.scalars(
        select(AgentProposal).where(
            AgentProposal.user_id == user.id,
            AgentProposal.status == "pending",
            AgentProposal.action == "create",
            AgentProposal.entity_id.in_(entity_ids),
        )
    )
    return {cast(UUID, p.entity_id): p for p in rows}


async def _unresolved_labels(
    session: AsyncSession, entity_ids: set[UUID], user: User
) -> dict[UUID, AgentProposal]:
    """Create proposals (any status) that reserved `entity_ids`, for labelling only."""
    if not entity_ids:
        return {}
    rows = await session.scalars(
        select(AgentProposal).where(
            AgentProposal.user_id == user.id,
            AgentProposal.action == "create",
            AgentProposal.entity_id.in_(entity_ids),
        )
    )
    return {cast(UUID, p.entity_id): p for p in rows}


# One submission or approval may pull in at most this many pending ancestors, so a
# single request cannot turn into thousands of inserts.
MAX_PENDING_ANCESTORS = 50


async def ancestors_in_order(
    session: AsyncSession, proposal_ids: list[UUID], user: User, *, lock: bool
) -> list[AgentProposal]:
    """The pending proposals `proposal_ids` build on, parents before children.

    Walks `depends_on` transitively and keeps the ones still pending: an
    approved parent's record exists already, and a rejected one would have made
    its children invalid. With `lock`, the rows are locked for the transaction.
    A proposal can only depend on one that existed before it, so there are no
    cycles.
    """
    found: dict[UUID, AgentProposal] = {}
    queue = list(proposal_ids)
    while queue:
        batch = [pid for pid in dict.fromkeys(queue) if pid not in found]
        queue = []
        if not batch:
            break
        if len(found) + len(batch) > MAX_PENDING_ANCESTORS:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"This depends on more than {MAX_PENDING_ANCESTORS} pending proposals; "
                    "approve or reject some of them first"
                ),
            )
        q = (
            select(AgentProposal)
            .where(
                AgentProposal.id.in_(batch),
                AgentProposal.user_id == user.id,
                AgentProposal.status == "pending",
            )
            .order_by(AgentProposal.id)
        )
        if lock:
            q = q.with_for_update()
        for proposal in await session.scalars(q):
            found[proposal.id] = proposal
            queue.extend(proposal.depends_on)
    ordered: list[AgentProposal] = []
    seen: set[UUID] = set()

    def visit(proposal: AgentProposal) -> None:
        if proposal.id in seen:
            return
        seen.add(proposal.id)
        for parent_id in proposal.depends_on:
            if parent_id in found:
                visit(found[parent_id])
        ordered.append(proposal)

    for proposal in sorted(found.values(), key=lambda p: p.created_at):
        visit(proposal)
    return ordered


class _DryRunDone(Exception):
    """Raised inside the savepoint of `check_applies` to roll it back."""


async def check_applies(
    session: AsyncSession,
    entity_type: EntityType,
    action: ProposalAction,
    target_id: UUID | None,
    payload: dict[str, Any],
    user: User,
    parents: list[UUID] | None = None,
) -> None:
    """Run the change through the routers' own checks, then undo it.

    The rules that live in the entity routers (a rate needs its currency, a lost
    reason needs the lost stage, a deal is priced one way) are not in the Create
    and Update schemas. Running the real apply inside a savepoint that is always
    rolled back lets submission refuse what approval would refuse, without
    keeping a second copy of those rules here. Raises the router's HTTPException.

    `parents` are the pending proposals the payload depends on (#539): they are
    applied first, inside the same savepoint, so the records the payload refers
    to exist and the router's rules about them (a contact's organization must
    match the deal's) still hold.
    """
    if action == "archive":
        return
    probe = AgentProposal(entity_type=entity_type, action=action, target_id=target_id)
    try:
        async with session.begin_nested():
            for ancestor in await ancestors_in_order(session, parents or [], user, lock=False):
                await apply(session, ancestor, ancestor.proposed_payload, user, None)
            await apply(session, probe, payload, user, None)
            raise _DryRunDone
    except _DryRunDone:
        pass


async def apply(
    session: AsyncSession,
    proposal: AgentProposal,
    payload: dict[str, Any],
    user: User,
    version: int | None,
) -> UUID:
    """Make the change, without committing. Returns the id of the record.

    Errors (422, 404, 409) raise from the routers' own checks, before anything
    is committed, so the proposal simply stays pending.
    """
    entity_type = cast(EntityType, proposal.entity_type)
    create_schema, update_schema, _read = SCHEMAS[entity_type]
    if proposal.action == "create":
        body = create_schema.model_validate(payload)
        created: Any
        match entity_type:
            case "contact":
                created = await contacts.apply_create(
                    session, cast(ContactCreate, body), user, id=proposal.entity_id
                )
            case "organization":
                created = await organizations.apply_create(
                    session, cast(OrganizationCreate, body), user, id=proposal.entity_id
                )
            case "deal":
                created = await deals.apply_create(
                    session, cast(DealCreate, body), user, id=proposal.entity_id
                )
            case "task":
                created = await tasks.apply_create(
                    session, cast(TaskCreate, body), user, id=proposal.entity_id
                )
            case "interaction":
                created = await interactions.apply_create(
                    session, cast(InteractionCreate, body), user, id=proposal.entity_id
                )
            case "lead_candidate":
                created = await leads.apply_create(
                    session, cast(LeadCandidateCreate, body), user, id=proposal.entity_id
                )
            case "sequence_enrollment":
                created = await sequences.apply_create(
                    session, cast(SequenceEnrollmentCreate, body), user, id=proposal.entity_id
                )
            case "profile":
                created = await profiles.apply_create(
                    session, cast(ProfileCreate, body), user, id=proposal.entity_id
                )
            case "project":
                created = await projects.apply_create(
                    session, cast(ProjectCreate, body), user, id=proposal.entity_id
                )
        return cast(UUID, created.id)

    target_id = proposal.target_id
    if target_id is None:
        raise HTTPException(status_code=409, detail="This proposal has no target")
    if proposal.action == "archive":
        row = await load_target(session, entity_type, target_id, user)
        check_version(row, version, entity_label(entity_type))
        mark_archived(session, row, True, user)
        return target_id

    if update_schema is None:
        raise HTTPException(status_code=409, detail="This kind of record cannot be updated")
    update = update_schema.model_validate({**payload, "version": version})
    match entity_type:
        case "contact":
            await contacts.apply_update(session, target_id, cast(ContactUpdate, update), user)
        case "organization":
            await organizations.apply_update(
                session, target_id, cast(OrganizationUpdate, update), user
            )
        case "deal":
            await deals.apply_update(session, target_id, cast(DealUpdate, update), user)
        case "task":
            await tasks.apply_update(session, target_id, cast(TaskUpdate, update), user)
        case "interaction":
            await interactions.apply_update(
                session, target_id, cast(InteractionUpdate, update), user
            )
        case "profile":
            await profiles.apply_update(session, target_id, cast(ProfileUpdate, update), user)
        case "project":
            await projects.apply_update(session, target_id, cast(ProjectUpdate, update), user)
        case "lead_candidate" | "sequence_enrollment":
            raise HTTPException(status_code=409, detail="This kind of record cannot be updated")
    return target_id


async def stage(
    session: AsyncSession,
    user: User,
    *,
    entity_type: EntityType,
    action: ProposalAction,
    target_id: UUID | None,
    payload: dict[str, Any],
    reason: str,
    source: ProposalSource,
    api_token_id: UUID | None = None,
    interaction_id: UUID | None = None,
) -> AgentProposal:
    """Check a proposed change and add it to the queue, without committing.

    Checked now against the entity's own schema and the routers' rules, so a
    proposal that could never be applied is refused at once instead of waiting
    in the inbox. Nothing in the CRM changes.

    The check rolls back a savepoint, which leaves a changed target expired:
    read what you need of it before calling.
    """
    payload = validate_payload(entity_type, action, payload)
    if target_id is not None:
        target = await load_target(session, entity_type, target_id, user)
        require_live(target, entity_label(entity_type))
    parents = await check_references(session, payload, user)
    if entity_type == "lead_candidate":
        # Before check_applies, so its lock outlives that savepoint's rollback.
        await check_not_already_proposed(session, payload, user)
    await check_applies(session, entity_type, action, target_id, payload, user, parents)
    if entity_type == "lead_candidate":
        # Like the report: no names of people until a letter has gone out (GDPR.md).
        reason = redact_person_names(reason)[0]
    proposal = AgentProposal(
        user_id=user.id,
        api_token_id=api_token_id,
        source=source,
        interaction_id=interaction_id,
        entity_type=entity_type,
        action=action,
        target_id=target_id,
        proposed_payload=payload,
        reason=reason,
        # The id the record will get on approval; other proposals may use it.
        entity_id=uuid4() if action == "create" else None,
        depends_on=parents,
    )
    session.add(proposal)
    return proposal


def _read_values(entity_type: EntityType, read_schema: type[BaseModel], row: Any) -> dict[str, Any]:
    """The row as its Read schema shows it, as JSON-safe values."""
    if entity_type == "organization":
        # OrganizationRead needs a contact_count that the list routes compute
        # with a subquery. No proposal can change it, so it is not worth a query.
        fields = {n: getattr(row, n) for n in read_schema.model_fields if n != "contact_count"}
        return read_schema.model_validate({**fields, "contact_count": 0}).model_dump(mode="json")
    return read_schema.model_validate(row, from_attributes=True).model_dump(mode="json")


async def current_values(
    session: AsyncSession, proposals: list[AgentProposal]
) -> dict[UUID, tuple[str, dict[str, Any]]]:
    """For updates and archives: proposal id → (target label, its present values).

    An update gets the present value of each proposed field plus `version`, so
    the card can show Current | Proposed and approve against that version. An
    archive gets `archived_at`. One query per entity type, not per proposal.
    """
    wanted: dict[EntityType, set[UUID]] = {}
    for proposal in proposals:
        if proposal.action != "create" and proposal.target_id is not None:
            wanted.setdefault(cast(EntityType, proposal.entity_type), set()).add(proposal.target_id)
    rows: dict[tuple[str, UUID], dict[str, Any]] = {}
    labels: dict[tuple[str, UUID], str] = {}
    for entity_type, ids in wanted.items():
        model, _attr, _label = MODELS[entity_type]
        read_schema = SCHEMAS[entity_type][2]
        found = await session.scalars(select(model).where(model.id.in_(ids)))
        for row in found:
            rows[(entity_type, row.id)] = _read_values(entity_type, read_schema, row)
            labels[(entity_type, row.id)] = label_of(entity_type, row)

    result: dict[UUID, tuple[str, dict[str, Any]]] = {}
    for proposal in proposals:
        key = (proposal.entity_type, proposal.target_id)
        if proposal.target_id is None or key not in rows:
            continue
        row_values = rows[key]
        if proposal.action == "archive":
            keep = {
                "archived_at": row_values.get("archived_at"),
                "version": row_values.get("version"),
            }
        else:
            keep = {k: row_values.get(k) for k in proposal.proposed_payload}
            keep["version"] = row_values.get("version")
        result[proposal.id] = (labels[key], keep)
    return result


async def reference_labels(
    session: AsyncSession,
    proposals: list[AgentProposal],
    current: dict[UUID, tuple[str, dict[str, Any]]],
    user: User,
) -> dict[str, str]:
    """id → name for every record the payloads and current values refer to."""
    wanted: dict[Any, set[UUID]] = {}
    sources = [p.applied_payload or p.proposed_payload for p in proposals]
    sources += [p.proposed_payload for p in proposals if p.applied_payload]
    sources += [values for _label, values in current.values()]
    for values in sources:
        for model, ids in _reference_ids(values).items():
            wanted.setdefault(model, set()).update(ids)
    labels: dict[str, str] = {}
    for model, ids in wanted.items():
        attr = getattr(model, _REFERENCE_LABELS[model])
        rows = await session.execute(
            select(model.id, attr).where(model.id.in_(ids), model.user_id == user.id)
        )
        for row_id, name in rows.all():
            labels[str(row_id)] = str(name)
    # Ids that are not records yet: a pending create proposal reserved them.
    unresolved = {i for ids in wanted.values() for i in ids if str(i) not in labels}
    for entity_id, reserved in (await _unresolved_labels(session, unresolved, user)).items():
        entity_type = cast(EntityType, reserved.entity_type)
        name = reserved.proposed_payload.get(MODELS[entity_type][1])
        state = "pending" if reserved.status == "pending" else reserved.status
        labels[str(entity_id)] = f"{name or entity_label(entity_type)} ({state})"
    return labels
