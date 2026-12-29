"""Outreach retention (#596): the review list, what an approval erases and masks,
and who may approve."""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from httpx2 import AsyncClient, Response
from procrastinate.exceptions import ProcrastinateException
from procrastinate.testing import InMemoryConnector
from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import DBAPIError

from app import retention
from app.auth.users import User
from app.briefing import Briefing, DayWindow, briefing_mail, gather_briefing, render_slack
from app.jobs import jobs_app
from app.leads import company_key, is_blocked
from app.models import (
    AgentProposal,
    AuditEvent,
    Contact,
    Deal,
    DealStageEvent,
    Document,
    GoogleContactLink,
    GooglePendingDelete,
    Interaction,
    LeadBlock,
    LeadCandidate,
    Letter,
    Note,
    Organization,
    PaperlessHandover,
    Project,
    ResearchRun,
    RetentionMark,
    Task,
)
from app.models.document import document_contacts
from app.routers import retention as retention_router
from app.storage import StorageEraseError
from tests.conftest import Account
from tests.retention_data import (
    OLD,
    Sessions,
    add,
    contact,
    count,
    deal,
    document,
    interaction,
    organization,
    seed_acme,
)

RunJobs = Callable[[], Awaitable[None]]


class Store:
    """The object store's erase: records the keys, and refuses those in `broken`."""

    def __init__(self) -> None:
        self.erased: list[str] = []
        self.broken: set[str] = set()

    async def delete(self, key: str) -> None:
        if key in self.broken:
            raise StorageEraseError(f"Could not erase '{key}'")
        self.erased.append(key)


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    fake = Store()
    monkeypatch.setattr(retention, "delete_object_all_versions", fake.delete)
    return fake


async def _nightly(run_jobs: RunJobs, slot: int = 0) -> None:
    await jobs_app.configure_task("purge_lead_data").defer_async(timestamp=slot)
    await run_jobs()


async def _entries(client: AsyncClient, account: Account) -> list[dict[str, Any]]:
    response = await client.get("/retention/", headers=account.headers)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


async def _pending(client: AsyncClient, account: Account) -> int:
    response = await client.get("/retention/count", headers=account.headers)
    pending: int = response.json()["pending"]
    return pending


async def _approve(client: AsyncClient, account: Account, mark_id: str) -> Response:
    return await client.post(f"/retention/{mark_id}/approve", headers=account.headers)


async def _due_contact(sessions: Sessions, account: Account, name: str = "Maria Muster") -> UUID:
    async with sessions() as session:
        person = await contact(session, account, name, source="outbound")
        await session.commit()
        return person.id


def _failed_jobs(queue: InMemoryConnector) -> list[str]:
    return [j["task_name"] for j in queue.jobs.values() if j["status"] == "failed"]


async def test_the_list_says_what_an_approval_removes(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    acme = await seed_acme(session_factory, alice)
    await _nightly(run_jobs)

    [entry] = await _entries(client, alice)

    assert entry["kind"] == "organization"
    assert entry["record_id"] == str(acme.ids["organization"])
    assert entry["name"] == "Acme GmbH"
    assert entry["approved_at"] is None
    assert entry["counts"] == {
        "contacts": 1,
        "interactions": 1,
        "letters": 1,
        "documents": 1,
        "tasks": 1,
        "notes": 2,
        "lead_candidates": 1,
        "deals": 1,
    }
    assert await _pending(client, alice) == 1


async def test_approving_erases_the_party_and_masks_its_deal(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    run_jobs: RunJobs,
    store: Store,
    caplog: pytest.LogCaptureFixture,
) -> None:
    acme = await seed_acme(session_factory, alice)
    org_id, contact_id = acme.ids["organization"], acme.ids["contact"]
    async with session_factory() as session:
        for entity, key in (("contact", "contact"), ("deal", "deal"), ("document", "document")):
            await add(
                session,
                AuditEvent(
                    user_id=alice.id,
                    entity_type=entity,
                    entity_id=acme.ids[key],
                    action="update",
                    changes={"name": {"old": "Maria", "new": "Maria M."}},
                ),
            )
        await add(
            session,
            AgentProposal(
                user_id=alice.id,
                entity_type="contact",
                action="update",
                target_id=contact_id,
                proposed_payload={"name": "Maria"},
                reason="from a card",
            ),
        )
        await add(
            session,
            ResearchRun(
                user_id=alice.id, target_type="organization", target_id=org_id, focus="Acme"
            ),
        )
        before = await session.get_one(Deal, acme.ids["deal"])
        version = before.version
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    with caplog.at_level(logging.INFO):
        response = await _approve(client, alice, entry["id"])
        assert response.status_code == 202, response.text
        # Safe to repeat.
        assert (await _approve(client, alice, entry["id"])).status_code == 202
        await run_jobs()

    for model in (
        Organization,
        Contact,
        Interaction,
        Letter,
        Document,
        Task,
        Note,
        LeadCandidate,
        AuditEvent,
        AgentProposal,
        ResearchRun,
        RetentionMark,
    ):
        assert await count(session_factory, model) == 0, model.__name__
    assert store.erased == ["docs/offer", "docs/offer_preview"]
    async with session_factory() as session:
        masked = await session.get_one(Deal, acme.ids["deal"])
        assert masked.anonymized_at is not None
        assert masked.title == "Anonymized deal"
        assert (masked.notes, masked.contact_id, masked.organization_id) == (None, None, None)
        assert (masked.lost_reason, masked.revisit_at) == (None, None)
        assert (masked.fixed_value, masked.currency, masked.source) == (
            Decimal(1000),
            "EUR",
            "outbound",
        )
        assert (masked.stage, masked.probability) == ("lost", 0)
        assert masked.closed_at == masked.stage_changed_at == OLD
        assert masked.version == version + 1
        # No new event: the deal was not lost this quarter.
        [event] = await session.scalars(select(DealStageEvent))
        assert (event.to_stage, event.lost_reason) == ("lead", None)
    assert await _entries(client, alice) == []
    assert "Maria" not in caplog.text and "Acme" not in caplog.text

    deal_url = f"/deals/{acme.ids['deal']}"
    read = await client.get(deal_url, headers=alice.headers)
    assert read.json()["anonymized_at"] is not None
    patched = await client.patch(deal_url, json={"title": "back"}, headers=alice.headers)
    moved = await client.post(f"{deal_url}/stage", json={"stage": "lead"}, headers=alice.headers)
    assert (patched.status_code, moved.status_code) == (409, 409)
    assert patched.json()["detail"] == "Deal is anonymized"


async def test_approve_all_needs_the_number_the_operator_saw(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    await _due_contact(session_factory, alice, "one")
    await _due_contact(session_factory, alice, "two")
    await _nightly(run_jobs)

    wrong = await client.post("/retention/approve-all", json={"expected": 1}, headers=alice.headers)
    assert wrong.status_code == 409
    assert await _pending(client, alice) == 2

    right = await client.post("/retention/approve-all", json={"expected": 2}, headers=alice.headers)
    assert (right.status_code, right.json()) == (202, {"approved": 2})
    assert await _pending(client, alice) == 0
    await run_jobs()
    assert await count(session_factory, Contact) == 0


async def test_approving_one_leaves_the_others(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    await _due_contact(session_factory, alice, "one")
    other = await _due_contact(session_factory, alice, "two")
    await _nightly(run_jobs)
    entries = {e["name"]: e for e in await _entries(client, alice)}

    await _approve(client, alice, entries["one"]["id"])
    await run_jobs()

    async with session_factory() as session:
        assert list(await session.scalars(select(Contact.id))) == [other]


async def test_a_contact_logged_after_the_approval_stops_the_erase(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    contact_id = await _due_contact(session_factory, alice)
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)
    await _approve(client, alice, entry["id"])

    async with session_factory() as session:
        person = await session.get_one(Contact, contact_id)
        await interaction(session, alice, contacts=[person], occurred_at=datetime.now(UTC))
        await session.commit()

    # Gone from list and count at once, and a second approval is refused.
    assert await _entries(client, alice) == []
    assert await _pending(client, alice) == 0
    assert (await _approve(client, alice, entry["id"])).status_code == 409

    await run_jobs()
    assert await count(session_factory, Contact) == 1
    assert await count(session_factory, RetentionMark) == 0


async def test_shared_and_project_records_stay_without_the_erased_link(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs, store: Store
) -> None:
    async with session_factory() as session:
        gone = await contact(session, alice, "gone", source="outbound")
        other = await contact(session, alice, "other")
        call = await interaction(session, alice, contacts=[gone, other])
        paper = await document(session, alice, contacts=[gone, other])
        sale = await deal(session, alice, contact_id=gone.id)
        shared_deal = await deal(session, alice, "shared", contact_id=other.id, source=None)
        in_project = await document(session, alice, "docs/project", contacts=[gone])
        await add(
            session,
            Project(
                user_id=alice.id, name="p", start_date=date(2020, 1, 1), documents=[in_project]
            ),
        )
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)
    assert entry["counts"]["interactions"] == entry["counts"]["documents"] == 0

    await _approve(client, alice, entry["id"])
    await run_jobs()

    assert store.erased == []
    async with session_factory() as session:
        kept = await session.get_one(Interaction, call.id)
        assert [c.id for c in kept.contacts] == [other.id]
        assert [c.id for c in (await session.get_one(Document, paper.id)).contacts] == [other.id]
        assert (await session.get_one(Document, in_project.id)).contacts == []
        assert (await session.get_one(Deal, sale.id)).anonymized_at is not None
        assert (await session.get_one(Deal, shared_deal.id)).anonymized_at is None


async def test_project_tasks_and_tasks_of_two_parties_stay(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async with session_factory() as session:
        gone = await contact(session, alice, "gone", source="outbound")
        other = await contact(session, alice, "other")
        call = await interaction(session, alice, contacts=[other])
        in_project = await add(session, Task(user_id=alice.id, title="p", contact_id=gone.id))
        shared = await add(
            session,
            Task(user_id=alice.id, title="s", contact_id=gone.id, interaction_id=call.id),
        )
        await add(
            session,
            Project(user_id=alice.id, name="p", start_date=date(2020, 1, 1), tasks=[in_project]),
        )
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)
    assert entry["counts"]["tasks"] == 0

    await _approve(client, alice, entry["id"])
    await run_jobs()

    async with session_factory() as session:
        assert (await session.get_one(Task, in_project.id)).contact_id is None
        assert (await session.get_one(Task, shared.id)).contact_id is None


@pytest.mark.parametrize(
    ("status", "paperless_id", "copies"),
    [
        ("done", 7, 1),
        ("uploading", None, 1),
        ("processing", None, 1),
        ("queued", None, 0),
        ("failed", None, 0),
    ],
)
async def test_a_copy_in_paperless_is_counted(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    run_jobs: RunJobs,
    status: str,
    paperless_id: int | None,
    copies: int,
) -> None:
    acme = await seed_acme(session_factory, alice)
    async with session_factory() as session:
        await add(
            session,
            PaperlessHandover(
                document_id=acme.ids["document"],
                status=status,
                paperless_document_id=paperless_id,
            ),
        )
        await session.commit()
    await _nightly(run_jobs)

    [entry] = await _entries(client, alice)
    party: retention.Party = ("organization", acme.ids["organization"])
    async with session_factory() as session:
        plan = (await retention.plan_erasure(session, alice.id, [party]))[party]

    assert entry["paperless_copies"] == plan.paperless_copies == copies
    assert plan.paperless_ids == ([] if paperless_id is None else [paperless_id])


async def test_records_that_stay_are_taken_off_the_masked_deal(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async with session_factory() as session:
        gone = await contact(session, alice, "gone", source="outbound")
        other = await contact(session, alice, "other")
        sale = await deal(session, alice, contact_id=gone.id)
        call = await interaction(session, alice, contacts=[other], deals=[sale])
        paper = await document(session, alice, contacts=[other], deals=[sale])
        task = await add(
            session, Task(user_id=alice.id, title="t", contact_id=other.id, deal_id=sale.id)
        )
        note = await add(
            session, Note(user_id=alice.id, body="r", contact_id=other.id, deal_id=sale.id)
        )
        # Names the erased person and a company that stays: it stays too.
        firm = await add(session, Organization(user_id=alice.id, name="Stays GmbH"))
        shared_note = await add(
            session,
            Note(user_id=alice.id, body="s", organization_id=firm.id, contact_id=gone.id),
        )
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    await _approve(client, alice, entry["id"])
    await run_jobs()

    async with session_factory() as session:
        assert (await session.get_one(Deal, sale.id)).anonymized_at is not None
        kept_call = await session.get_one(Interaction, call.id)
        kept_paper = await session.get_one(Document, paper.id)
        assert kept_call.deals == []
        assert kept_paper.deals == []
        assert (kept_call.version, kept_paper.version) == (call.version + 1, paper.version + 1)
        assert (await session.get_one(Task, task.id)).deal_id is None
        assert (await session.get_one(Note, note.id)).deal_id is None
        kept_note = await session.get_one(Note, shared_note.id)
        assert (kept_note.organization_id, kept_note.contact_id) == (firm.id, None)


async def test_the_erase_locks_what_it_judges(
    session_factory: Sessions, alice: Account, monkeypatch: pytest.MonkeyPatch, store: Store
) -> None:
    """A change to the party's interaction or document, and a new link to one,
    wait for the erase: seen from a second session while the files go."""
    acme = await seed_acme(session_factory, alice)
    async with session_factory() as session:
        other = await contact(session, alice, "other")
        mark = await add(
            session,
            RetentionMark(
                user_id=alice.id,
                organization_id=acme.ids["organization"],
                marked_at=datetime.now(UTC),
                approved_at=datetime.now(UTC),
            ),
        )
        await session.commit()

    refused: list[str] = []

    async def try_writes(key: str) -> None:
        if refused:
            return
        for name, statement in (
            (
                "interaction",
                update(Interaction)
                .where(Interaction.id == acme.ids["interaction"])
                .values(occurred_at=datetime.now(UTC)),
            ),
            (
                "link",
                insert(document_contacts).values(
                    document_id=acme.ids["document"], contact_id=other.id
                ),
            ),
        ):
            async with session_factory() as second:
                await second.execute(text("SET LOCAL lock_timeout = '200ms'"))
                try:
                    await second.execute(statement)
                except DBAPIError:
                    refused.append(name)

    monkeypatch.setattr(retention, "delete_object_all_versions", try_writes)
    async with session_factory() as session:
        assert await retention.erase_party(session, alice.id, mark.id, datetime.now(UTC))
        await session.commit()

    assert refused == ["interaction", "link"]


async def test_a_deal_of_two_parties_is_not_masked_with_the_first(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice)
        other = await organization(session, alice, "Other", retention_keep=True)
        person = await contact(session, alice, organization_id=other.id)
        sale = await deal(session, alice, organization_id=org.id, contact_id=person.id)
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    await _approve(client, alice, entry["id"])
    await run_jobs()

    async with session_factory() as session:
        kept = await session.get_one(Deal, sale.id)
        assert (kept.anonymized_at, kept.organization_id, kept.contact_id) == (
            None,
            None,
            person.id,
        )


async def test_a_google_contact_is_queued_for_deletion(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    contact_id = await _due_contact(session_factory, alice)
    async with session_factory() as session:
        await add(
            session,
            GoogleContactLink(
                user_id=alice.id,
                contact_id=contact_id,
                account_email="alice@example.com",
                resource_name="people/c1",
                snapshot={},
            ),
        )
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    await _approve(client, alice, entry["id"])
    await run_jobs()

    async with session_factory() as session:
        [pending] = await session.scalars(select(GooglePendingDelete))
        assert pending.resource_name == "people/c1"


async def test_a_deal_without_a_party_is_masked_and_cannot_be_kept(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async with session_factory() as session:
        sale = await deal(session, alice, stage="draft")
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)
    assert entry["kind"] == "deal"

    kept = await client.post(f"/retention/{entry['id']}/keep", headers=alice.headers)
    assert kept.status_code == 409
    await _approve(client, alice, entry["id"])
    await run_jobs()

    async with session_factory() as session:
        assert (await session.get_one(Deal, sale.id)).anonymized_at is not None
    assert await count(session_factory, RetentionMark) == 0


async def test_a_refused_file_erase_keeps_the_rows_and_is_retried_at_night(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    store: Store,
) -> None:
    acme = await seed_acme(session_factory, alice)
    async with session_factory() as session:
        org = await session.get_one(Organization, acme.ids["organization"])
        org.do_not_contact = True
        await session.commit()
    await _due_contact(session_factory, alice, "other")
    store.broken = {"docs/offer"}
    await _nightly(run_jobs)

    await client.post("/retention/approve-all", json={"expected": 2}, headers=alice.headers)
    await run_jobs()

    [entry] = await _entries(client, alice)
    assert entry["name"] == "Acme GmbH"
    assert entry["error"] is not None
    assert await _pending(client, alice) == 1
    for model in (Organization, Contact, Document, Letter, Interaction):
        assert await count(session_factory, model) == 1, model.__name__
    assert await count(session_factory, LeadBlock) == 0
    assert _failed_jobs(job_queue) == ["erase_approved"]
    kept = await client.post(f"/retention/{entry['id']}/keep", headers=alice.headers)
    assert kept.status_code == 409

    store.broken = set()
    await _nightly(run_jobs, slot=1)
    assert await _entries(client, alice) == []
    assert await count(session_factory, Organization) == 0


async def _due_organization(sessions: Sessions, account: Account, **fields: Any) -> None:
    async with sessions() as session:
        org = await organization(session, account, **fields)
        await contact(session, account, organization_id=org.id, source="outbound")
        await session.commit()


async def test_erasing_a_do_not_contact_organization_leaves_its_block_as_it_is(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    await _due_organization(session_factory, alice, do_not_contact=True)
    blocked_at = datetime(2025, 1, 2, tzinfo=UTC)
    async with session_factory() as session:
        await add(
            session,
            LeadBlock(
                user_id=alice.id,
                name_key=company_key("Acme"),
                company_name="Acme",
                reason="objection",
                blocked_at=blocked_at,
                note="letter of 1 Jan",
            ),
        )
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    await _approve(client, alice, entry["id"])
    await run_jobs()

    assert await count(session_factory, Organization) == 0
    assert await count(session_factory, Contact) == 0
    async with session_factory() as session:
        [block] = await session.scalars(select(LeadBlock))
        assert (block.company_name, block.reason, block.note) == (
            "Acme",
            "objection",
            "letter of 1 Jan",
        )
        assert block.blocked_at == blocked_at


async def test_erasing_a_do_not_contact_organization_without_a_block_adds_one(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    bob: Account,
    run_jobs: RunJobs,
) -> None:
    await _due_organization(session_factory, alice, do_not_contact=True)
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)
    before = datetime.now(UTC)

    await _approve(client, alice, entry["id"])
    await run_jobs()

    assert await count(session_factory, Organization) == 0
    async with session_factory() as session:
        [block] = await session.scalars(select(LeadBlock))
        assert (block.company_name, block.reason) == ("Acme GmbH", "other")
        assert block.note == "Added when the organization was deleted (data retention)"
        assert before <= block.blocked_at <= datetime.now(UTC)
        assert await is_blocked(session, alice.id, "ACME Ges.m.b.H.")
        assert not await is_blocked(session, bob.id, "Acme GmbH")


async def test_erasing_a_do_not_contact_organization_blocks_its_leads_names_too(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice, do_not_contact=True)
        await add(
            session,
            LeadCandidate(
                user_id=alice.id,
                company_name="Other IT GmbH",
                source="WKO",
                collected_on=date(2020, 1, 1),
                promoted_organization_id=org.id,
            ),
        )
        await contact(session, alice, organization_id=org.id)
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    await _approve(client, alice, entry["id"])
    await run_jobs()

    async with session_factory() as session:
        assert await is_blocked(session, alice.id, "Acme GmbH")
        assert await is_blocked(session, alice.id, "Other IT")


async def test_a_do_not_contact_organization_kept_after_the_approval_adds_no_block(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    await _due_organization(session_factory, alice, do_not_contact=True)
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)
    await _approve(client, alice, entry["id"])
    async with session_factory() as session:
        [org] = await session.scalars(select(Organization))
        org.retention_keep = True
        await session.commit()

    await run_jobs()

    assert await count(session_factory, Organization) == 1
    assert await count(session_factory, LeadBlock) == 0


async def test_erasing_an_organization_that_may_be_contacted_adds_no_block(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    await _due_organization(session_factory, alice)
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    await _approve(client, alice, entry["id"])
    await run_jobs()

    assert await count(session_factory, Organization) == 0
    assert await count(session_factory, LeadBlock) == 0


async def test_proposals_that_only_name_an_erased_record_go_too(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    acme = await seed_acme(session_factory, alice)
    person_id = uuid4()
    survivor_id = uuid4()

    def proposal(entity_type: str, payload: dict[str, Any], **fields: Any) -> AgentProposal:
        return AgentProposal(
            user_id=alice.id,
            entity_type=entity_type,
            action=fields.pop("action", "create"),
            proposed_payload=payload,
            reason="research",
            **fields,
        )

    async with session_factory() as session:
        session.add_all(
            [
                # As research stages a person: only the payload names the company.
                proposal(
                    "contact",
                    {"name": "Max", "organization_id": str(acme.ids["organization"])},
                    entity_id=person_id,
                ),
                # Builds on that one, so names no erased record itself.
                proposal("task", {"title": "Ring Max", "contact_id": str(person_id)}),
                proposal("interaction", {"contact_ids": [str(acme.ids["contact"])]}),
                proposal(
                    "deal",
                    {"title": "x"},
                    applied_payload={"organization_id": str(acme.ids["organization"])},
                ),
                proposal("contact", {"name": "Unrelated"}),
                # Approved, so its record exists: here one that stays.
                proposal(
                    "deal",
                    {"title": "y", "organization_id": str(acme.ids["organization"])},
                    entity_id=survivor_id,
                    status="approved",
                ),
                proposal("deal", {"title": "Kept"}, action="update", target_id=survivor_id),
            ]
        )
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    await _approve(client, alice, entry["id"])
    await run_jobs()

    async with session_factory() as session:
        left = list(await session.scalars(select(AgentProposal.proposed_payload)))
    assert sorted(left, key=str) == [{"name": "Unrelated"}, {"title": "Kept"}]


async def test_any_failure_is_shown_and_the_other_entries_are_still_erased(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    run_jobs: RunJobs,
    job_queue: InMemoryConnector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_acme(session_factory, alice)
    await _due_contact(session_factory, alice, "other")
    await _nightly(run_jobs)

    async def broken(key: str) -> None:
        raise RuntimeError("Maria Muster")

    monkeypatch.setattr(retention, "delete_object_all_versions", broken)
    await client.post("/retention/approve-all", json={"expected": 2}, headers=alice.headers)
    await run_jobs()

    [entry] = await _entries(client, alice)
    assert entry["name"] == "Acme GmbH"
    assert entry["error"] == "The deletion failed."
    assert await count(session_factory, Contact) == 1
    assert _failed_jobs(job_queue) == ["erase_approved"]


async def test_the_list_skips_what_is_erased_while_it_is_read(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    run_jobs: RunJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_acme(session_factory, alice)
    await _nightly(run_jobs)

    async def none_left(*args: Any) -> dict[Any, Any]:
        return {}

    monkeypatch.setattr(retention_router, "_records", none_left)
    assert await _entries(client, alice) == []


async def test_a_queue_failure_approves_nothing(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    run_jobs: RunJobs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _due_contact(session_factory, alice)
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    async def refuse(user_id: UUID) -> None:
        raise ProcrastinateException("down")

    monkeypatch.setattr(retention_router, "defer_erase", refuse)

    assert (await _approve(client, alice, entry["id"])).status_code == 503
    assert await _pending(client, alice) == 1


async def test_keep_sets_the_flag_even_on_an_archived_record(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice, archived_at=datetime.now(UTC))
        await deal(session, alice, organization_id=org.id)
        await session.commit()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)
    assert entry["archived"] is True

    response = await client.post(f"/retention/{entry['id']}/keep", headers=alice.headers)

    assert response.status_code == 204, response.text
    assert await _entries(client, alice) == []
    async with session_factory() as session:
        assert (await session.get_one(Organization, org.id)).retention_keep
        [change] = await session.scalars(select(AuditEvent))
        assert change.changes == {"retention_keep": {"old": False, "new": True}}
    record = await client.get(f"/organizations/{org.id}/retention", headers=alice.headers)
    assert (record.json()["status"], record.json()["reasons"]) == ("kept", ["keep_flag"])


async def test_the_record_page_says_where_it_stands(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice)
        person = await contact(session, alice, organization_id=org.id, source="outbound")
        plain = await contact(session, alice, "plain")
        await session.commit()

    async def status(path: str) -> str:
        response = await client.get(f"{path}/retention", headers=alice.headers)
        assert response.status_code == 200, response.text
        found: str = response.json()["status"]
        return found

    assert await status(f"/organizations/{org.id}") == "scheduled"
    assert await status(f"/contacts/{plain.id}") == "not_outreach"
    await _nightly(run_jobs)
    assert await status(f"/organizations/{org.id}") == "due"
    assert await status(f"/contacts/{person.id}") == "due"
    [entry] = await _entries(client, alice)
    await _approve(client, alice, entry["id"])
    assert await status(f"/contacts/{person.id}") == "approved"


async def test_another_users_entry_is_not_found(
    client: AsyncClient,
    session_factory: Sessions,
    alice: Account,
    bob: Account,
    run_jobs: RunJobs,
) -> None:
    contact_id = await _due_contact(session_factory, alice)
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)

    assert await _entries(client, bob) == []
    assert await _pending(client, bob) == 0
    for action in ("approve", "keep"):
        response = await client.post(f"/retention/{entry['id']}/{action}", headers=bob.headers)
        assert response.status_code == 404
    everything = await client.post(
        "/retention/approve-all", json={"expected": 0}, headers=bob.headers
    )
    assert everything.json() == {"approved": 0}
    record = await client.get(f"/contacts/{contact_id}/retention", headers=bob.headers)
    assert record.status_code == 404
    assert await _pending(client, alice) == 1


async def test_an_api_token_cannot_approve(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    await _due_contact(session_factory, alice)
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)
    created = await client.post(
        "/users/me/api-tokens/",
        json={"name": "agent", "scopes": ["read", "propose"]},
        headers=alice.headers,
    )
    headers = {"Authorization": f"Bearer {created.json()['token']}"}

    assert (await client.get("/retention/", headers=headers)).status_code == 401
    for path, body in (
        (f"/retention/{entry['id']}/approve", None),
        (f"/retention/{entry['id']}/keep", None),
        ("/retention/approve-all", {"expected": 1}),
    ):
        response = await client.post(path, json=body, headers=headers)
        assert response.status_code == 401, path
    assert await _pending(client, alice) == 1


async def test_the_dashboard_numbers_do_not_change(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async with session_factory() as session:
        org = await organization(session, alice)
        sale = await deal(session, alice, organization_id=org.id, stage="proposal")
        for moved_from, moved_to in ((None, "lead"), ("lead", "proposal")):
            await add(
                session,
                DealStageEvent(
                    deal_id=sale.id,
                    from_stage=moved_from,
                    to_stage=moved_to,
                    changed_at=OLD.replace(hour=1 if moved_from is None else 2),
                ),
            )
        await session.commit()

    async def numbers() -> tuple[Any, Any]:
        response = await client.get(
            "/metrics/dashboard", params={"period": "year"}, headers=alice.headers
        )
        assert response.status_code == 200, response.text
        return response.json()["velocity"]["conversion"], response.json()["outcomes"]

    before = await numbers()
    await _nightly(run_jobs)
    [entry] = await _entries(client, alice)
    await _approve(client, alice, entry["id"])
    await run_jobs()

    assert await count(session_factory, Organization) == 0
    assert before[0] != []
    assert await numbers() == before


async def test_the_morning_briefing_reminds_of_waiting_entries(
    client: AsyncClient, session_factory: Sessions, alice: Account, run_jobs: RunJobs
) -> None:
    async def briefing() -> Briefing:
        async with session_factory() as session:
            user = await session.get_one(User, alice.id)
            window = DayWindow.containing(datetime.now(UTC), ZoneInfo("Europe/Vienna"))
            return await gather_briefing(session, user, window)

    quiet = await briefing()
    assert (quiet.retention_pending, quiet.is_empty) == (0, True)
    assert "Data retention" not in str(render_slack(quiet, app_url="https://crm.example.com"))

    await _due_contact(session_factory, alice, "one")
    await _due_contact(session_factory, alice, "two")
    await _nightly(run_jobs)
    due = await briefing()

    slack = str(render_slack(due, app_url="https://crm.example.com"))
    assert "*Data retention* (2)" in slack
    assert "2 entries marked for deletion" in slack
    assert "<https://crm.example.com/retention|" in slack
    mail = briefing_mail(due, "https://crm.example.com/")
    for body in (mail.html, mail.text):
        assert "https://crm.example.com/retention" in body
        assert "more" not in body
    assert "2 marked for deletion" in mail.subject
    response = await client.get("/briefing/", headers=alice.headers)
    assert response.json()["retention_pending"] == 2
