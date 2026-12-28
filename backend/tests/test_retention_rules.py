"""The two rules that decide what gets deleted, without a database: is a party
due, and what goes with it (#642)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from app.leads import CANDIDATE_RETENTION_YEARS, years_before
from app.retention import (
    ErasurePlan,
    Party,
    _add_contents,
    _Contents,
    _Facts,
    _Graph,
    _Links,
    _plan_for,
    _status_for,
    _Touched,
)

NOW = datetime(2026, 6, 15, 12, tzinfo=UTC)
CUTOFF = years_before(NOW, CANDIDATE_RETENTION_YEARS)
OLD = CUTOFF - timedelta(days=365)


def _graph(**parts: Any) -> _Graph:
    empty: dict[str, Any] = {
        name: {}
        for name in (
            "organizations",
            "contacts",
            "deals",
            "interactions",
            "deal_parties",
            "interaction_parties",
            "party_contacts",
            "party_deals",
            "party_interactions",
        )
    }
    return _Graph(**{**empty, **parts})


def _facts(**parts: Any) -> _Facts:
    empty: dict[str, Any] = {
        "letters": {},
        "ever_won": set(),
        "promoted": {},
        "project_deals": set(),
        "project_contacts": set(),
        "project_interactions": set(),
    }
    return _Facts(**{**empty, **parts})


def _organization(**fields: Any) -> tuple[Party, _Graph]:
    """An organization with nothing linked to it."""
    row = SimpleNamespace(
        id=uuid4(),
        retention_keep=False,
        first_contact_basis=None,
        do_not_contact=False,
        created_at=OLD.replace(tzinfo=None),
    )
    vars(row).update(fields)
    return ("organization", row.id), _graph(organizations={row.id: row})


def _deal(stage_changed_at: datetime = OLD, **fields: Any) -> tuple[Party, _Graph]:
    """A deal without an organization or a contact."""
    row = SimpleNamespace(
        id=uuid4(), source="outbound", stage="lead", stage_changed_at=stage_changed_at
    )
    vars(row).update(fields)
    party: Party = ("deal", row.id)
    return party, _graph(deals={row.id: row}, party_deals={party: [row.id]})


def test_a_party_is_due_only_after_the_cutoff() -> None:
    for last_contact, due in ((CUTOFF, False), (CUTOFF - timedelta(microseconds=1), True)):
        party, graph = _deal(last_contact)
        assert _status_for(party, graph, _facts(), NOW).due is due


def test_a_letter_without_a_date_is_outreach_but_no_contact() -> None:
    party, graph = _deal(source=None)
    status = _status_for(party, graph, _facts(letters={party[1]: [None]}), NOW)
    assert (status.outreach, status.last_contact) == (True, OLD)


def test_an_organization_with_nothing_linked_is_dated_by_its_creation_or_later() -> None:
    party, graph = _organization()
    earlier, later = OLD - timedelta(days=1), OLD + timedelta(days=1)
    for contacted, last_contact in (([], OLD), ([later], later), ([earlier], OLD)):
        status = _status_for(party, graph, _facts(promoted={party[1]: contacted}), NOW)
        assert (status.outreach, status.last_contact) == (True, last_contact)


def test_keep_reasons_come_in_display_order() -> None:
    party, graph = _organization(retention_keep=True, first_contact_basis="existing_relationship")
    sale = SimpleNamespace(id=uuid4(), source="inbound", stage="lead", stage_changed_at=OLD)
    graph.deals[sale.id] = sale
    graph.party_deals[party] = [sale.id]
    facts = _facts(ever_won={sale.id}, project_deals={sale.id})

    status = _status_for(party, graph, facts, NOW)

    assert status.reasons == ["keep_flag", "won_deal", "project", "customer", "inbound"]
    assert not status.due


def _touched(records: dict[UUID, set[Party]]) -> _Touched:
    touched = _Touched()
    for record_id, parties in records.items():
        touched.add(record_id, parties)
    return touched


def test_the_plan_leaves_shared_and_project_records_out() -> None:
    party: Party = ("contact", uuid4())
    other: Party = ("contact", uuid4())
    own, shared, project = uuid4(), uuid4(), uuid4()
    records = {own: {party}, shared: {party, other}, project: {party}}
    links = _Links(
        documents=_touched(records),
        tasks=_touched(records),
        captures=_touched({own: {party}, shared: {party, other}}),
        project_documents={project},
        project_tasks={project},
    )
    graph = _graph(
        party_contacts={party: [party[1]]},
        party_deals={party: [own, shared]},
        party_interactions={party: [own, shared]},
        deal_parties={own: {party}, shared: {party, other}},
        interaction_parties={own: {party}, shared: {party, other}},
    )

    assert _plan_for(party, graph, links) == ErasurePlan(
        contacts=[party[1]],
        deals=[own],
        interactions=[own],
        documents=[own],
        tasks=[own],
        captures=[own],
    )


def test_a_file_erased_meanwhile_is_dropped_and_a_preview_key_is_assumed() -> None:
    old_preview, no_preview, gone = uuid4(), uuid4(), uuid4()
    files = {
        i: SimpleNamespace(
            storage_key=key, preview_key=preview, status=None, paperless_document_id=None
        )
        for i, key, preview in ((old_preview, "a", "a.png"), (no_preview, "b", None))
    }
    plan = ErasurePlan(documents=[old_preview, gone, no_preview])

    _add_contents(plan, _Contents(letters=[], enrollments=[], candidates=[], files=files))

    assert plan.documents == [old_preview, no_preview]
    assert plan.storage_keys == ["a", "a.png", "b", "b_preview"]
