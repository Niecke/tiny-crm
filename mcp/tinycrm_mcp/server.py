"""A stdio MCP server over tinyCRM's agent API: read, plus proposals (#320, #321).

Configured by two environment variables:

  TINYCRM_URL        the API base, as the frontend uses it: `https://crm.example.com/api`
                     (the ingress strips `/api`), or `http://localhost:8000` against a
                     local uvicorn
  TINYCRM_API_TOKEN  a `tc_live_…` token from Account → API tokens

Each read tool is one GET on `/v1/agent/*` and returns the JSON body as is: the
endpoints are already compact. Each `tinycrm_propose_*` tool is one POST to
`/v1/agent/proposals`: it stages a change that waits for the operator to approve
it in tinyCRM → Approvals, and writes nothing to the CRM itself. Failures are
raised, so the MCP client sees a tool error it can show the model.
"""

import os
import sys
from typing import Any
from urllib.parse import quote

import httpx2
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

TOKEN_PREFIX = "tc_live_"

server = MCPServer("tinycrm")

_client: httpx2.AsyncClient | None = None


class TinyCrmError(ToolError):
    """A request tinyCRM refused or could not answer.

    A ToolError, not a plain exception: the SDK passes its message to the client
    and hides everyone else's, and this message is for the model to act on.
    """


def configure(url: str, token: str, transport: httpx2.AsyncBaseTransport | None = None) -> None:
    """Point the tools at a tinyCRM. `transport` is for tests."""
    global _client
    _client = httpx2.AsyncClient(
        base_url=url.rstrip("/"),
        headers={"Authorization": f"Bearer {token}"},
        timeout=15,
        transport=transport,
    )


async def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    if _client is None:
        raise TinyCrmError("tinycrm-mcp is not configured")
    try:
        response = await _client.get(f"/v1/agent{path}", params=params)
    except httpx2.HTTPError as exc:
        raise TinyCrmError(f"could not reach tinyCRM: {type(exc).__name__}") from exc
    if response.status_code == 401:
        raise TinyCrmError("token invalid or revoked")
    if response.status_code == 404:
        raise TinyCrmError("not found")
    if response.is_error:
        raise TinyCrmError(f"tinyCRM answered {response.status_code}: {_detail(response)}")
    try:
        body: dict[str, Any] = response.json()
    except ValueError as exc:
        raise TinyCrmError("tinyCRM did not return JSON — check TINYCRM_URL") from exc
    return body


PROPOSAL_HINT = "pending until the operator approves it in tinyCRM → Approvals"


async def _post(path: str, body: dict[str, Any]) -> dict[str, Any]:
    if _client is None:
        raise TinyCrmError("tinycrm-mcp is not configured")
    try:
        response = await _client.post(f"/v1/agent{path}", json=body)
    except httpx2.HTTPError as exc:
        raise TinyCrmError(f"could not reach tinyCRM: {type(exc).__name__}") from exc
    if response.status_code == 401:
        raise TinyCrmError("token invalid or revoked")
    if response.status_code == 403:
        raise TinyCrmError(
            "this token may not propose changes — create one with 'Allow proposing changes'"
        )
    if response.status_code == 404:
        raise TinyCrmError("not found")
    if response.status_code == 422:
        raise TinyCrmError(f"invalid proposal: {_detail(response)}")
    if response.is_error:
        raise TinyCrmError(f"tinyCRM answered {response.status_code}: {_detail(response)}")
    try:
        answer: dict[str, Any] = response.json()
    except ValueError as exc:
        raise TinyCrmError("tinyCRM did not return JSON — check TINYCRM_URL") from exc
    return answer


def _given(**fields: Any) -> dict[str, Any]:
    """The arguments that were actually passed: None means "not sent"."""
    return {key: value for key, value in fields.items() if value is not None}


async def _propose(
    entity_type: str,
    action: str,
    payload: dict[str, Any],
    reason: str,
    target_id: str | None = None,
) -> dict[str, Any]:
    body = _given(
        entity_type=entity_type,
        action=action,
        target_id=target_id,
        payload=payload,
        reason=reason,
    )
    answer = await _post("/proposals", body)
    return {
        "id": answer.get("id"),
        "status": answer.get("status"),
        "entity_id": answer.get("entity_id"),
        "hint": PROPOSAL_HINT,
    }


def _detail(response: httpx2.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return response.reason_phrase
    return str(detail) if detail is not None else response.reason_phrase


@server.tool()
async def tinycrm_search(query: str, limit: int = 5) -> dict[str, Any]:
    """Find contacts, organizations, open deals, profiles and projects matching every
    word of `query`.

    Returns `{q, hits: [{type, id, title, subtitle?}]}` where type is `contact`,
    `organization`, `deal`, `profile` (a listing on a platform or with an
    agency) or `project`. Use the id with tinycrm_get_contact,
    tinycrm_get_organization or tinycrm_get_deal; there is no get tool for a
    profile or a project. `limit` is the most hits
    per type (1-20, default 5).
    """
    return await _get("/search", {"q": query, "limit": limit})


@server.tool()
async def tinycrm_get_contact(contact_id: str) -> dict[str, Any]:
    """A contact's profile (job title, organization, email, phone, tags, notes) and
    their five most recent interactions. `open_tasks` lists up to 20 open tasks about
    the contact or one of their deals, future ones included, soonest due first (check
    it before proposing a follow-up). `contact_id` is an id from tinycrm_search."""
    return await _get(f"/contacts/{quote(contact_id, safe='')}")


@server.tool()
async def tinycrm_get_organization(organization_id: str) -> dict[str, Any]:
    """An organization (domain, email, phone, address, industry, notes) with its
    contacts, open deals and five most recent interactions. Each deal carries its
    `contact_id` / `contact_name` when it is linked to a contact, plus
    `expected_value` and `currency`. `open_tasks` lists up to 20 open tasks about its
    people or deals, future ones included, soonest due first (check it before proposing
    a follow-up). `organization_id` is an id from tinycrm_search."""
    return await _get(f"/organizations/{quote(organization_id, safe='')}")


@server.tool()
async def tinycrm_get_pipeline() -> dict[str, Any]:
    """The open pipeline: every deal still being prepared or competed for, in stage
    order, with `days_in_stage` and `totals` of expected value per currency. Each
    deal carries `contact_id` / `organization_id` next to their names when linked."""
    return await _get("/deals/open")


@server.tool()
async def tinycrm_get_deal(deal_id: str) -> dict[str, Any]:
    """One deal in any stage, won and lost ones included: its value (value type,
    fixed value or rate and volume, expected value, currency), stage, days in stage,
    probability, expected close and closed dates, lost reason, notes excerpt, the
    `contact` and `organization` it is linked to as `{id, name}`, and its latest stage
    moves, and `open_tasks`: up to 20 open tasks about the deal, future ones included,
    soonest due first. Archived deals carry `archived: true`. `deal_id` is an id from
    tinycrm_search, tinycrm_get_pipeline or tinycrm_get_organization."""
    return await _get(f"/deals/{quote(deal_id, safe='')}")


@server.tool()
async def tinycrm_get_today_tasks() -> dict[str, Any]:
    """Open tasks that are overdue and those due today, in the operator's timezone."""
    return await _get("/tasks/today")


@server.tool()
async def tinycrm_list_sequence_templates() -> dict[str, Any]:
    """The operator's outreach sequences: `{templates: [{id, name, steps, end_action}]}`.

    A step has `offset_days` (days after the step before), `channel` and a task
    `title`. Use an `id` as `sequence_template_id` in
    tinycrm_propose_sequence_enrollment or tinycrm_propose_interaction_log.
    """
    return await _get("/sequence-templates")


@server.tool()
async def tinycrm_propose_contact_creation(
    name: str,
    reason: str,
    job_title: str | None = None,
    organization_id: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    city: str | None = None,
    country: str | None = None,
    tags: list[str] | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Propose a new contact. Nothing is created until the operator approves it.

    `reason` is why — shown to the operator next to the proposal (e.g. "Met at the
    Vienna meetup, asked for an intro"). `organization_id` is an id from
    tinycrm_search; `country`
    is a two-letter code. Returns `{id, status, entity_id, hint}`; `entity_id` is the
    id the contact gets once approved, usable in later proposals (e.g. as
    `contact_id` of a task or in `contact_ids` of an interaction).
    """
    payload = _given(
        name=name,
        job_title=job_title,
        organization_id=organization_id,
        email=email,
        phone=phone,
        city=city,
        country=country,
        tags=tags,
        notes=notes,
    )
    return await _propose("contact", "create", payload, reason)


@server.tool()
async def tinycrm_propose_contact_update(
    contact_id: str, changes: dict[str, Any], reason: str
) -> dict[str, Any]:
    """Propose changes to a contact. Nothing changes until the operator approves.

    `changes` holds only the fields to change, under the contact's field names:
    name, job_title, organization_id, email, phone, city, country, tags, notes.
    `contact_id` is an id from tinycrm_search. `reason` is why. Returns
    `{id, status, entity_id, hint}` (`entity_id` is null for an update).
    """
    return await _propose("contact", "update", changes, reason, target_id=contact_id)


@server.tool()
async def tinycrm_propose_project_creation(
    name: str,
    start_date: str,
    reason: str,
    description: str | None = None,
    end_date: str | None = None,
    deal_id: str | None = None,
    contact_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Propose a new project. Nothing is created until the operator approves it.

    Search first (tinycrm_search) so an existing project is not proposed twice.
    `start_date` and `end_date` are ISO dates (`2026-12-01`); `deal_id` is the deal
    that paid for the work and `contact_ids` the people on it, ids from
    tinycrm_search or the `entity_id` of a pending deal or contact proposal.
    `reason` is why. Returns `{id, status, entity_id, hint}`; `entity_id` is the id
    the project gets once approved, usable in later proposals (as `project_id` of a
    task or in `project_ids` of an interaction).
    """
    payload = _given(
        name=name,
        start_date=start_date,
        description=description,
        end_date=end_date,
        deal_id=deal_id,
        contact_ids=contact_ids,
    )
    return await _propose("project", "create", payload, reason)


@server.tool()
async def tinycrm_propose_project_update(
    project_id: str, changes: dict[str, Any], reason: str
) -> dict[str, Any]:
    """Propose changes to a project. Nothing changes until the operator approves.

    `changes` holds only the fields to change, under the project's field names:
    name, description, start_date, end_date, deal_id, contact_ids, task_ids,
    document_ids. An id list replaces the project's whole list. `project_id` is an
    id from tinycrm_search. `reason` is why. Returns `{id, status, entity_id, hint}`
    (`entity_id` is null for an update).
    """
    return await _propose("project", "update", changes, reason, target_id=project_id)


@server.tool()
async def tinycrm_propose_deal_update(
    deal_id: str, changes: dict[str, Any], reason: str
) -> dict[str, Any]:
    """Propose changes to a deal. Nothing changes until the operator approves.

    `changes` holds only the fields to change, under the deal's field names:
    title, stage (draft, lead, qualified, proposal, negotiation, won, running,
    completed, lost), lost_reason, probability, expected_close_date, notes. `deal_id` is an id from
    tinycrm_search or tinycrm_get_pipeline. `reason` is why. Returns
    `{id, status, entity_id, hint}` (`entity_id` is null for an update).
    """
    return await _propose("deal", "update", changes, reason, target_id=deal_id)


@server.tool()
async def tinycrm_propose_task_creation(
    title: str,
    reason: str,
    due_date: str | None = None,
    priority: int | None = None,
    contact_id: str | None = None,
    deal_id: str | None = None,
    description: str | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Propose a new task. Nothing is created until the operator approves it.

    `due_date` is ISO 8601 (`2026-12-01`); `priority` an integer; `contact_id`,
    `deal_id` and `project_id` ids from tinycrm_search. At least one of the three is
    required: a task linked to nothing is refused. Unknown fields are refused too.
    Each may also be the `entity_id` of a pending contact, deal or project proposal.
    `reason` is why. Returns `{id, status, entity_id, hint}`.
    """
    payload = _given(
        title=title,
        due_date=due_date,
        priority=priority,
        contact_id=contact_id,
        deal_id=deal_id,
        description=description,
        project_ids=None if project_id is None else [project_id],
    )
    return await _propose("task", "create", payload, reason)


@server.tool()
async def tinycrm_propose_interaction_log(
    subject: str,
    occurred_at: str,
    reason: str,
    kind: str = "note",
    notes: str | None = None,
    contact_ids: list[str] | None = None,
    organization_ids: list[str] | None = None,
    deal_ids: list[str] | None = None,
    follow_up_days: int | None = None,
    sequence_template_id: str | None = None,
    project_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Propose logging an interaction (a call, meeting, email, note…). Nothing is
    logged until the operator approves it.

    `kind` is one of call, meeting, event, email, letter, note, other. `occurred_at` is an
    ISO 8601 timestamp with a timezone (`2026-11-10T10:00:00Z`). The id lists come
    from tinycrm_search. At least one id in `contact_ids`, `organization_ids`,
    `deal_ids` or `project_ids` is required: an interaction linked to nothing is refused. Unknown
    fields are refused too. `follow_up_days` (1–365, letter or email only) also
    files a follow-up task due that many days after `occurred_at` once approved.
    `sequence_template_id` (an id from tinycrm_list_sequence_templates; outbound
    letter or email, with a deal in `deal_ids`, and not together with
    `follow_up_days`) starts that outreach sequence on the first deal instead.
    The id lists may also hold the `entity_id` of a pending contact or project
    proposal: approving this interaction then approves that one first. `reason` is why.
    Returns `{id, status, entity_id, hint}`.
    """
    payload = _given(
        subject=subject,
        occurred_at=occurred_at,
        kind=kind,
        notes=notes,
        contact_ids=contact_ids,
        organization_ids=organization_ids,
        deal_ids=deal_ids,
        follow_up_days=follow_up_days,
        sequence_template_id=sequence_template_id,
        project_ids=project_ids,
    )
    return await _propose("interaction", "create", payload, reason)


@server.tool()
async def tinycrm_propose_sequence_enrollment(
    sequence_template_id: str, deal_id: str, reason: str
) -> dict[str, Any]:
    """Propose starting an outreach sequence on a deal. Nothing starts until the
    operator approves it.

    `sequence_template_id` is an id from tinycrm_list_sequence_templates and
    `deal_id` one from tinycrm_search or tinycrm_get_pipeline (it may also be the
    `entity_id` of a pending deal proposal). The deal must be in draft or lead and
    not already in a sequence. Once approved, the first step becomes a task for the
    operator; nothing is ever sent automatically. `reason` is why. Returns
    `{id, status, entity_id, hint}`.
    """
    payload = _given(sequence_template_id=sequence_template_id, deal_id=deal_id)
    return await _propose("sequence_enrollment", "create", payload, reason)


@server.tool()
async def tinycrm_propose_lead_candidate_creation(
    company_name: str,
    source: str,
    collected_on: str,
    reason: str,
    address: str | None = None,
    postal_code: str | None = None,
    city: str | None = None,
    industry: str | None = None,
    firmenbuch_number: str | None = None,
    domain: str | None = None,
    source_url: str | None = None,
    score: int | None = None,
    verdict: str | None = None,
    category: str | None = None,
    entry_angle: str | None = None,
) -> dict[str, Any]:
    """Propose a new lead candidate: a company that might become a client or partner.

    Nothing is created until the operator approves it. `source` is where the data
    was found (e.g. "WKO Firmen A-Z") and `collected_on` the day it was found, an
    ISO date (2026-12-01); both are required. `source_url` is the page, `domain`
    the company's website. Send `city` and `industry` whenever known: the Leads
    filters use them. `score` is 0-10, `verdict` one of hot, warm, watch,
    not_a_fit, `category` client or partner, `entry_angle` a short report on the
    company — facts about the company, not the names of the people behind it.
    `reason` is why, shown next to the proposal.

    A 409 (`tinyCRM answered 409: ...`) means tinyCRM will not take this company:
    it is on the block list, marked do not contact, already a lead or an
    organization, or already proposed. Skip it; do not retry. Returns
    `{id, status, entity_id, hint}`.
    """
    payload = _given(
        company_name=company_name,
        source=source,
        collected_on=collected_on,
        address=address,
        postal_code=postal_code,
        city=city,
        industry=industry,
        firmenbuch_number=firmenbuch_number,
        domain=domain,
        source_url=source_url,
        score=score,
        verdict=verdict,
        category=category,
        entry_angle=entry_angle,
    )
    return await _propose("lead_candidate", "create", payload, reason)


def main() -> None:
    url = os.environ.get("TINYCRM_URL", "").strip()
    token = os.environ.get("TINYCRM_API_TOKEN", "").strip()
    if not url:
        sys.exit("tinycrm-mcp: TINYCRM_URL is not set (e.g. https://crm.example.com/api)")
    if not token.startswith(TOKEN_PREFIX):
        sys.exit(f"tinycrm-mcp: TINYCRM_API_TOKEN must be set to a token starting {TOKEN_PREFIX}")
    configure(url, token)
    # stdio: the client launches this as a subprocess. Nothing but the protocol
    # may be written to stdout.
    server.run("stdio")


if __name__ == "__main__":
    main()
