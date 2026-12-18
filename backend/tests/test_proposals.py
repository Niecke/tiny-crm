"""Agent proposals (#321): staged by a token, decided by the signed-in operator.

The point of the feature is what does *not* happen: nothing reaches the CRM
until approval, and a change that fails on approval leaves everything as it
was. So most tests check the other tables as well as the proposal.
"""

import uuid
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.audit import AuditEvent
from app.models import Contact, Deal, DealStageEvent, Organization, Task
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
        ("task", {"title": "Follow up", "contact_id": None}, "contact_id, deal_id, interaction_id"),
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
