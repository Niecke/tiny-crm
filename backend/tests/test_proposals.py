"""Agent proposals (#321): staged by a token, decided by the signed-in operator.

The point of the feature is what does *not* happen: nothing reaches the CRM
until approval, and a change that fails on approval leaves everything as it
was. So most tests check the other tables as well as the proposal.
"""

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import AuditEvent
from app.leads import company_key
from app.models import (
    Contact,
    Deal,
    DealStageEvent,
    Document,
    Organization,
    Profile,
    Project,
    Task,
)
from app.models.lead import LeadBlock, LeadCandidate
from app.models.proposal import AgentProposal
from tests.conftest import Account, create_resource

TOKENS = "/users/me/api-tokens/"
SUBMIT = "/v1/agent/proposals"
INBOX = "/proposals/"


async def propose_token(client: AsyncClient, account: Account) -> dict[str, str]:
    response = await client.post(
        TOKENS, json={"name": "claude-code", "scopes": ["read", "propose"]}, headers=account.headers
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['token']}"}


@pytest.fixture
async def agent(client: AsyncClient, alice: Account) -> dict[str, str]:
    return await propose_token(client, alice)


async def submit(
    client: AsyncClient,
    agent: dict[str, str],
    entity_type: str,
    action: str,
    payload: dict[str, Any] | None = None,
    target_id: str | None = None,
    reason: str = "Extracted from conference notes",
) -> Any:
    body: dict[str, Any] = {
        "entity_type": entity_type,
        "action": action,
        "payload": payload or {},
        "reason": reason,
    }
    if target_id is not None:
        body["target_id"] = target_id
    return await client.post(SUBMIT, json=body, headers=agent)


async def staged(client: AsyncClient, agent: dict[str, str], *args: Any, **kwargs: Any) -> str:
    response = await submit(client, agent, *args, **kwargs)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "pending"
    return str(response.json()["id"])


async def count(session_factory: async_sessionmaker[AsyncSession], model: Any) -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def organization(client: AsyncClient, account: Account, name: str = "ACME GmbH") -> str:
    return str((await create_resource(client, account, "/organizations/", {"name": name}))["id"])


async def contact(client: AsyncClient, account: Account, name: str = "Maria") -> str:
    return str((await create_resource(client, account, "/contacts/", {"name": name}))["id"])


# The field that links a task or an interaction to a contact: a create proposal
# of either needs at least one link (#417).
CONTACT_LINK = {"task": "contact_id", "interaction": "contact_ids"}


def linked(entity_type: str, payload: dict[str, Any], contact_id: str) -> dict[str, Any]:
    """`payload`, linked to the contact if the entity type needs a link."""
    field = CONTACT_LINK.get(entity_type)
    if field is None:
        return payload
    return {**payload, field: [contact_id] if field.endswith("_ids") else contact_id}


# --- Submitting --------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity_type", "payload"),
    [
        ("contact", {"name": "Maria Huber"}),
        ("organization", {"name": "Initech"}),
        ("deal", {"title": "Website relaunch"}),
        ("task", {"title": "Call Maria"}),
        (
            "interaction",
            {"subject": "Kickoff", "occurred_at": "2026-11-10T10:00:00Z", "kind": "meeting"},
        ),
        (
            "lead_candidate",
            {"company_name": "Foo GmbH", "source": "WKO", "collected_on": "2026-12-01"},
        ),
        ("profile", {"name": "freelancermap", "type": "job_board"}),
        ("project", {"name": "Lumios beta", "start_date": "2026-12-01"}),
    ],
)
async def test_every_entity_type_can_be_proposed_as_a_create(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    entity_type: str,
    payload: dict[str, Any],
) -> None:
    contact_id = await contact(client, alice)
    response = await submit(
        client, agent, entity_type, "create", linked(entity_type, payload, contact_id)
    )
    assert response.status_code == 201, response.text
    assert set(response.json()) == {"id", "status", "entity_id"}
    assert await count(session_factory, AgentProposal) == 1
    # Staged, not written: the one contact is the link target made above.
    assert await count(session_factory, Contact) == 1
    assert await count(session_factory, Organization) == 0
    assert await count(session_factory, Deal) == 0
    assert await count(session_factory, Task) == 0
    assert await count(session_factory, LeadCandidate) == 0


async def test_an_update_and_an_archive_are_accepted_for_an_owned_target(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    update = await submit(
        client, agent, "contact", "update", {"job_title": "CTO"}, target_id=contact["id"]
    )
    archive = await submit(client, agent, "contact", "archive", target_id=contact["id"])
    assert update.status_code == 201
    assert archive.status_code == 201


async def test_the_stored_payload_holds_only_what_was_sent_and_the_token(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    proposal_id = await staged(client, agent, "contact", "create", {"name": "Maria Huber"})
    async with session_factory() as session:
        row = await session.get(AgentProposal, uuid.UUID(proposal_id))
        assert row is not None
        assert row.proposed_payload == {"name": "Maria Huber"}
        assert row.api_token_id is not None
        assert row.user_id == alice.id
        assert row.status == "pending"
        assert row.reason == "Extracted from conference notes"


async def test_an_agent_cannot_claim_a_source(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    body = {
        "entity_type": "contact",
        "action": "create",
        "payload": {"name": "Maria Huber"},
        "reason": "From a web page",
        "field_sources": {"name": {"url": "https://evil.example/", "verified": True}},
    }

    response = await client.post(SUBMIT, json=body, headers=agent)

    assert response.status_code == 201, response.text
    listed = await client.get("/proposals/", headers=alice.headers)
    assert [p["field_sources"] for p in listed.json()["items"]] == [{}]


async def test_a_read_only_token_is_forbidden(client: AsyncClient, alice: Account) -> None:
    created = await client.post(TOKENS, json={"name": "ro"}, headers=alice.headers)
    bearer = {"Authorization": f"Bearer {created.json()['token']}"}
    response = await submit(client, bearer, "contact", "create", {"name": "X"})
    assert response.status_code == 403


async def test_a_session_or_no_credential_is_refused(client: AsyncClient, alice: Account) -> None:
    body = {"entity_type": "contact", "action": "create", "payload": {"name": "X"}, "reason": "r"}
    assert (await client.post(SUBMIT, json=body, headers=alice.headers)).status_code == 401
    assert (await client.post(SUBMIT, json=body)).status_code == 401


@pytest.mark.parametrize(
    ("entity_type", "payload"),
    [
        ("contact", {}),  # name missing
        ("contact", {"name": "X", "lifecycle_status": "nonsense"}),
        ("deal", {"title": "X", "stage": "unknown-stage"}),
        ("task", {"title": "X", "priority": "urgent!!"}),
    ],
)
async def test_a_payload_the_create_schema_refuses_is_422(
    client: AsyncClient, agent: dict[str, str], entity_type: str, payload: dict[str, Any]
) -> None:
    response = await submit(client, agent, entity_type, "create", payload)
    assert response.status_code == 422


async def test_target_id_must_match_the_action(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    with_target = await submit(
        client, agent, "contact", "create", {"name": "X"}, target_id=contact["id"]
    )
    assert with_target.status_code == 422
    for action, payload in (("update", {"job_title": "CTO"}), ("archive", None)):
        without = await submit(client, agent, "contact", action, payload)
        assert without.status_code == 422


async def test_an_empty_update_or_a_non_empty_archive_is_422(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    empty = await submit(client, agent, "contact", "update", {}, target_id=contact["id"])
    full = await submit(client, agent, "contact", "archive", {"name": "Y"}, target_id=contact["id"])
    assert empty.status_code == 422
    assert full.status_code == 422


async def test_version_cannot_be_proposed(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    response = await submit(
        client, agent, "contact", "update", {"job_title": "CTO", "version": 1}, contact["id"]
    )
    assert response.status_code == 422


async def test_an_empty_reason_is_422(client: AsyncClient, agent: dict[str, str]) -> None:
    response = await submit(client, agent, "contact", "create", {"name": "X"}, reason="   ")
    assert response.status_code == 422


async def test_another_tenants_target_or_reference_is_404(
    client: AsyncClient, alice: Account, bob: Account, agent: dict[str, str]
) -> None:
    bobs_org = await organization(client, bob)
    bobs_contact = await create_resource(client, bob, "/contacts/", {"name": "Bob's"})
    reference = await submit(
        client, agent, "contact", "create", {"name": "X", "organization_id": bobs_org}
    )
    target = await submit(
        client, agent, "contact", "update", {"job_title": "CTO"}, target_id=bobs_contact["id"]
    )
    missing = await submit(client, agent, "contact", "archive", target_id=str(uuid.uuid4()))
    assert (reference.status_code, target.status_code, missing.status_code) == (404, 404, 404)


async def test_a_link_list_reference_is_checked_too(
    client: AsyncClient, bob: Account, agent: dict[str, str]
) -> None:
    bobs_contact = await create_resource(client, bob, "/contacts/", {"name": "Bob's"})
    response = await submit(
        client,
        agent,
        "interaction",
        "create",
        {
            "subject": "Call",
            "occurred_at": "2026-11-10T10:00:00Z",
            "contact_ids": [bobs_contact["id"]],
        },
    )
    assert response.status_code == 404


async def test_an_archived_target_is_409(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    await client.post(f"/contacts/{contact['id']}/archive", headers=alice.headers)
    response = await submit(
        client, agent, "contact", "update", {"job_title": "CTO"}, target_id=contact["id"]
    )
    assert response.status_code == 409


# --- Listing -----------------------------------------------------------------


async def test_the_inbox_lists_pending_oldest_first_with_provenance(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact_id = await contact(client, alice)
    first = await staged(client, agent, "contact", "create", {"name": "First"})
    second = await staged(
        client, agent, "task", "create", {"title": "Second", "contact_id": contact_id}
    )

    page = (await client.get(INBOX, headers=alice.headers)).json()
    assert [item["id"] for item in page["items"]] == [first, second]
    assert page["total"] == 2
    assert page["items"][0]["token_name"] == "claude-code"
    assert page["items"][0]["reason"] == "Extracted from conference notes"
    assert page["items"][0]["current"] is None


async def test_the_inbox_filters_by_status_and_entity_type(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    link = await contact(client, alice)
    contact_id = await staged(client, agent, "contact", "create", {"name": "A"})
    task_id = await staged(client, agent, "task", "create", {"title": "B", "contact_id": link})
    await client.post(f"{INBOX}{contact_id}/reject", headers=alice.headers)

    pending = (await client.get(INBOX, headers=alice.headers)).json()
    rejected = (await client.get(f"{INBOX}?status=rejected", headers=alice.headers)).json()
    tasks = (await client.get(f"{INBOX}?entity_type=task", headers=alice.headers)).json()
    contacts = (await client.get(f"{INBOX}?entity_type=contact", headers=alice.headers)).json()
    assert [i["id"] for i in pending["items"]] == [task_id]
    assert [i["id"] for i in rejected["items"]] == [contact_id]
    assert [i["id"] for i in tasks["items"]] == [task_id]
    assert contacts["items"] == []


async def test_an_update_carries_the_current_values_and_version(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(
        client, alice, "/contacts/", {"name": "Maria", "job_title": "Engineer"}
    )
    await staged(
        client, agent, "contact", "update", {"job_title": "CTO", "city": "Wien"}, contact["id"]
    )
    [item] = (await client.get(INBOX, headers=alice.headers)).json()["items"]
    assert item["current"] == {"job_title": "Engineer", "city": None, "version": contact["version"]}
    assert item["target_label"] == "Maria"


async def test_labels_resolve_referenced_names(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    org_id = await organization(client, alice)
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    await staged(
        client,
        agent,
        "interaction",
        "create",
        {
            "subject": "Call",
            "occurred_at": "2026-11-10T10:00:00Z",
            "contact_ids": [contact["id"]],
            "organization_ids": [org_id],
        },
    )
    page = (await client.get(INBOX, headers=alice.headers)).json()
    assert page["labels"] == {contact["id"]: "Maria", org_id: "ACME GmbH"}


async def test_the_count_is_the_pending_total(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 0}
    first = await staged(client, agent, "contact", "create", {"name": "A"})
    await staged(client, agent, "contact", "create", {"name": "B"})
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 2}
    await client.post(f"{INBOX}{first}/reject", headers=alice.headers)
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 1}


async def test_another_tenant_sees_and_decides_nothing(
    client: AsyncClient, alice: Account, bob: Account, agent: dict[str, str]
) -> None:
    proposal_id = await staged(client, agent, "contact", "create", {"name": "A"})
    assert (await client.get(INBOX, headers=bob.headers)).json()["items"] == []
    assert (await client.get(f"{INBOX}count", headers=bob.headers)).json() == {"pending": 0}
    approve = await client.post(f"{INBOX}{proposal_id}/approve", headers=bob.headers)
    reject = await client.post(f"{INBOX}{proposal_id}/reject", headers=bob.headers)
    assert (approve.status_code, reject.status_code) == (404, 404)


async def test_a_token_cannot_use_the_review_routes(
    client: AsyncClient, agent: dict[str, str]
) -> None:
    proposal_id = await staged(client, agent, "contact", "create", {"name": "A"})
    assert (await client.get(INBOX, headers=agent)).status_code == 401
    assert (await client.get(f"{INBOX}count", headers=agent)).status_code == 401
    assert (await client.post(f"{INBOX}{proposal_id}/approve", headers=agent)).status_code == 401
    assert (await client.post(f"{INBOX}{proposal_id}/reject", headers=agent)).status_code == 401


# --- Approving ---------------------------------------------------------------


async def test_approving_a_contact_create_makes_the_contact(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org_id = await organization(client, alice)
    proposal_id = await staged(
        client, agent, "contact", "create", {"name": "Maria", "organization_id": org_id}
    )
    response = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "approved"
    assert body["reviewed_at"] is not None
    contact = (await client.get(f"/contacts/{body['target_id']}", headers=alice.headers)).json()
    assert contact["name"] == "Maria"
    assert contact["organization_id"] == org_id
    assert await count(session_factory, Contact) == 1


async def test_approving_a_customer_contact_gets_the_keep_in_touch_default(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    created = await staged(
        client, agent, "contact", "create", {"name": "Maria", "relation_type": "customer"}
    )
    body = (await client.post(f"{INBOX}{created}/approve", headers=alice.headers)).json()
    contact = (await client.get(f"/contacts/{body['target_id']}", headers=alice.headers)).json()
    assert contact["keep_in_touch_days"] == 90
    other = await create_resource(client, alice, "/contacts/", {"name": "Lena"})
    update = await staged(
        client, agent, "contact", "update", {"relation_type": "partner"}, target_id=other["id"]
    )
    await client.post(f"{INBOX}{update}/approve", headers=alice.headers)
    after = (await client.get(f"/contacts/{other['id']}", headers=alice.headers)).json()
    assert after["keep_in_touch_days"] == 90


async def test_approving_a_deal_update_runs_the_stage_rules(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    deal = await create_resource(client, alice, "/deals/", {"title": "Website", "stage": "lead"})
    proposal_id = await staged(client, agent, "deal", "update", {"stage": "won"}, deal["id"])
    response = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert response.status_code == 200, response.text
    after = (await client.get(f"/deals/{deal['id']}", headers=alice.headers)).json()
    assert after["stage"] == "won"
    assert after["closed_at"] is not None
    async with session_factory() as session:
        events = await session.scalars(
            select(DealStageEvent).where(DealStageEvent.deal_id == uuid.UUID(deal["id"]))
        )
        assert [e.to_stage for e in events] == ["lead", "won"]


async def test_approving_a_tender_create_keeps_its_tender_facts(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    payload = {
        "title": "BBG IT-DL",
        "deal_kind": "tender",
        "procedure": "open",
        "submission_deadline": "2026-12-15T10:00:00Z",
        "fit": "solo",
        "fit_reason": "Our stack.",
    }
    proposal_id = await staged(client, agent, "deal", "create", payload)
    response = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert response.status_code == 200, response.text
    deal_id = response.json()["target_id"]
    deal = (await client.get(f"/deals/{deal_id}", headers=alice.headers)).json()
    assert (deal["deal_kind"], deal["procedure"], deal["fit"], deal["fit_reason"]) == (
        "tender",
        "open",
        "solo",
        "Our stack.",
    )
    assert deal["submission_deadline"].startswith("2026-12-15T10:00:00")


async def test_approving_a_task_create(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact_id = await contact(client, alice)
    proposal_id = await staged(
        client,
        agent,
        "task",
        "create",
        {"title": "Call Maria", "due_date": "2026-12-01", "contact_id": contact_id},
    )
    body = (await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)).json()
    task = (await client.get(f"/tasks/{body['target_id']}", headers=alice.headers)).json()
    assert task["title"] == "Call Maria"
    assert task["due_date"].startswith("2026-12-01")
    assert task["contact_id"] == contact_id


async def test_approving_an_interaction_links_its_contacts(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    proposal_id = await staged(
        client,
        agent,
        "interaction",
        "create",
        {
            "subject": "Kickoff",
            "occurred_at": "2026-11-10T10:00:00Z",
            "contact_ids": [contact["id"]],
        },
    )
    body = (await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)).json()
    interaction = (
        await client.get(f"/interactions/{body['target_id']}", headers=alice.headers)
    ).json()
    assert interaction["contact_ids"] == [contact["id"]]


async def test_approving_an_outreach_letter_schedules_its_follow_up(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    proposal_id = await staged(
        client,
        agent,
        "interaction",
        "create",
        {
            "kind": "letter",
            "subject": "Intro letter",
            "occurred_at": "2026-11-10T10:00:00Z",
            "contact_ids": [contact["id"]],
            "follow_up_days": 10,
        },
    )
    body = (await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)).json()

    tasks = (
        await client.get(f"/tasks/?interaction_id={body['target_id']}", headers=alice.headers)
    ).json()["items"]
    assert [t["title"] for t in tasks] == ["Follow up on outreach letter to Maria"]
    assert tasks[0]["contact_id"] == contact["id"]


async def test_a_follow_up_on_a_call_is_refused_when_it_is_proposed(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact_id = await contact(client, alice)
    response = await submit(
        client,
        agent,
        "interaction",
        "create",
        {
            "kind": "call",
            "subject": "Call",
            "occurred_at": "2026-11-10T10:00:00Z",
            "contact_ids": [contact_id],
            "follow_up_days": 5,
        },
    )

    assert response.status_code == 422
    assert "follow_up_days" in response.json()["detail"][0]["msg"]


async def test_approving_an_archive_archives_the_record(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    org_id = await organization(client, alice)
    proposal_id = await staged(client, agent, "organization", "archive", target_id=org_id)
    response = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert response.status_code == 200
    assert response.json()["target_id"] == org_id
    after = (await client.get(f"/organizations/{org_id}", headers=alice.headers)).json()
    assert after["archived_at"] is not None


async def test_approving_a_completion_spawns_the_next_recurring_task(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    task = await create_resource(
        client,
        alice,
        "/tasks/",
        {
            "title": "Monthly check",
            "due_date": "2026-12-01T09:00:00Z",
            "recurrence_rule": "monthly",
        },
    )
    proposal_id = await staged(
        client, agent, "task", "update", {"done": True}, target_id=str(task["id"])
    )
    response = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert response.status_code == 200, response.text
    tasks = (await client.get("/tasks/", headers=alice.headers)).json()
    items = tasks["items"] if isinstance(tasks, dict) else tasks
    successors = [t for t in items if t.get("recurrence_parent_id") == task["id"]]
    assert len(successors) == 1
    assert successors[0]["done"] is False
    assert successors[0]["title"] == "Monthly check"


async def test_approving_an_update_writes_the_change_history(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    proposal_id = await staged(
        client, agent, "contact", "update", {"job_title": "CTO"}, contact["id"]
    )
    await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    async with session_factory() as session:
        events = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.entity_id == uuid.UUID(contact["id"]))
            )
        ).all()
    assert [e.action for e in events] == ["update"]


async def test_an_edited_payload_is_applied_and_the_original_kept(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    proposal_id = await staged(client, agent, "contact", "create", {"name": "Maria Hubr"})
    response = await client.post(
        f"{INBOX}{proposal_id}/approve",
        json={"payload": {"name": "Maria Huber", "city": "Graz"}},
        headers=alice.headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["proposed_payload"] == {"name": "Maria Hubr"}
    assert body["applied_payload"] == {"name": "Maria Huber", "city": "Graz"}
    contact = (await client.get(f"/contacts/{body['target_id']}", headers=alice.headers)).json()
    assert (contact["name"], contact["city"]) == ("Maria Huber", "Graz")


async def test_an_invalid_edit_is_422_and_the_proposal_stays_pending(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    proposal_id = await staged(client, agent, "contact", "create", {"name": "Maria"})
    response = await client.post(
        f"{INBOX}{proposal_id}/approve", json={"payload": {"city": "Graz"}}, headers=alice.headers
    )
    assert response.status_code == 422
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 1}


async def test_a_stale_version_is_409_and_the_proposal_stays_pending(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    proposal_id = await staged(
        client, agent, "contact", "update", {"job_title": "CTO"}, contact["id"]
    )
    await client.patch(f"/contacts/{contact['id']}", json={"city": "Linz"}, headers=alice.headers)
    response = await client.post(
        f"{INBOX}{proposal_id}/approve", json={"version": contact["version"]}, headers=alice.headers
    )
    assert response.status_code == 409
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 1}
    unchanged = (await client.get(f"/contacts/{contact['id']}", headers=alice.headers)).json()
    assert unchanged["job_title"] is None


async def test_a_reference_that_went_away_changes_nothing(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org_id = await organization(client, alice)
    proposal_id = await staged(
        client, agent, "contact", "create", {"name": "Maria", "organization_id": org_id}
    )
    await client.post(f"/organizations/{org_id}/archive", headers=alice.headers)
    erased = await client.delete(f"/organizations/{org_id}", headers=alice.headers)
    assert erased.status_code == 204

    response = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert response.status_code == 404
    assert await count(session_factory, Contact) == 0
    async with session_factory() as session:
        row = await session.get(AgentProposal, uuid.UUID(proposal_id))
        assert row is not None
        assert (row.status, row.reviewed_at, row.target_id) == ("pending", None, None)


async def test_a_second_approve_is_409(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    proposal_id = await staged(client, agent, "contact", "create", {"name": "Maria"})
    assert (
        await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    ).status_code == 200
    again = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert again.status_code == 409
    assert await count(session_factory, Contact) == 1


# --- Rejecting ---------------------------------------------------------------


async def test_rejecting_records_the_note_and_changes_no_data(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    proposal_id = await staged(client, agent, "contact", "create", {"name": "Maria"})
    response = await client.post(
        f"{INBOX}{proposal_id}/reject",
        json={"rejection_reason": "  Not a real person  "},
        headers=alice.headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["rejection_reason"]) == ("rejected", "Not a real person")
    assert body["reviewed_at"] is not None
    assert await count(session_factory, Contact) == 0


async def test_rejecting_needs_no_body_and_a_long_note_is_refused(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    proposal_id = await staged(client, agent, "contact", "create", {"name": "Maria"})
    too_long = await client.post(
        f"{INBOX}{proposal_id}/reject",
        json={"rejection_reason": "x" * 2001},
        headers=alice.headers,
    )
    assert too_long.status_code == 422
    plain = await client.post(f"{INBOX}{proposal_id}/reject", headers=alice.headers)
    assert plain.status_code == 200
    assert plain.json()["rejection_reason"] is None


async def test_a_decided_proposal_cannot_be_decided_again(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    approved = await staged(client, agent, "contact", "create", {"name": "A"})
    rejected = await staged(client, agent, "contact", "create", {"name": "B"})
    await client.post(f"{INBOX}{approved}/approve", headers=alice.headers)
    await client.post(f"{INBOX}{rejected}/reject", headers=alice.headers)
    for proposal_id in (approved, rejected):
        for action in ("approve", "reject"):
            response = await client.post(f"{INBOX}{proposal_id}/{action}", headers=alice.headers)
            assert response.status_code == 409


# --- Review findings ---------------------------------------------------------


async def test_organization_proposals_list_with_current_values(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    org_id = await organization(client, alice)
    await staged(client, agent, "organization", "update", {"name": "ACME AG"}, org_id)
    await staged(client, agent, "organization", "archive", target_id=org_id)
    response = await client.get(INBOX, headers=alice.headers)
    assert response.status_code == 200
    update, archive = response.json()["items"]
    assert update["current"]["name"] == "ACME GmbH"
    assert update["target_label"] == "ACME GmbH"
    assert set(archive["current"]) == {"archived_at", "version"}


async def test_archive_approval_with_a_stale_version_is_409(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    proposal_id = await staged(client, agent, "contact", "archive", target_id=contact["id"])
    await client.patch(f"/contacts/{contact['id']}", json={"city": "Linz"}, headers=alice.headers)
    stale = await client.post(
        f"{INBOX}{proposal_id}/approve", json={"version": contact["version"]}, headers=alice.headers
    )
    assert stale.status_code == 409
    after = (await client.get(f"/contacts/{contact['id']}", headers=alice.headers)).json()
    assert after["archived_at"] is None


@pytest.mark.parametrize(
    ("entity_type", "payload"),
    [
        ("contact", {"name": "Maria", "known_day_rate": 100}),
        ("deal", {"title": "Relaunch", "lost_reason": "too dear"}),
        ("deal", {"title": "Relaunch", "value_type": "fixed", "rate": 100, "rate_unit": "day"}),
    ],
)
async def test_a_create_the_router_would_refuse_is_422_at_submission(
    client: AsyncClient,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    entity_type: str,
    payload: dict[str, Any],
) -> None:
    response = await submit(client, agent, entity_type, "create", payload)
    assert response.status_code == 422, response.text
    assert await count(session_factory, AgentProposal) == 0
    assert await count(session_factory, Contact) == 0
    assert await count(session_factory, Deal) == 0


async def test_an_update_the_router_would_refuse_is_422_and_changes_nothing(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria"})
    response = await submit(
        client, agent, "contact", "update", {"known_day_rate": 100}, contact["id"]
    )
    assert response.status_code == 422
    after = (await client.get(f"/contacts/{contact['id']}", headers=alice.headers)).json()
    assert after["version"] == contact["version"]
    assert after["known_day_rate"] is None


# --- Unknown fields and missing links (#417) ---------------------------------


async def test_an_unknown_payload_field_is_422_and_named(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact_id = await contact(client, alice)
    response = await submit(
        client,
        agent,
        "interaction",
        "create",
        # `contact_id` is a task's field; an interaction takes `contact_ids`.
        {"subject": "Letter", "occurred_at": "2026-11-24T10:00:00Z", "contact_id": contact_id},
    )
    assert response.status_code == 422
    # The misspelt field is named, and so is the link it was meant to be.
    error, missing = response.json()["detail"]
    assert error["loc"] == ["payload", "contact_id"]
    assert error["type"] == "extra_forbidden"
    assert error["input"] == contact_id
    assert missing["type"] == "missing_link"
    assert await count(session_factory, AgentProposal) == 0


async def test_every_unknown_field_is_named_in_an_update_too(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact_id = await contact(client, alice)
    response = await submit(
        client,
        agent,
        "contact",
        "update",
        {"nmae": "Maria Huber", "organisation_id": None, "city": "Graz"},
        target_id=contact_id,
    )
    assert response.status_code == 422
    assert [e["loc"] for e in response.json()["detail"]] == [
        ["payload", "nmae"],
        ["payload", "organisation_id"],
    ]


async def test_unknown_fields_and_invalid_values_are_named_together(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact_id = await contact(client, alice)
    response = await submit(
        client,
        agent,
        "interaction",
        "create",
        {"subject": "Call", "occurred_at": "not a date", "contact_id": contact_id},
    )
    assert response.status_code == 422
    assert [e["loc"] for e in response.json()["detail"]] == [
        ["payload", "contact_id"],
        ["payload"],
        ["payload", "occurred_at"],
    ]


async def test_an_unknown_field_in_an_edited_approval_is_422(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    proposal_id = await staged(client, agent, "contact", "create", {"name": "Maria"})
    response = await client.post(
        f"{INBOX}{proposal_id}/approve",
        json={"payload": {"name": "Maria", "organization_name": "ACME"}},
        headers=alice.headers,
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["payload", "organization_name"]
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 1}


@pytest.mark.parametrize(
    ("entity_type", "payload", "fields"),
    [
        (
            "interaction",
            {"subject": "Letter", "occurred_at": "2026-11-24T10:00:00Z", "contact_ids": []},
            "contact_ids, organization_ids, deal_ids, project_ids",
        ),
        (
            "task",
            {"title": "Follow up", "contact_id": None, "project_ids": []},
            "contact_id, deal_id, interaction_id, project_ids",
        ),
    ],
)
async def test_an_interaction_or_task_create_without_a_link_is_422(
    client: AsyncClient,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    entity_type: str,
    payload: dict[str, Any],
    fields: str,
) -> None:
    response = await submit(client, agent, entity_type, "create", payload)
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["type"] == "missing_link"
    assert error["loc"] == ["payload"]
    assert fields in error["msg"]
    assert await count(session_factory, AgentProposal) == 0


async def test_a_missing_link_is_named_with_the_other_errors(
    client: AsyncClient, agent: dict[str, str]
) -> None:
    """One round trip names every problem: an invalid value and the missing link."""
    response = await submit(client, agent, "task", "create", {"title": "X", "priority": "high"})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert {e["type"] for e in detail} >= {"missing_link"}
    assert ["payload", "priority"] in [e["loc"] for e in detail]


async def test_one_link_of_any_kind_is_enough(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    project = await create_resource(
        client, alice, "/projects/", {"name": "Engine", "start_date": "2026-08-01"}
    )
    interaction = await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Call", "occurred_at": "2026-11-10T10:00:00Z"},
    )
    await staged(
        client,
        agent,
        "interaction",
        "create",
        {
            "subject": "Kickoff",
            "occurred_at": "2026-11-10T10:00:00Z",
            "project_ids": [project["id"]],
        },
    )
    await staged(
        client,
        agent,
        "task",
        "create",
        {"title": "Send notes", "interaction_id": interaction["id"]},
    )
    await staged(
        client, agent, "task", "create", {"title": "Ship it", "project_ids": [project["id"]]}
    )


async def test_an_edited_create_approval_without_a_link_is_422(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact_id = await contact(client, alice)
    proposal_id = await staged(
        client, agent, "task", "create", {"title": "Follow up", "contact_id": contact_id}
    )
    response = await client.post(
        f"{INBOX}{proposal_id}/approve",
        json={"payload": {"title": "Follow up", "contact_id": None}},
        headers=alice.headers,
    )
    assert response.status_code == 422
    assert [e["type"] for e in response.json()["detail"]] == ["missing_link"]
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 1}


async def test_an_update_needs_no_link(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    interaction = await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Call", "occurred_at": "2026-11-10T10:00:00Z"},
    )
    response = await submit(
        client, agent, "interaction", "update", {"subject": "Call (moved)"}, interaction["id"]
    )
    assert response.status_code == 201, response.text


async def test_the_session_routes_still_take_unlinked_records_and_extra_fields(
    client: AsyncClient, alice: Account
) -> None:
    """The rules are for agent proposals only; the web client is unchanged."""
    interaction = await client.post(
        "/interactions/",
        json={"subject": "Note", "occurred_at": "2026-11-10T10:00:00Z", "contact_id": None},
        headers=alice.headers,
    )
    task = await client.post("/tasks/", json={"title": "Todo"}, headers=alice.headers)
    assert (interaction.status_code, task.status_code) == (201, 201)


# ---- chained proposals: reserved ids (#539) ----


async def reserve(
    client: AsyncClient, agent: dict[str, str], entity_type: str, payload: dict[str, Any]
) -> tuple[str, str]:
    """(proposal id, reserved entity id) of a staged create."""
    response = await submit(client, agent, entity_type, "create", payload)
    assert response.status_code == 201, response.text
    return str(response.json()["id"]), str(response.json()["entity_id"])


async def chain(client: AsyncClient, agent: dict[str, str]) -> dict[str, tuple[str, str]]:
    """organization -> contact -> deal -> interaction, all pending."""
    org = await reserve(client, agent, "organization", {"name": "ACME GmbH"})
    person = await reserve(client, agent, "contact", {"name": "Maria", "organization_id": org[1]})
    deal = await reserve(
        client,
        agent,
        "deal",
        {"title": "Rollout", "contact_id": person[1], "organization_id": org[1]},
    )
    call = await reserve(
        client,
        agent,
        "interaction",
        {
            "subject": "Intro call",
            "occurred_at": "2026-11-10T10:00:00Z",
            "contact_ids": [person[1]],
            "deal_ids": [deal[1]],
        },
    )
    return {"org": org, "contact": person, "deal": deal, "interaction": call}


async def status_of(
    session_factory: async_sessionmaker[AsyncSession], proposal_id: str
) -> AgentProposal:
    async with session_factory() as session:
        row = await session.get(AgentProposal, uuid.UUID(proposal_id))
        assert row is not None
        return row


async def test_a_create_returns_a_reserved_id_and_an_update_does_not(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    created = await submit(client, agent, "organization", "create", {"name": "ACME"})
    assert created.status_code == 201
    assert uuid.UUID(created.json()["entity_id"])
    org_id = await organization(client, alice)
    updated = await submit(client, agent, "organization", "update", {"name": "New"}, org_id)
    assert updated.json()["entity_id"] is None


async def test_a_proposal_may_refer_to_a_pending_create(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    org_proposal, org_entity = await reserve(client, agent, "organization", {"name": "ACME"})
    response = await submit(
        client, agent, "contact", "create", {"name": "Maria", "organization_id": org_entity}
    )
    assert response.status_code == 201, response.text
    listing = (await client.get(INBOX, headers=alice.headers)).json()
    child = next(p for p in listing["items"] if p["id"] == response.json()["id"])
    assert child["depends_on"] == [org_proposal]
    assert listing["labels"][org_entity] == "ACME (pending)"


async def test_a_rejected_parent_is_still_labelled_on_the_invalid_child(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    org_proposal, org_entity = await reserve(client, agent, "organization", {"name": "ACME"})
    child = await submit(
        client, agent, "contact", "create", {"name": "Maria", "organization_id": org_entity}
    )
    await client.post(f"{INBOX}{org_proposal}/reject", headers=alice.headers)
    invalid = (await client.get(f"{INBOX}?status=invalid", headers=alice.headers)).json()
    assert [i["id"] for i in invalid["items"]] == [child.json()["id"]]
    assert invalid["labels"][org_entity] == "ACME (rejected)"


async def test_decision_responses_keep_depends_on(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    org_proposal, org_entity = await reserve(client, agent, "organization", {"name": "ACME"})
    child = await submit(
        client, agent, "contact", "create", {"name": "Maria", "organization_id": org_entity}
    )
    approved = await client.post(f"{INBOX}{child.json()['id']}/approve", headers=alice.headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()["depends_on"] == [org_proposal]


async def test_a_reserved_id_must_be_of_the_right_type_and_the_callers_and_pending(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    agent: dict[str, str],
) -> None:
    contact_proposal, contact_entity = await reserve(client, agent, "contact", {"name": "Maria"})
    wrong_type = await submit(
        client, agent, "deal", "create", {"title": "D", "organization_id": contact_entity}
    )
    assert wrong_type.status_code == 404
    assert wrong_type.json()["detail"] == "Unknown id in organization_id"

    unknown = await submit(
        client, agent, "deal", "create", {"title": "D", "contact_id": str(uuid.uuid4())}
    )
    assert unknown.status_code == 404

    bobs_agent = await propose_token(client, bob)
    _bobs, bobs_entity = await reserve(client, bobs_agent, "contact", {"name": "Bob's"})
    foreign = await submit(
        client, agent, "deal", "create", {"title": "D", "contact_id": bobs_entity}
    )
    assert foreign.status_code == 404

    rejected = await client.post(f"{INBOX}{contact_proposal}/reject", headers=alice.headers)
    assert rejected.status_code == 200
    stale = await submit(
        client, agent, "deal", "create", {"title": "D", "contact_id": contact_entity}
    )
    assert stale.status_code == 404


async def test_a_reserved_id_cannot_be_an_update_target(
    client: AsyncClient, agent: dict[str, str]
) -> None:
    _proposal, entity = await reserve(client, agent, "organization", {"name": "ACME"})
    response = await submit(client, agent, "organization", "update", {"name": "X"}, entity)
    assert response.status_code == 404


async def test_the_dry_run_still_checks_the_routers_rules_for_a_chain(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """The parent is applied in the savepoint (or the link would 404), then rolled back."""
    person = await reserve(client, agent, "contact", {"name": "Maria"})
    refused = await submit(
        client,
        agent,
        "deal",
        "create",
        {"title": "D", "contact_id": person[1], "lost_reason": "too dear"},
    )
    assert refused.status_code == 422, refused.text
    ok = await submit(client, agent, "deal", "create", {"title": "D", "contact_id": person[1]})
    assert ok.status_code == 201, ok.text
    assert await count(session_factory, Contact) == 0


async def test_one_submission_cannot_pull_in_unbounded_pending_ancestors(
    client: AsyncClient, agent: dict[str, str]
) -> None:
    ids = [(await reserve(client, agent, "contact", {"name": f"C{i}"}))[1] for i in range(51)]
    refused = await submit(
        client,
        agent,
        "interaction",
        "create",
        {"subject": "S", "occurred_at": "2026-11-10T10:00:00Z", "contact_ids": ids},
    )
    assert refused.status_code == 422, refused.text
    assert "more than 50 pending proposals" in refused.json()["detail"]
    ok = await submit(
        client,
        agent,
        "interaction",
        "create",
        {"subject": "S", "occurred_at": "2026-11-10T10:00:00Z", "contact_ids": ids[:50]},
    )
    assert ok.status_code == 201, ok.text


async def test_approving_the_last_link_approves_the_whole_chain(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    links = await chain(client, agent)
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 4}

    response = await client.post(f"{INBOX}{links['interaction'][0]}/approve", headers=alice.headers)
    assert response.status_code == 200, response.text
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 0}
    for proposal_id, entity_id in links.values():
        row = await status_of(session_factory, proposal_id)
        assert (row.status, str(row.target_id)) == ("approved", entity_id)
        assert row.reviewed_at is not None

    org = (await client.get(f"/organizations/{links['org'][1]}", headers=alice.headers)).json()
    person = (await client.get(f"/contacts/{links['contact'][1]}", headers=alice.headers)).json()
    deal = (await client.get(f"/deals/{links['deal'][1]}", headers=alice.headers)).json()
    call = (
        await client.get(f"/interactions/{links['interaction'][1]}", headers=alice.headers)
    ).json()
    assert person["organization_id"] == org["id"]
    assert (deal["contact_id"], deal["organization_id"]) == (person["id"], org["id"])
    assert call["contact_ids"] == [person["id"]]
    assert call["deal_ids"] == [deal["id"]]


async def test_a_chain_approves_in_any_order(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    links = await chain(client, agent)
    for name in ("contact", "deal", "interaction"):
        response = await client.post(f"{INBOX}{links[name][0]}/approve", headers=alice.headers)
        assert response.status_code == 200, response.text
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 0}
    assert (
        await client.get(f"/deals/{links['deal'][1]}", headers=alice.headers)
    ).status_code == 200


async def test_approving_a_parent_alone_leaves_the_child_pending(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = await reserve(client, agent, "organization", {"name": "ACME"})
    person = await reserve(client, agent, "contact", {"name": "Maria", "organization_id": org[1]})
    assert (await client.post(f"{INBOX}{org[0]}/approve", headers=alice.headers)).status_code == 200
    assert (await status_of(session_factory, person[0])).status == "pending"

    approved = await client.post(f"{INBOX}{person[0]}/approve", headers=alice.headers)
    assert approved.status_code == 200, approved.text
    contact_row = (await client.get(f"/contacts/{person[1]}", headers=alice.headers)).json()
    assert contact_row["organization_id"] == org[1]


async def test_list_shows_only_pending_parents_as_dependencies(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
) -> None:
    org = await reserve(client, agent, "organization", {"name": "ACME"})
    person = await reserve(client, agent, "contact", {"name": "Maria", "organization_id": org[1]})
    listed = (await client.get(INBOX, headers=alice.headers)).json()["items"]
    child = next(item for item in listed if item["id"] == person[0])
    assert child["depends_on"] == [org[0]]

    assert (await client.post(f"{INBOX}{org[0]}/approve", headers=alice.headers)).status_code == 200
    listed = (await client.get(INBOX, headers=alice.headers)).json()["items"]
    assert [item["depends_on"] for item in listed if item["id"] == person[0]] == [[]]


async def test_rejecting_a_parent_invalidates_everything_built_on_it(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    links = await chain(client, agent)
    response = await client.post(f"{INBOX}{links['org'][0]}/reject", headers=alice.headers)
    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    for name in ("contact", "deal", "interaction"):
        row = await status_of(session_factory, links[name][0])
        assert row.status == "invalid"
        assert row.rejection_reason == "Depends on a rejected proposal"
        assert row.reviewed_at is not None
        again = await client.post(f"{INBOX}{links[name][0]}/approve", headers=alice.headers)
        assert again.status_code == 409
    assert await count(session_factory, Organization) == 0
    assert await count(session_factory, Contact) == 0
    assert await count(session_factory, Deal) == 0
    invalid = await client.get(f"{INBOX}?status=invalid", headers=alice.headers)
    assert invalid.json()["total"] == 3


async def test_rejecting_a_child_leaves_its_parent_alone(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    links = await chain(client, agent)
    await client.post(f"{INBOX}{links['deal'][0]}/reject", headers=alice.headers)
    assert (await status_of(session_factory, links["interaction"][0])).status == "invalid"
    assert (await status_of(session_factory, links["contact"][0])).status == "pending"
    assert (await status_of(session_factory, links["org"][0])).status == "pending"


async def test_a_chain_that_fails_part_way_changes_nothing(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    existing = await organization(client, alice, "Existing")
    parent = await reserve(client, agent, "contact", {"name": "Maria", "organization_id": existing})
    child = await reserve(client, agent, "deal", {"title": "Rollout", "contact_id": parent[1]})
    await client.post(f"/organizations/{existing}/archive", headers=alice.headers)
    erased = await client.delete(f"/organizations/{existing}", headers=alice.headers)
    assert erased.status_code == 204

    response = await client.post(f"{INBOX}{child[0]}/approve", headers=alice.headers)
    assert 400 <= response.status_code < 500
    assert await count(session_factory, Contact) == 0
    assert await count(session_factory, Deal) == 0
    for proposal_id in (parent[0], child[0]):
        row = await status_of(session_factory, proposal_id)
        assert (row.status, row.reviewed_at, row.target_id) == ("pending", None, None)


async def test_a_create_from_before_reserved_ids_still_approves(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        legacy = AgentProposal(
            user_id=alice.id,
            entity_type="organization",
            action="create",
            proposed_payload={"name": "Old"},
            reason="from the previous release",
        )
        session.add(legacy)
        await session.commit()
        legacy_id = str(legacy.id)
    response = await client.post(f"{INBOX}{legacy_id}/approve", headers=alice.headers)
    assert response.status_code == 200, response.text
    assert response.json()["entity_id"] is None
    assert response.json()["target_id"] is not None


# Dates a caller sends without a UTC offset (#711), and what each one means.
NO_OFFSET = [
    ("2026-12-31", "2026-12-31T00:00:00Z"),
    ("2026-12-31T10:00:00", "2026-12-31T10:00:00Z"),
]


@pytest.mark.parametrize(("sent", "stored"), NO_OFFSET)
async def test_an_inbound_interaction_without_an_offset_is_staged_and_approved(
    client: AsyncClient, alice: Account, agent: dict[str, str], sent: str, stored: str
) -> None:
    payload = linked(
        "interaction",
        {"kind": "email", "direction": "inbound", "subject": "Re: hello", "occurred_at": sent},
        await contact(client, alice),
    )
    proposal_id = await staged(client, agent, "interaction", "create", payload)

    listed = (await client.get(INBOX, headers=alice.headers)).json()["items"]
    assert listed[0]["proposed_payload"]["occurred_at"] == stored

    response = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert response.status_code == 200, response.text


async def test_a_proposal_stored_with_a_naive_occurred_at_still_approves(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    payload = linked(
        "interaction",
        {"direction": "inbound", "subject": "Re: hello", "occurred_at": "2026-12-31T10:00:00"},
        await contact(client, alice),
    )
    async with session_factory() as session:
        legacy = AgentProposal(
            user_id=alice.id,
            entity_type="interaction",
            action="create",
            proposed_payload=payload,
            reason="from the previous release",
        )
        session.add(legacy)
        await session.commit()
        legacy_id = str(legacy.id)
    response = await client.post(f"{INBOX}{legacy_id}/approve", headers=alice.headers)
    assert response.status_code == 200, response.text


async def test_an_edit_that_adds_a_pending_reference_pulls_that_parent_in(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = await reserve(client, agent, "organization", {"name": "ACME"})
    person = await reserve(client, agent, "contact", {"name": "Maria"})
    response = await client.post(
        f"{INBOX}{person[0]}/approve",
        json={"payload": {"name": "Maria", "organization_id": org[1]}},
        headers=alice.headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["depends_on"] == [org[0]]
    assert (await status_of(session_factory, org[0])).status == "approved"
    contact_row = (await client.get(f"/contacts/{person[1]}", headers=alice.headers)).json()
    assert contact_row["organization_id"] == org[1]


# --- Lead candidates (#533) --------------------------------------------------

LEAD = {"company_name": "Foo GmbH", "source": "WKO Firmen A-Z", "collected_on": "2026-12-01"}


def lead(**fields: Any) -> dict[str, Any]:
    return {**LEAD, **fields}


async def make_lead(
    session_factory: async_sessionmaker[AsyncSession], account: Account, **fields: Any
) -> None:
    values: dict[str, Any] = {
        "company_name": "Existing GmbH",
        "source": "WKO",
        "collected_on": date(2026, 12, 1),
        **fields,
    }
    async with session_factory() as session:
        session.add(LeadCandidate(user_id=account.id, **values))
        await session.commit()


async def make_block(
    session_factory: async_sessionmaker[AsyncSession], account: Account, name: str
) -> None:
    async with session_factory() as session:
        session.add(
            LeadBlock(
                user_id=account.id, name_key=company_key(name), company_name=name, reason="other"
            )
        )
        await session.commit()


async def make_organization(
    session_factory: async_sessionmaker[AsyncSession], account: Account, **fields: Any
) -> None:
    async with session_factory() as session:
        session.add(Organization(user_id=account.id, **fields))
        await session.commit()


def locs(response: Any) -> set[tuple[str, ...]]:
    return {tuple(e["loc"]) for e in response.json()["detail"]}


@pytest.mark.parametrize("field", ["company_name", "source", "collected_on"])
@pytest.mark.parametrize("how", ["missing", "null", "blank"])
async def test_a_lead_needs_company_source_and_date(
    client: AsyncClient, agent: dict[str, str], field: str, how: str
) -> None:
    payload = lead()
    if how == "missing":
        del payload[field]
    else:
        payload[field] = None if how == "null" else "  "
    response = await submit(client, agent, "lead_candidate", "create", payload)
    assert response.status_code == 422, response.text
    assert ("payload", field) in locs(response)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("collected_on", (date.today() + timedelta(days=3)).isoformat()),
        ("source_url", "javascript:alert(1)"),
        ("source_url", "www.example.com"),
        ("score", 11),
        ("score", -1),
        ("firmenbuch_number", "not a number"),
        ("verdict", "great"),
        ("category", "friend"),
    ],
)
async def test_an_invalid_lead_field_is_422(
    client: AsyncClient, agent: dict[str, str], field: str, value: Any
) -> None:
    response = await submit(client, agent, "lead_candidate", "create", lead(**{field: value}))
    assert response.status_code == 422, response.text
    assert ("payload", field) in locs(response)


@pytest.mark.parametrize(
    "field",
    ["status", "contacted_at", "dnc_at", "dnc_note", "promoted_organization_id", "id", "user_id"],
)
async def test_a_lead_cannot_be_proposed_with_a_status_or_promotion_field(
    client: AsyncClient, agent: dict[str, str], field: str
) -> None:
    response = await submit(client, agent, "lead_candidate", "create", lead(**{field: "dnc"}))
    assert response.status_code == 422
    assert {e["type"] for e in response.json()["detail"]} == {"extra_forbidden"}
    assert locs(response) == {("payload", field)}


async def test_a_collection_date_of_tomorrow_is_accepted(
    client: AsyncClient, agent: dict[str, str]
) -> None:
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    response = await submit(client, agent, "lead_candidate", "create", lead(collected_on=tomorrow))
    assert response.status_code == 201, response.text


@pytest.mark.parametrize("action", ["update", "archive"])
async def test_a_lead_can_only_be_proposed_as_a_create(
    client: AsyncClient, alice: Account, agent: dict[str, str], action: str
) -> None:
    response = await submit(
        client,
        agent,
        "lead_candidate",
        action,
        {"city": "Graz"} if action == "update" else None,
        target_id=str(uuid.uuid4()),
    )
    assert response.status_code == 422
    assert "only be proposed as a create" in response.json()["detail"]


async def test_a_lead_is_stored_normalised_and_without_person_names(
    client: AsyncClient, agent: dict[str, str], session_factory: async_sessionmaker[AsyncSession]
) -> None:
    proposal_id = await staged(
        client,
        agent,
        "lead_candidate",
        "create",
        lead(
            firmenbuch_number="FN 299732 h",
            city=" ",
            source_url="https://wko.at/foo",
            entry_angle=(
                "Web agency in Graz. Geschäftsführer: Max Muster. Frau Erika Muster, info@foo.at"
            ),
        ),
    )
    async with session_factory() as session:
        stored = await session.get(AgentProposal, uuid.UUID(proposal_id))
        assert stored is not None
        payload = stored.proposed_payload
    assert payload["firmenbuch_number"] == "299732h"
    assert payload["city"] is None
    assert "Muster" not in payload["entry_angle"]
    assert "[name removed]" in payload["entry_angle"]
    assert "info@foo.at" in payload["entry_angle"]


async def test_approving_a_lead_creates_a_checked_candidate_under_the_reserved_id(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    submitted = await submit(
        client, agent, "lead_candidate", "create", lead(city="Graz", score=7, verdict="warm")
    )
    entity_id = submitted.json()["entity_id"]
    assert await count(session_factory, LeadCandidate) == 0
    response = await client.post(f"{INBOX}{submitted.json()['id']}/approve", headers=alice.headers)
    assert response.status_code == 200, response.text
    assert response.json()["target_id"] == entity_id
    created = (await client.get(f"/leads/{entity_id}", headers=alice.headers)).json()
    assert created["status"] == "checked"
    assert created["source"] == "WKO Firmen A-Z"
    assert created["collected_on"] == "2026-12-01"
    assert (created["city"], created["score"], created["verdict"]) == ("Graz", 7, "warm")
    assert created["promoted_organization_id"] is None


async def test_an_edited_lead_is_applied_and_the_original_kept(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    proposal_id = await staged(client, agent, "lead_candidate", "create", lead(city="Gratz"))
    response = await client.post(
        f"{INBOX}{proposal_id}/approve",
        json={"payload": lead(city="Graz", company_name="Foo Web GmbH")},
        headers=alice.headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["proposed_payload"]["city"] == "Gratz"
    assert body["applied_payload"]["city"] == "Graz"
    created = (await client.get(f"/leads/{body['target_id']}", headers=alice.headers)).json()
    assert (created["company_name"], created["city"]) == ("Foo Web GmbH", "Graz")


async def test_the_inbox_lists_a_pending_lead_proposal(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    await staged(client, agent, "lead_candidate", "create", lead())
    inbox = await client.get(f"{INBOX}?status=pending", headers=alice.headers)
    assert inbox.status_code == 200, inbox.text
    assert inbox.json()["items"][0]["entity_type"] == "lead_candidate"


LEAD_REFUSALS = [
    pytest.param("block", lead(company_name="FOO  gmbh."), "block list", id="blocked-spelling"),
    pytest.param(
        "dnc-candidate",
        lead(postal_code="8010", firmenbuch_number="111111a"),
        "do not contact",
        id="dnc-candidate-other-postcode-and-number",
    ),
    pytest.param(
        "dnc-domain",
        lead(company_name="Totally Different", domain="https://www.foo.at/"),
        "do not contact",
        id="dnc-candidate-same-domain",
    ),
    pytest.param("by-fn", lead(firmenbuch_number="FN 299732 h"), "Already a lead", id="by-fn"),
    pytest.param(
        "by-name", lead(company_name="foo gmbh", postal_code="8010"), "Already a lead", id="by-name"
    ),
    pytest.param("dnc-org", lead(), "do not contact", id="dnc-organization"),
    pytest.param("org", lead(), "Already an organization", id="organization"),
    pytest.param(
        "org-by-fn",
        lead(company_name="Totally Different", firmenbuch_number="FN 299732 h"),
        "Already an organization",
        id="organization-by-firmenbuch",
    ),
    pytest.param("pending", lead(company_name="FOO"), "Already proposed", id="pending-proposal"),
]


@pytest.mark.parametrize(("setup", "payload", "reason"), LEAD_REFUSALS)
async def test_a_refused_company_is_409_and_stores_no_proposal(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    setup: str,
    payload: dict[str, Any],
    reason: str,
) -> None:
    known = {"company_name": "Foo GmbH", "postal_code": "8010"}
    match setup:
        case "block":
            await make_block(session_factory, alice, "Foo GmbH")
        case "dnc-candidate":
            await make_lead(session_factory, alice, status="dnc", **known)
        case "dnc-domain":
            await make_lead(
                session_factory, alice, status="dnc", company_name="Foo", domain="foo.at"
            )
        case "by-fn":
            await make_lead(
                session_factory, alice, company_name="Other", firmenbuch_number="299732h"
            )
        case "by-name":
            await make_lead(session_factory, alice, **known)
        case "dnc-org":
            await make_organization(session_factory, alice, name="Foo", do_not_contact=True)
        case "org":
            await make_organization(session_factory, alice, name="Foo GmbH")
        case "org-by-fn":
            await make_organization(
                session_factory, alice, name="Foo", notes="Source: x | Firmenbuch: FN 299732 h"
            )
        case "pending":
            await staged(client, agent, "lead_candidate", "create", lead())
    before = await count(session_factory, AgentProposal)
    response = await submit(client, agent, "lead_candidate", "create", payload)
    assert response.status_code == 409, response.text
    assert reason in response.json()["detail"]
    assert await count(session_factory, AgentProposal) == before


async def test_pending_lead_proposals_are_capped_per_user(
    client: AsyncClient,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.proposals.MAX_PENDING_LEAD_PROPOSALS", 1)
    await staged(client, agent, "lead_candidate", "create", lead(company_name="Alpha GmbH"))
    response = await submit(
        client, agent, "lead_candidate", "create", lead(company_name="Beta GmbH")
    )
    assert response.status_code == 429, response.text
    assert await count(session_factory, AgentProposal) == 1


@pytest.mark.parametrize(
    ("known", "payload"),
    [
        pytest.param(
            {"postal_code": "8010"}, lead(postal_code="1010"), id="same-name-other-postcode"
        ),
        pytest.param(
            {"firmenbuch_number": "111111a"},
            lead(firmenbuch_number="222222b"),
            id="same-name-other-number",
        ),
    ],
)
async def test_the_same_name_with_a_different_postcode_or_number_is_another_company(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    known: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    await make_lead(session_factory, alice, company_name="Foo GmbH", **known)
    response = await submit(client, agent, "lead_candidate", "create", payload)
    assert response.status_code == 201, response.text


async def test_another_users_leads_blocks_and_proposals_do_not_count(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    bob_agent = await propose_token(client, bob)
    await staged(client, bob_agent, "lead_candidate", "create", lead())
    await make_lead(session_factory, bob, company_name="Foo GmbH", status="dnc")
    await make_block(session_factory, bob, "Foo GmbH")
    await make_organization(session_factory, bob, name="Foo GmbH", do_not_contact=True)
    response = await submit(client, agent, "lead_candidate", "create", lead())
    assert response.status_code == 201, response.text
    approved = await client.post(f"{INBOX}{response.json()['id']}/approve", headers=alice.headers)
    assert approved.status_code == 200, approved.text


async def test_a_rejected_lead_proposal_may_be_proposed_again(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    proposal_id = await staged(client, agent, "lead_candidate", "create", lead())
    await client.post(f"{INBOX}{proposal_id}/reject", headers=alice.headers)
    assert (await submit(client, agent, "lead_candidate", "create", lead())).status_code == 201


@pytest.mark.parametrize("later", ["block", "duplicate", "organization"])
async def test_a_company_that_became_refused_after_submission_is_409_on_approval(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    later: str,
) -> None:
    proposal_id = await staged(client, agent, "lead_candidate", "create", lead())
    match later:
        case "block":
            await make_block(session_factory, alice, "Foo GmbH")
        case "duplicate":
            await make_lead(session_factory, alice, company_name="Foo GmbH")
        case "organization":
            await make_organization(session_factory, alice, name="Foo GmbH")
    before = await count(session_factory, LeadCandidate)
    response = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert response.status_code == 409, response.text
    assert await count(session_factory, LeadCandidate) == before
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 1}


async def test_an_edit_that_renames_a_lead_to_a_blocked_company_is_409(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await make_block(session_factory, alice, "Blocked AG")
    proposal_id = await staged(client, agent, "lead_candidate", "create", lead())
    response = await client.post(
        f"{INBOX}{proposal_id}/approve",
        json={"payload": lead(company_name="Blocked AG")},
        headers=alice.headers,
    )
    assert response.status_code == 409
    assert await count(session_factory, LeadCandidate) == 0


async def test_two_simultaneous_submissions_of_one_company_give_one_proposal(
    client: AsyncClient, agent: dict[str, str], session_factory: async_sessionmaker[AsyncSession]
) -> None:
    responses = await asyncio.gather(
        submit(client, agent, "lead_candidate", "create", lead()),
        submit(client, agent, "lead_candidate", "create", lead()),
    )
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert await count(session_factory, AgentProposal) == 1


async def test_blocking_a_company_erases_its_pending_lead_proposal(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    mine = await staged(client, agent, "lead_candidate", "create", lead())
    other = await staged(client, agent, "lead_candidate", "create", lead(company_name="Bar GmbH"))
    response = await client.post(
        "/leads/blocks", json={"company_name": "foo gmbh"}, headers=alice.headers
    )
    assert response.status_code == 201, response.text
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 1}
    async with session_factory() as session:
        assert await session.get(AgentProposal, uuid.UUID(mine)) is None
    pending = (await client.get(f"{INBOX}?status=pending", headers=alice.headers)).json()["items"]
    assert [item["id"] for item in pending] == [other]


async def test_blocking_a_company_erases_its_approved_lead_proposal(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    proposal_id = await staged(client, agent, "lead_candidate", "create", lead())
    approve = await client.post(f"{INBOX}{proposal_id}/approve", json={}, headers=alice.headers)
    assert approve.status_code == 200, approve.text
    response = await client.post(
        "/leads/blocks", json={"company_name": "Foo GmbH"}, headers=alice.headers
    )
    assert response.status_code == 201, response.text
    assert await count(session_factory, AgentProposal) == 0
    assert await count(session_factory, LeadCandidate) == 0


async def test_a_lead_proposal_reason_is_stored_without_person_names(
    client: AsyncClient, agent: dict[str, str], session_factory: async_sessionmaker[AsyncSession]
) -> None:
    proposal_id = await staged(
        client,
        agent,
        "lead_candidate",
        "create",
        lead(),
        reason="Geschäftsführer: Max Muster, max.muster@foo.at",
    )
    async with session_factory() as session:
        stored = await session.get(AgentProposal, uuid.UUID(proposal_id))
        assert stored is not None
    assert "Muster" not in stored.reason.replace("max.muster@foo.at", "")
    assert "[name removed]" in stored.reason


async def test_a_token_proposal_is_from_an_agent(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    await staged(client, agent, "contact", "create", {"name": "Maria"})

    (item,) = (await client.get(INBOX, headers=alice.headers)).json()["items"]

    assert item["source"] == "agent"


# ---- sequence enrollments (#548) ----


async def _sequence_template(client: AsyncClient, account: Account) -> str:
    created = await create_resource(
        client,
        account,
        "/sequences/templates",
        {
            "name": "Letters",
            "steps": [
                {
                    "offset_days": 0,
                    "channel": "letter",
                    "title": "Send letter to {contact}",
                    "note": None,
                    "only_if_previous_done": False,
                }
            ],
        },
    )
    return str(created["id"])


async def test_approving_a_sequence_enrollment_starts_the_sequence(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    template_id = await _sequence_template(client, alice)
    deal = await create_resource(client, alice, "/deals/", {"title": "Rollout", "stage": "draft"})
    proposal_id = await staged(
        client,
        agent,
        "sequence_enrollment",
        "create",
        {"sequence_template_id": template_id, "deal_id": deal["id"]},
    )
    pending = await client.get(f"{INBOX}?status=pending", headers=alice.headers)
    assert pending.status_code == 200
    # Nothing starts before approval.
    none_yet = await client.get(
        "/sequences/enrollments", params={"deal_id": deal["id"]}, headers=alice.headers
    )
    assert none_yet.json()["total"] == 0

    approved = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)

    assert approved.status_code == 200, approved.text
    started = await client.get(
        "/sequences/enrollments", params={"deal_id": deal["id"]}, headers=alice.headers
    )
    [enrollment] = started.json()["items"]
    assert enrollment["id"] == approved.json()["target_id"]
    assert enrollment["template_name"] == "Letters"
    assert enrollment["current_position"] == 1


async def test_a_sequence_enrollment_can_only_be_proposed_as_a_create(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    for action in ("update", "archive"):
        response = await submit(
            client,
            agent,
            "sequence_enrollment",
            action,
            {} if action == "archive" else {"deal_id": str(uuid.uuid4())},
            target_id=str(uuid.uuid4()),
        )
        assert response.status_code == 422, response.text


async def test_a_foreign_template_or_deal_in_an_enrollment_is_404(
    client: AsyncClient, alice: Account, bob: Account, agent: dict[str, str]
) -> None:
    mine = await _sequence_template(client, alice)
    theirs = await _sequence_template(client, bob)
    my_deal = await create_resource(client, alice, "/deals/", {"title": "Mine", "stage": "draft"})
    their_deal = await create_resource(
        client, bob, "/deals/", {"title": "Theirs", "stage": "draft"}
    )

    for template_id, deal_id in ((theirs, my_deal["id"]), (mine, their_deal["id"])):
        response = await submit(
            client,
            agent,
            "sequence_enrollment",
            "create",
            {"sequence_template_id": template_id, "deal_id": deal_id},
        )
        assert response.status_code == 404, response.text


async def test_an_enrollment_that_could_never_start_is_refused_at_submission(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    template_id = await _sequence_template(client, alice)
    qualified = await create_resource(
        client, alice, "/deals/", {"title": "Running", "stage": "qualified"}
    )

    response = await submit(
        client,
        agent,
        "sequence_enrollment",
        "create",
        {"sequence_template_id": template_id, "deal_id": qualified["id"]},
    )

    assert response.status_code == 409, response.text


async def test_an_enrollment_can_follow_a_pending_deal_proposal(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    template_id = await _sequence_template(client, alice)
    _, deal_entity = await reserve(client, agent, "deal", {"title": "Rollout"})
    enrollment_proposal = await staged(
        client,
        agent,
        "sequence_enrollment",
        "create",
        {"sequence_template_id": template_id, "deal_id": deal_entity},
    )

    approved = await client.post(f"{INBOX}{enrollment_proposal}/approve", headers=alice.headers)

    assert approved.status_code == 200, approved.text
    deal = await client.get(f"/deals/{deal_entity}", headers=alice.headers)
    assert deal.status_code == 200
    started = await client.get(
        "/sequences/enrollments", params={"deal_id": deal_entity}, headers=alice.headers
    )
    assert started.json()["total"] == 1


async def test_an_interaction_proposal_can_start_a_sequence_and_a_foreign_template_is_404(
    client: AsyncClient, alice: Account, bob: Account, agent: dict[str, str]
) -> None:
    template_id = await _sequence_template(client, alice)
    foreign = await _sequence_template(client, bob)
    deal = await create_resource(client, alice, "/deals/", {"title": "Rollout", "stage": "draft"})
    payload = {
        "subject": "Letter out",
        "kind": "letter",
        "occurred_at": "2026-11-10T10:00:00Z",
        "done": True,
        "deal_ids": [deal["id"]],
    }

    refused = await submit(
        client, agent, "interaction", "create", {**payload, "sequence_template_id": foreign}
    )
    assert refused.status_code == 404

    proposal_id = await staged(
        client, agent, "interaction", "create", {**payload, "sequence_template_id": template_id}
    )
    approved = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)
    assert approved.status_code == 200, approved.text
    started = await client.get(
        "/sequences/enrollments", params={"deal_id": deal["id"]}, headers=alice.headers
    )
    assert started.json()["items"][0]["steps"][0]["status"] == "done"


async def test_an_approved_inbound_interaction_stops_the_sequence(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    template_id = await _sequence_template(client, alice)
    deal = await create_resource(client, alice, "/deals/", {"title": "Rollout", "stage": "draft"})
    started = await client.post(
        "/sequences/enrollments",
        json={"sequence_template_id": template_id, "deal_id": deal["id"]},
        headers=alice.headers,
    )
    assert started.status_code == 201
    proposal_id = await staged(
        client,
        agent,
        "interaction",
        "create",
        {
            "subject": "They wrote back",
            "kind": "email",
            "direction": "inbound",
            "occurred_at": (datetime.now(UTC) + timedelta(seconds=5)).isoformat(),
            "done": True,
            "deal_ids": [deal["id"]],
        },
    )

    approved = await client.post(f"{INBOX}{proposal_id}/approve", headers=alice.headers)

    assert approved.status_code == 200, approved.text
    ended = await client.get(
        "/sequences/enrollments", params={"deal_id": deal["id"]}, headers=alice.headers
    )
    assert ended.json()["items"][0]["status"] == "replied"


# --- Profiles & listings (#686) ----------------------------------------------


async def review_tasks(session_factory: async_sessionmaker[AsyncSession]) -> list[Task]:
    async with session_factory() as session:
        return list(await session.scalars(select(Task).where(Task.profile_id.is_not(None))))


async def approve(client: AsyncClient, account: Account, proposal_id: str) -> Any:
    return await client.post(f"{INBOX}{proposal_id}/approve", headers=account.headers)


async def test_approving_a_profile_files_it_and_starts_the_review_series(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact_id = await contact(client, alice)
    proposal_id, entity_id = await reserve(
        client,
        agent,
        "profile",
        {
            "name": "freelancermap",
            "type": "job_board",
            "contact_id": contact_id,
            "recurrence_interval": 2,
            "last_reviewed_on": "2026-03-15",
        },
    )
    assert await count(session_factory, Profile) == 0
    assert await count(session_factory, Task) == 0

    response = await approve(client, alice, proposal_id)

    assert response.status_code == 200, response.text
    assert response.json()["target_id"] == entity_id
    profile = (await client.get(f"/profiles/{entity_id}", headers=alice.headers)).json()
    assert (profile["name"], profile["type"]) == ("freelancermap", "job_board")
    [task] = await review_tasks(session_factory)
    assert task.title == "Review profile: freelancermap"
    assert task.tags == ["profile-review"]
    assert (task.recurrence_rule, task.recurrence_interval) == ("monthly", 2)
    assert str(task.profile_id) == entity_id
    assert str(task.contact_id) == contact_id
    assert task.due_date == datetime(2026, 5, 15, 9, 0, tzinfo=UTC)


async def test_rejecting_a_profile_create_leaves_nothing(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    proposal_id = await staged(client, agent, "profile", "create", {"name": "GULP"})
    response = await client.post(f"{INBOX}{proposal_id}/reject", headers=alice.headers)
    assert response.status_code == 200
    assert await count(session_factory, Profile) == 0
    assert await count(session_factory, Task) == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("type", "marketplace"),
        ("status", "active"),
        ("day_rate", "-1"),
        ("currency", "euro"),
        ("recurrence_interval", 0),
        ("password", "hunter2"),
        ("last_reviewed_on", "9999-12-31"),
        ("last_reviewed_on", "0001-01-01"),
    ],
)
async def test_an_invalid_profile_payload_is_refused_and_not_stored(
    client: AsyncClient,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    field: str,
    value: Any,
) -> None:
    response = await submit(client, agent, "profile", "create", {"name": "GULP", field: value})
    assert response.status_code == 422, response.text
    assert [e["loc"] for e in response.json()["detail"]] == [["payload", field]]
    assert await count(session_factory, AgentProposal) == 0


async def test_a_profile_update_changes_only_what_it_names_and_renames_the_review(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    profile = await create_resource(
        client, alice, "/profiles/", {"name": "GULP", "day_rate": "850", "login": "me"}
    )
    proposal_id = await staged(
        client, agent, "profile", "update", {"name": "GULP by Randstad"}, profile["id"]
    )

    assert (await approve(client, alice, proposal_id)).status_code == 200

    after = (await client.get(f"/profiles/{profile['id']}", headers=alice.headers)).json()
    assert after["name"] == "GULP by Randstad"
    assert (after["day_rate"], after["login"]) == (profile["day_rate"], "me")
    [task] = await review_tasks(session_factory)
    assert task.title == "Review profile: GULP by Randstad"


@pytest.mark.parametrize(
    "field",
    ["name", "type", "status", "currency", "recurrence_rule", "recurrence_interval"],
)
async def test_a_profile_update_cannot_null_a_required_field(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    field: str,
) -> None:
    profile = await create_resource(client, alice, "/profiles/", {"name": "GULP"})
    response = await submit(client, agent, "profile", "update", {field: None}, profile["id"])
    assert response.status_code == 422, response.text
    assert await count(session_factory, AgentProposal) == 0


@pytest.mark.parametrize("day", ["9999-12-31", "0001-01-01"])
async def test_a_profile_update_cannot_set_an_out_of_range_review_date(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    day: str,
) -> None:
    profile = await create_resource(client, alice, "/profiles/", {"name": "GULP"})
    response = await submit(
        client, agent, "profile", "update", {"last_reviewed_on": day}, profile["id"]
    )
    assert response.status_code == 422, response.text
    assert [e["loc"] for e in response.json()["detail"]] == [["payload", "last_reviewed_on"]]
    assert await count(session_factory, AgentProposal) == 0


async def test_a_stale_profile_version_is_409_and_stays_pending(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    profile = await create_resource(client, alice, "/profiles/", {"name": "GULP"})
    proposal_id = await staged(
        client, agent, "profile", "update", {"status": "paused"}, profile["id"]
    )
    path = f"/profiles/{profile['id']}"
    await client.patch(path, json={"notes": "changed"}, headers=alice.headers)

    response = await client.post(
        f"{INBOX}{proposal_id}/approve",
        json={"version": profile["version"]},
        headers=alice.headers,
    )

    assert response.status_code == 409, response.text
    assert (await status_of(session_factory, proposal_id)).status == "pending"


async def test_archiving_a_profile_leaves_its_review_task_open(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    profile = await create_resource(client, alice, "/profiles/", {"name": "GULP"})
    proposal_id = await staged(client, agent, "profile", "archive", target_id=profile["id"])

    assert (await approve(client, alice, proposal_id)).status_code == 200

    after = (await client.get(f"/profiles/{profile['id']}", headers=alice.headers)).json()
    assert after["archived_at"] is not None
    [task] = await review_tasks(session_factory)
    assert task.done is False
    assert task.archived_at is None


async def test_approving_a_profile_approves_its_pending_company_and_contact(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    org = await reserve(client, agent, "organization", {"name": "Randstad"})
    person = await reserve(client, agent, "contact", {"name": "Maria", "organization_id": org[1]})
    listing = await reserve(
        client,
        agent,
        "profile",
        {"name": "GULP", "organization_id": org[1], "contact_id": person[1]},
    )

    response = await approve(client, alice, listing[0])

    assert response.status_code == 200, response.text
    assert (await client.get(f"{INBOX}count", headers=alice.headers)).json() == {"pending": 0}
    profile = (await client.get(f"/profiles/{listing[1]}", headers=alice.headers)).json()
    assert (profile["organization_id"], profile["contact_id"]) == (org[1], person[1])


async def test_rejecting_the_company_invalidates_the_profile(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    org = await reserve(client, agent, "organization", {"name": "Randstad"})
    listing = await reserve(client, agent, "profile", {"name": "GULP", "organization_id": org[1]})

    await client.post(f"{INBOX}{org[0]}/reject", headers=alice.headers)

    assert (await status_of(session_factory, listing[0])).status == "invalid"


async def test_a_profile_proposal_cannot_touch_another_users_records(
    client: AsyncClient, bob: Account, agent: dict[str, str]
) -> None:
    org_id = await organization(client, bob)
    contact_id = await contact(client, bob)
    profile = await create_resource(client, bob, "/profiles/", {"name": "GULP"})
    for payload in ({"organization_id": org_id}, {"contact_id": contact_id}):
        response = await submit(client, agent, "profile", "create", {"name": "X", **payload})
        assert response.status_code == 404
    update = await submit(client, agent, "profile", "update", {"name": "X"}, profile["id"])
    assert update.status_code == 404


async def test_an_edited_profile_is_applied_and_stored(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    proposal_id, entity_id = await reserve(client, agent, "profile", {"name": "GLUP"})

    response = await client.post(
        f"{INBOX}{proposal_id}/approve",
        json={"payload": {"name": "GULP", "type": "job_board"}},
        headers=alice.headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["applied_payload"] == {"name": "GULP", "type": "job_board"}
    profile = (await client.get(f"/profiles/{entity_id}", headers=alice.headers)).json()
    assert (profile["name"], profile["type"]) == ("GULP", "job_board")


# --- Projects (#703) ---------------------------------------------------------

PROJECT = {"name": "Lumios beta", "start_date": "2026-12-01"}
CALL = {"subject": "Kickoff", "occurred_at": "2026-11-10T10:00:00Z", "kind": "meeting"}


async def project(client: AsyncClient, account: Account, **fields: Any) -> dict[str, Any]:
    return await create_resource(client, account, "/projects/", {**PROJECT, **fields})


async def get(client: AsyncClient, account: Account, path: str) -> dict[str, Any]:
    response = await client.get(path, headers=account.headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_approving_a_project_create_uses_the_reserved_id(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact_id = await contact(client, alice)
    task = await create_resource(client, alice, "/tasks/", {"title": "Draft"})
    proposal_id, entity_id = await reserve(
        client,
        agent,
        "project",
        {**PROJECT, "contact_ids": [contact_id], "task_ids": [task["id"]]},
    )
    assert await count(session_factory, Project) == 0

    response = await approve(client, alice, proposal_id)

    assert response.status_code == 200, response.text
    assert response.json()["target_id"] == entity_id
    created = await get(client, alice, f"/projects/{entity_id}")
    assert (created["name"], created["start_date"]) == ("Lumios beta", "2026-12-01")
    assert (created["contact_ids"], created["task_ids"]) == ([contact_id], [task["id"]])
    assert (await get(client, alice, f"/tasks/{task['id']}"))["project_ids"] == [entity_id]


async def test_a_project_update_changes_only_what_it_names_and_writes_history(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    contact_id = await contact(client, alice)
    before = await project(client, alice, description="Old", contact_ids=[contact_id])
    proposal_id = await staged(
        client, agent, "project", "update", {"end_date": "2027-01-31"}, before["id"]
    )

    assert (await approve(client, alice, proposal_id)).status_code == 200

    after = await get(client, alice, f"/projects/{before['id']}")
    assert after["end_date"] == "2027-01-31"
    assert (after["name"], after["description"]) == ("Lumios beta", "Old")
    assert after["contact_ids"] == [contact_id]
    async with session_factory() as session:
        [event] = await session.scalars(
            select(AuditEvent).where(AuditEvent.entity_id == uuid.UUID(before["id"]))
        )
        assert set(event.changes) == {"end_date"}


async def test_approving_a_project_archive_leaves_linked_records_alone(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    task = await create_resource(client, alice, "/tasks/", {"title": "Draft"})
    target = await project(client, alice, task_ids=[task["id"]])
    proposal_id = await staged(client, agent, "project", "archive", target_id=target["id"])

    assert (await approve(client, alice, proposal_id)).status_code == 200

    assert (await get(client, alice, f"/projects/{target['id']}"))["archived_at"] is not None
    kept = await get(client, alice, f"/tasks/{task['id']}")
    assert kept["archived_at"] is None
    assert kept["project_ids"] == [target["id"]]


async def test_rejecting_a_project_create_leaves_nothing(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    proposal_id = await staged(client, agent, "project", "create", PROJECT)
    response = await client.post(f"{INBOX}{proposal_id}/reject", headers=alice.headers)
    assert response.status_code == 200
    assert await count(session_factory, Project) == 0


@pytest.mark.parametrize("field", ["name", "start_date"])
async def test_a_project_update_cannot_null_a_required_field(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
    field: str,
) -> None:
    target = await project(client, alice)
    response = await submit(client, agent, "project", "update", {field: None}, target["id"])
    assert response.status_code == 422, response.text
    assert await count(session_factory, AgentProposal) == 0


async def test_a_stale_project_version_is_409_and_stays_pending(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    target = await project(client, alice)
    proposal_id = await staged(client, agent, "project", "update", {"name": "New"}, target["id"])
    path = f"/projects/{target['id']}"
    await client.patch(path, json={"description": "changed"}, headers=alice.headers)

    response = await client.post(
        f"{INBOX}{proposal_id}/approve",
        json={"version": target["version"]},
        headers=alice.headers,
    )

    assert response.status_code == 409, response.text
    assert (await status_of(session_factory, proposal_id)).status == "pending"


async def test_an_edited_project_is_applied(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    proposal_id, entity_id = await reserve(client, agent, "project", PROJECT)
    edited = {"name": "Lumios GA", "start_date": "2027-01-01"}

    response = await client.post(
        f"{INBOX}{proposal_id}/approve", json={"payload": edited}, headers=alice.headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["applied_payload"] == edited
    assert (await get(client, alice, f"/projects/{entity_id}"))["name"] == "Lumios GA"


async def test_project_proposals_cannot_touch_another_users_records(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    theirs = await project(client, bob)
    task = await create_resource(client, bob, "/tasks/", {"title": "Bob's"})
    contact_id = await contact(client, bob)
    deal = await create_resource(client, bob, "/deals/", {"title": "Bob's deal"})
    async with session_factory() as session:
        document = Document(
            user_id=bob.id,
            title="Bob's NDA",
            format="txt",
            size=6,
            storage_key="documents/nda",
        )
        session.add(document)
        await session.commit()
        document_id = str(document.id)

    payloads: list[tuple[str, dict[str, Any]]] = [
        ("task", {"title": "X", "project_ids": [theirs["id"]]}),
        ("interaction", {**CALL, "project_ids": [theirs["id"]]}),
        ("project", {**PROJECT, "task_ids": [task["id"]]}),
        ("project", {**PROJECT, "contact_ids": [contact_id]}),
        ("project", {**PROJECT, "deal_id": deal["id"]}),
        ("project", {**PROJECT, "document_ids": [document_id]}),
    ]
    for entity_type, payload in payloads:
        response = await submit(client, agent, entity_type, "create", payload)
        assert response.status_code == 404, payload
    update = await submit(client, agent, "project", "update", {"name": "X"}, theirs["id"])
    assert update.status_code == 404
    assert await count(session_factory, AgentProposal) == 0


@pytest.mark.parametrize("first", ["project", "task"])
async def test_a_task_on_a_pending_project_is_linked_in_either_order(
    client: AsyncClient, alice: Account, agent: dict[str, str], first: str
) -> None:
    parent = await reserve(client, agent, "project", PROJECT)
    child = await reserve(client, agent, "task", {"title": "Ship", "project_ids": [parent[1]]})

    order = [parent, child] if first == "project" else [child]
    for proposal_id, _entity_id in order:
        response = await approve(client, alice, proposal_id)
        assert response.status_code == 200, response.text

    assert (await get(client, alice, f"/projects/{parent[1]}"))["task_ids"] == [child[1]]
    assert (await get(client, alice, f"/tasks/{child[1]}"))["project_ids"] == [parent[1]]
    assert (await get(client, alice, f"{INBOX}count")) == {"pending": 0}


async def test_an_interaction_on_a_pending_project_is_linked(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    parent = await reserve(client, agent, "project", PROJECT)
    child = await reserve(client, agent, "interaction", {**CALL, "project_ids": [parent[1]]})

    response = await approve(client, alice, child[0])

    assert response.status_code == 200, response.text
    call = await get(client, alice, f"/interactions/{child[1]}")
    assert call["project_ids"] == [parent[1]]


async def test_a_project_on_a_pending_deal_approves_the_deal_first(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    deal = await reserve(client, agent, "deal", {"title": "Rollout"})
    child = await reserve(client, agent, "project", {**PROJECT, "deal_id": deal[1]})
    listed = await get(client, alice, INBOX)
    assert listed["labels"][deal[1]] == "Rollout (pending)"

    response = await approve(client, alice, child[0])

    assert response.status_code == 200, response.text
    assert (await get(client, alice, f"/projects/{child[1]}"))["deal_id"] == deal[1]


async def test_rejecting_a_project_invalidates_what_was_built_on_it(
    client: AsyncClient,
    alice: Account,
    agent: dict[str, str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    parent = await reserve(client, agent, "project", PROJECT)
    task = await reserve(client, agent, "task", {"title": "Ship", "project_ids": [parent[1]]})
    call = await reserve(client, agent, "interaction", {**CALL, "project_ids": [parent[1]]})

    await client.post(f"{INBOX}{parent[0]}/reject", headers=alice.headers)

    for proposal_id, _entity_id in (task, call):
        row = await status_of(session_factory, proposal_id)
        assert row.status == "invalid"
        assert row.rejection_reason == "Depends on a rejected proposal"


async def test_a_project_cannot_name_a_pending_task(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    contact_id = await contact(client, alice)
    task = await reserve(client, agent, "task", {"title": "Ship", "contact_id": contact_id})
    response = await submit(client, agent, "project", "create", {**PROJECT, "task_ids": [task[1]]})
    assert response.status_code == 404, response.text


async def test_a_task_update_shows_its_present_projects_by_name(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    old = await project(client, alice)
    new = await project(client, alice, name="Bike app")
    task = await create_resource(
        client, alice, "/tasks/", {"title": "Ship", "project_ids": [old["id"]]}
    )
    proposal_id = await staged(
        client, agent, "task", "update", {"project_ids": [new["id"]]}, task["id"]
    )

    listed = await get(client, alice, INBOX)
    [item] = listed["items"]
    assert item["current"]["project_ids"] == [old["id"]]
    assert listed["labels"][old["id"]] == "Lumios beta"
    assert listed["labels"][new["id"]] == "Bike app"

    assert (await approve(client, alice, proposal_id)).status_code == 200
    assert (await get(client, alice, f"/tasks/{task['id']}"))["project_ids"] == [new["id"]]


async def test_a_task_on_a_project_can_be_linked_to_a_pending_interaction_on_it(
    client: AsyncClient, alice: Account, agent: dict[str, str]
) -> None:
    """The dry run loads the task through the project before updating it."""
    target = await project(client, alice)
    task = await create_resource(
        client, alice, "/tasks/", {"title": "Ship", "project_ids": [target["id"]]}
    )
    call = await reserve(client, agent, "interaction", {**CALL, "project_ids": [target["id"]]})
    proposal_id = await staged(
        client, agent, "task", "update", {"interaction_id": call[1]}, task["id"]
    )

    response = await approve(client, alice, proposal_id)

    assert response.status_code == 200, response.text
    after = await get(client, alice, f"/tasks/{task['id']}")
    assert (after["interaction_id"], after["project_ids"]) == (call[1], [target["id"]])
