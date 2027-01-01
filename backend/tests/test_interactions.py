"""Interactions: CRUD, the past/planned split and contact links."""

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from httpx2 import AsyncClient

from app.config import settings
from app.routers.interactions import follow_up_due
from tests.conftest import Account, create_resource, erase

PAST = (datetime.now(UTC) - timedelta(days=2)).isoformat()
FUTURE = (datetime.now(UTC) + timedelta(days=2)).isoformat()


async def test_an_interaction_survives_a_full_round_trip(
    client: AsyncClient, alice: Account
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    created = await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "call",
            "subject": "Kickoff call",
            "occurred_at": PAST,
            "duration_minutes": 30,
            "done": True,
            "contact_ids": [contact["id"]],
        },
    )

    assert created["contact_ids"] == [contact["id"]]

    patched = await client.patch(
        f"/interactions/{created['id']}",
        json={"subject": "Kickoff call (rescheduled)", "contact_ids": []},
        headers=alice.headers,
    )
    assert patched.status_code == 200
    assert patched.json()["subject"] == "Kickoff call (rescheduled)"
    assert patched.json()["contact_ids"] == []

    assert (await erase(client, alice, f"/interactions/{created['id']}")).status_code == 204


async def test_logging_an_email_files_it_on_the_contact(
    client: AsyncClient, alice: Account
) -> None:
    """What "Log this email" sends (#131)."""
    contact = await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    created = await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "email",
            "subject": "Intro",
            "occurred_at": PAST,
            "done": True,
            "contact_ids": [contact["id"]],
        },
    )

    assert created["kind"] == "email"
    assert created["direction"] == "outbound"
    assert created["done"] is True
    assert created["contact_ids"] == [contact["id"]]


async def test_a_null_link_list_clears_the_links(client: AsyncClient, alice: Account) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Ada Lovelace"})
    created = await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Call", "occurred_at": PAST, "contact_ids": [contact["id"]]},
    )

    patched = await client.patch(
        f"/interactions/{created['id']}",
        json={"contact_ids": None, "version": created["version"]},
        headers=alice.headers,
    )

    assert patched.status_code == 200
    assert patched.json()["contact_ids"] == []


async def test_upcoming_and_past_are_separate_views(client: AsyncClient, alice: Account) -> None:
    await create_resource(
        client, alice, "/interactions/", {"subject": "Logged", "occurred_at": PAST}
    )
    await create_resource(
        client, alice, "/interactions/", {"subject": "Planned", "occurred_at": FUTURE}
    )

    upcoming = await client.get("/interactions/?upcoming=true", headers=alice.headers)
    assert [i["subject"] for i in upcoming.json()["items"]] == ["Planned"]

    past = await client.get("/interactions/?upcoming=false", headers=alice.headers)
    assert [i["subject"] for i in past.json()["items"]] == ["Logged"]

    everything = await client.get("/interactions/", headers=alice.headers)
    assert everything.json()["total"] == 2


async def test_filtering_by_contact_and_kind(client: AsyncClient, alice: Account) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Grace Hopper"})
    await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Linked", "occurred_at": PAST, "contact_ids": [contact["id"]]},
    )
    await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Unlinked", "kind": "email", "occurred_at": PAST},
    )

    by_contact = await client.get(
        f"/interactions/?contact_id={contact['id']}", headers=alice.headers
    )
    assert [i["subject"] for i in by_contact.json()["items"]] == ["Linked"]

    by_kind = await client.get("/interactions/?kind=email", headers=alice.headers)
    assert [i["subject"] for i in by_kind.json()["items"]] == ["Unlinked"]


async def test_direction_defaults_to_outbound(client: AsyncClient, alice: Account) -> None:
    created = await create_resource(
        client, alice, "/interactions/", {"subject": "No direction given", "occurred_at": PAST}
    )

    assert created["direction"] == "outbound"


async def test_direction_can_be_set_and_changed(client: AsyncClient, alice: Account) -> None:
    created = await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "They called", "direction": "inbound", "occurred_at": PAST},
    )
    assert created["direction"] == "inbound"

    patched = await client.patch(
        f"/interactions/{created['id']}",
        json={"direction": "internal", "version": created["version"]},
        headers=alice.headers,
    )
    assert patched.status_code == 200

    fetched = await client.get(f"/interactions/{created['id']}", headers=alice.headers)
    assert fetched.json()["direction"] == "internal"


async def test_an_unknown_direction_is_rejected(client: AsyncClient, alice: Account) -> None:
    response = await client.post(
        "/interactions/",
        json={"direction": "sideways", "subject": "Nope", "occurred_at": PAST},
        headers=alice.headers,
    )

    assert response.status_code == 422


async def test_a_null_direction_is_rejected_on_update(client: AsyncClient, alice: Account) -> None:
    created = await create_resource(
        client, alice, "/interactions/", {"subject": "Keep me", "occurred_at": PAST}
    )

    response = await client.patch(
        f"/interactions/{created['id']}",
        json={"direction": None, "version": created["version"]},
        headers=alice.headers,
    )

    assert response.status_code == 422


async def test_filtering_by_direction(client: AsyncClient, alice: Account) -> None:
    for subject, direction, kind in (
        ("Wrote them", "outbound", "email"),
        ("They wrote", "inbound", "email"),
        ("They called", "inbound", "call"),
        ("Team sync", "internal", "meeting"),
    ):
        await create_resource(
            client,
            alice,
            "/interactions/",
            {"subject": subject, "direction": direction, "kind": kind, "occurred_at": PAST},
        )

    inbound = await client.get("/interactions/?direction=inbound", headers=alice.headers)
    assert sorted(i["subject"] for i in inbound.json()["items"]) == ["They called", "They wrote"]

    inbound_mail = await client.get(
        "/interactions/?direction=inbound&kind=email", headers=alice.headers
    )
    assert [i["subject"] for i in inbound_mail.json()["items"]] == ["They wrote"]

    sideways = await client.get("/interactions/?direction=sideways", headers=alice.headers)
    assert sideways.status_code == 422


async def test_filtering_by_date_range_after_and_before(
    client: AsyncClient, alice: Account
) -> None:
    for subject, day in (("Early", 1), ("Middle", 10), ("Late", 20)):
        await create_resource(
            client,
            alice,
            "/interactions/",
            {"subject": subject, "occurred_at": f"2030-03-{day:02d}T12:00:00+00:00"},
        )

    async def subjects(query: str) -> set[str]:
        response = await client.get(f"/interactions/?{query}", headers=alice.headers)
        assert response.status_code == 200
        return {i["subject"] for i in response.json()["items"]}

    assert await subjects("occurred_after=2030-03-05T00:00:00Z") == {"Middle", "Late"}
    assert await subjects("occurred_before=2030-03-15T00:00:00Z") == {"Early", "Middle"}
    assert await subjects(
        "occurred_after=2030-03-05T00:00:00Z&occurred_before=2030-03-15T00:00:00Z"
    ) == {"Middle"}
    # Both bounds are inclusive.
    assert await subjects(
        "occurred_after=2030-03-10T12:00:00Z&occurred_before=2030-03-10T12:00:00Z"
    ) == {"Middle"}


async def test_date_range_bounds_must_be_timezone_aware_and_ordered(
    client: AsyncClient, alice: Account
) -> None:
    naive = await client.get(
        "/interactions/?occurred_after=2030-03-05T00:00:00", headers=alice.headers
    )
    assert naive.status_code == 422
    reversed_range = await client.get(
        "/interactions/?occurred_after=2030-03-15T00:00:00Z&occurred_before=2030-03-05T00:00:00Z",
        headers=alice.headers,
    )
    assert reversed_range.status_code == 422


async def test_date_range_queries_isolate_users(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Alice's", "occurred_at": "2030-03-10T12:00:00+00:00"},
    )
    await create_resource(
        client,
        bob,
        "/interactions/",
        {"subject": "Bob's", "occurred_at": "2030-03-11T12:00:00+00:00"},
    )

    response = await client.get(
        "/interactions/?occurred_after=2030-03-01T00:00:00Z&occurred_before=2030-03-31T00:00:00Z",
        headers=alice.headers,
    )
    assert [i["subject"] for i in response.json()["items"]] == ["Alice's"]


async def test_an_event_is_a_kind_of_its_own(client: AsyncClient, alice: Account) -> None:
    # A conference or meetup: the people met there go on as contacts, so an
    # event needs no entity of its own — only a kind the filter can find.
    contact = await create_resource(client, alice, "/contacts/", {"name": "Grace Hopper"})
    await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "subject": "DevOpsCon",
            "kind": "event",
            "occurred_at": PAST,
            "contact_ids": [contact["id"]],
        },
    )
    await create_resource(client, alice, "/interactions/", {"subject": "Call", "occurred_at": PAST})

    by_kind = await client.get("/interactions/?kind=event", headers=alice.headers)
    [event] = by_kind.json()["items"]
    assert (event["subject"], event["contact_ids"]) == ("DevOpsCon", [contact["id"]])


async def test_an_unknown_kind_is_rejected(client: AsyncClient, alice: Account) -> None:
    response = await client.post(
        "/interactions/",
        json={"kind": "carrier-pigeon", "subject": "Nope", "occurred_at": PAST},
        headers=alice.headers,
    )

    assert response.status_code == 422


async def test_linking_a_contact_of_another_user_is_refused(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    bobs_contact = await create_resource(client, bob, "/contacts/", {"name": "Bob's client"})

    response = await client.post(
        "/interactions/",
        json={
            "subject": "Poaching attempt",
            "occurred_at": PAST,
            "contact_ids": [bobs_contact["id"]],
        },
        headers=alice.headers,
    )

    assert response.status_code == 404


async def test_unlinked_lists_only_interactions_without_links(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    """#417: interactions about nothing show up on no detail page; this finds them."""
    contact = await create_resource(client, alice, "/contacts/", {"name": "Ada"})
    org = await create_resource(client, alice, "/organizations/", {"name": "ACME"})
    deal = await create_resource(client, alice, "/deals/", {"title": "Relaunch"})
    project = await create_resource(
        client, alice, "/projects/", {"name": "Engine", "start_date": "2026-08-01"}
    )
    for field, target in (
        ("contact_ids", contact),
        ("organization_ids", org),
        ("deal_ids", deal),
        ("project_ids", project),
    ):
        await create_resource(
            client,
            alice,
            "/interactions/",
            {"subject": f"Via {field}", "occurred_at": PAST, field: [target["id"]]},
        )
    bare = await create_resource(
        client, alice, "/interactions/", {"subject": "Bare", "occurred_at": PAST}
    )
    archived_bare = await create_resource(
        client, alice, "/interactions/", {"subject": "Old bare", "occurred_at": PAST}
    )
    await client.post(f"/interactions/{archived_bare['id']}/archive", headers=alice.headers)
    await create_resource(client, bob, "/interactions/", {"subject": "Bob's", "occurred_at": PAST})

    live = (await client.get("/interactions/?unlinked=true", headers=alice.headers)).json()
    assert [i["id"] for i in live["items"]] == [bare["id"]]
    assert live["total"] == 1

    archived = (
        await client.get("/interactions/?unlinked=true&archived=true", headers=alice.headers)
    ).json()
    assert [i["id"] for i in archived["items"]] == [archived_bare["id"]]

    everything = (await client.get("/interactions/", headers=alice.headers)).json()
    assert everything["total"] == 5


@pytest.mark.parametrize("field", ["contact_id", "organization_id", "deal_id", "project_id"])
async def test_unlinked_with_a_link_filter_is_an_empty_page(
    client: AsyncClient, alice: Account, field: str
) -> None:
    """Linked to X and linked to nothing cannot both hold: empty, not a 500."""
    paths = {
        "contact_id": ("/contacts/", {"name": "Ada"}),
        "organization_id": ("/organizations/", {"name": "ACME"}),
        "deal_id": ("/deals/", {"title": "Relaunch"}),
        "project_id": ("/projects/", {"name": "Engine", "start_date": "2026-08-01"}),
    }
    path, body = paths[field]
    target = await create_resource(client, alice, path, body)
    await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Linked", "occurred_at": PAST, f"{field}s": [target["id"]]},
    )
    await create_resource(client, alice, "/interactions/", {"subject": "Bare", "occurred_at": PAST})

    response = await client.get(
        f"/interactions/?unlinked=true&{field}={target['id']}", headers=alice.headers
    )
    assert response.status_code == 200
    assert response.json()["total"] == 0


async def test_the_tag_filter_keeps_interactions_carrying_every_given_tag(
    client: AsyncClient, alice: Account
) -> None:
    for subject, tags in [("A", ["call", "q3"]), ("B", ["call"]), ("C", [])]:
        await create_resource(
            client,
            alice,
            "/interactions/",
            {"subject": subject, "occurred_at": PAST, "tags": tags},
        )

    one = await client.get("/interactions/?tag=call", headers=alice.headers)
    both = await client.get("/interactions/?tag=call&tag=q3", headers=alice.headers)
    unknown = await client.get("/interactions/?tag=nope", headers=alice.headers)

    assert sorted(i["subject"] for i in one.json()["items"]) == ["A", "B"]
    assert one.json()["total"] == 2
    assert [i["subject"] for i in both.json()["items"]] == ["A"]
    assert both.json()["total"] == 1
    assert unknown.status_code == 200
    assert unknown.json()["total"] == 0


# --- Follow-up automation for outbound outreach (#254) ------------------------

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture
def berlin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "briefing_timezone", "Europe/Berlin")


async def _tasks_of(client: AsyncClient, account: Account, interaction_id: str) -> list[Any]:
    response = await client.get(f"/tasks/?interaction_id={interaction_id}", headers=account.headers)
    assert response.status_code == 200
    items: list[Any] = response.json()["items"]
    return items


async def _all_tasks(client: AsyncClient, account: Account) -> list[Any]:
    items: list[Any] = (await client.get("/tasks/", headers=account.headers)).json()["items"]
    return items


@pytest.mark.parametrize(
    ("occurred_at", "due_local"),
    [
        # Plain winter case: 10 days later, 23:59 Berlin (22:59Z).
        ("2026-11-10T10:00:00Z", datetime(2026, 11, 20, 23, 59, tzinfo=BERLIN)),
        # 23:30Z is already the next day in Berlin, so that is the day counted from.
        ("2026-11-10T23:30:00Z", datetime(2026, 11, 21, 23, 59, tzinfo=BERLIN)),
        # Across the switch to summer time on 29 March: still 23:59 local (21:59Z).
        ("2026-03-20T10:00:00Z", datetime(2026, 3, 30, 23, 59, tzinfo=BERLIN)),
    ],
)
async def test_a_letter_with_follow_up_days_schedules_a_linked_task(
    client: AsyncClient, alice: Account, berlin: None, occurred_at: str, due_local: datetime
) -> None:
    organization = await create_resource(client, alice, "/organizations/", {"name": "ACME"})
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria Muster"})
    deal = await create_resource(client, alice, "/deals/", {"title": "Website relaunch"})
    letter = await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "letter",
            "subject": "Intro letter",
            "occurred_at": occurred_at,
            "done": True,
            "contact_ids": [contact["id"]],
            "organization_ids": [organization["id"]],
            "deal_ids": [deal["id"]],
            "follow_up_days": 10,
        },
    )

    [task] = await _tasks_of(client, alice, letter["id"])
    assert task["title"] == "Follow up on outreach letter to Maria Muster (ACME)"
    assert datetime.fromisoformat(task["due_date"]) == due_local
    assert datetime.fromisoformat(task["due_date"]).astimezone(BERLIN) == due_local
    assert task["done"] is False
    assert task["contact_id"] == contact["id"]
    assert task["deal_id"] == deal["id"]
    assert task["interaction_id"] == letter["id"]
    # An instruction, not a field of the interaction.
    assert "follow_up_days" not in letter


async def test_an_email_schedules_its_follow_up_the_same_way(
    client: AsyncClient, alice: Account, berlin: None
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Maria Muster"})
    email = await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "email",
            "subject": "Intro mail",
            "occurred_at": "2026-11-10T10:00:00Z",
            "contact_ids": [contact["id"]],
            "follow_up_days": 3,
        },
    )

    [task] = await _tasks_of(client, alice, email["id"])
    assert task["title"] == "Follow up on outreach email to Maria Muster"
    assert datetime.fromisoformat(task["due_date"]) == datetime(2026, 11, 13, 23, 59, tzinfo=BERLIN)
    assert task["contact_id"] == contact["id"]
    assert task["deal_id"] is None


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"kind": "call", "follow_up_days": 10}, "follow_up_days"),
        ({"kind": "letter", "follow_up_days": 0}, None),
        ({"kind": "letter", "follow_up_days": 366}, None),
    ],
)
async def test_a_follow_up_outside_outreach_or_range_is_422_and_creates_nothing(
    client: AsyncClient, alice: Account, body: dict[str, Any], detail: str | None
) -> None:
    response = await client.post(
        "/interactions/",
        json={"subject": "Hello", "occurred_at": PAST, **body},
        headers=alice.headers,
    )

    assert response.status_code == 422
    if detail is not None:
        assert detail in response.json()["detail"][0]["msg"]
    assert (await client.get("/interactions/", headers=alice.headers)).json()["total"] == 0
    assert await _all_tasks(client, alice) == []


async def test_the_follow_up_goes_to_the_contact_and_deal_picked_first(
    client: AsyncClient, alice: Account
) -> None:
    contacts = [
        await create_resource(client, alice, "/contacts/", {"name": f"Contact {n}"})
        for n in range(5)
    ]
    deals = [
        await create_resource(client, alice, "/deals/", {"title": f"Deal {n}"}) for n in range(5)
    ]
    # Picked in the reverse of their creation order, which is the order a
    # plain `WHERE id IN (...)` tends to return them in.
    for first in (4, 0, 2):
        contact_ids = [contacts[first]["id"]] + [
            c["id"] for i, c in enumerate(contacts) if i != first
        ]
        deal_ids = [deals[first]["id"]] + [d["id"] for i, d in enumerate(deals) if i != first]
        letter = await create_resource(
            client,
            alice,
            "/interactions/",
            {
                "kind": "letter",
                "subject": "Hi",
                "occurred_at": PAST,
                "contact_ids": contact_ids,
                "deal_ids": deal_ids,
                "follow_up_days": 10,
            },
        )
        [task] = await _tasks_of(client, alice, letter["id"])
        assert task["contact_id"] == contacts[first]["id"]
        assert task["deal_id"] == deals[first]["id"]
        assert task["title"] == f"Follow up on outreach letter to Contact {first}"


def test_a_naive_occurred_at_counts_as_utc(berlin: None) -> None:
    # 23:30 UTC is already the 11th in Berlin, whatever zone the server runs in.
    due = follow_up_due(datetime(2026, 11, 10, 23, 30), 10)
    assert due == datetime(2026, 11, 21, 23, 59, tzinfo=BERLIN)


async def test_without_follow_up_days_no_task_is_created(
    client: AsyncClient, alice: Account
) -> None:
    await create_resource(
        client, alice, "/interactions/", {"kind": "letter", "subject": "Hi", "occurred_at": PAST}
    )

    assert await _all_tasks(client, alice) == []


async def test_the_follow_up_title_leaves_out_what_is_unknown(
    client: AsyncClient, alice: Account
) -> None:
    acme = await create_resource(client, alice, "/organizations/", {"name": "ACME"})
    employee = await create_resource(
        client, alice, "/contacts/", {"name": "Maria Muster", "organization_id": acme["id"]}
    )
    cases = [
        # The organization through the contact, when none is linked directly.
        ({"contact_ids": [employee["id"]]}, "Follow up on outreach letter to Maria Muster (ACME)"),
        ({"organization_ids": [acme["id"]]}, "Follow up on outreach letter to ACME"),
        ({}, "Follow up on outreach letter"),
    ]
    for links, title in cases:
        letter = await create_resource(
            client,
            alice,
            "/interactions/",
            {"kind": "letter", "subject": "Hi", "occurred_at": PAST, "follow_up_days": 10, **links},
        )
        [task] = await _tasks_of(client, alice, letter["id"])
        assert task["title"] == title
        assert task["contact_id"] == (employee["id"] if "contact_ids" in links else None)


async def test_a_letter_round_trips_and_filters_by_kind(
    client: AsyncClient, alice: Account
) -> None:
    letter = await create_resource(
        client, alice, "/interactions/", {"kind": "letter", "subject": "Hi", "occurred_at": PAST}
    )
    await create_resource(
        client, alice, "/interactions/", {"kind": "email", "subject": "Mail", "occurred_at": PAST}
    )

    assert letter["kind"] == "letter"
    letters = (await client.get("/interactions/?kind=letter", headers=alice.headers)).json()
    assert [i["id"] for i in letters["items"]] == [letter["id"]]


async def _acme(client: AsyncClient, account: Account) -> tuple[str, list[str]]:
    """An organization and two of its contacts, by id."""
    acme = await create_resource(client, account, "/organizations/", {"name": "ACME"})
    contacts = [
        await create_resource(
            client, account, "/contacts/", {"name": name, "organization_id": acme["id"]}
        )
        for name in ("Ada", "Grace")
    ]
    return acme["id"], [contact["id"] for contact in contacts]


async def _log(client: AsyncClient, account: Account, subject: str, **fields: Any) -> None:
    await create_resource(
        client,
        account,
        "/interactions/",
        {"subject": subject, "occurred_at": PAST, **fields},
    )


async def test_an_entry_on_the_organization_and_its_people_is_listed_once(
    client: AsyncClient, alice: Account
) -> None:
    acme, people = await _acme(client, alice)
    await _log(client, alice, "Workshop", organization_ids=[acme], contact_ids=people)

    response = await client.get(
        f"/interactions/?organization_id={acme}&include_contacts=true", headers=alice.headers
    )

    assert response.json()["total"] == 1
    assert [i["subject"] for i in response.json()["items"]] == ["Workshop"]


async def test_include_contacts_finds_entries_logged_on_a_contact_only(
    client: AsyncClient, alice: Account
) -> None:
    acme, people = await _acme(client, alice)
    await _log(client, alice, "Call with Ada", contact_ids=people[:1])
    await _log(client, alice, "Unrelated")
    url = f"/interactions/?organization_id={acme}"

    assert (await client.get(url, headers=alice.headers)).json()["total"] == 0
    response = await client.get(f"{url}&include_contacts=true", headers=alice.headers)
    assert [i["subject"] for i in response.json()["items"]] == ["Call with Ada"]

    archived = await client.post(f"/contacts/{people[0]}/archive", headers=alice.headers)
    assert archived.status_code == 200
    response = await client.get(f"{url}&include_contacts=true", headers=alice.headers)
    assert response.json()["total"] == 1


async def test_include_contacts_pages_and_combines_with_other_filters(
    client: AsyncClient, alice: Account
) -> None:
    acme, people = await _acme(client, alice)
    await _log(client, alice, "On ACME", kind="call", organization_ids=[acme])
    await _log(client, alice, "With both", kind="call", contact_ids=people)
    await _log(client, alice, "Mail to Ada", kind="email", contact_ids=people[:1])
    url = f"/interactions/?organization_id={acme}&include_contacts=true"

    subjects: list[str] = []
    for skip in range(3):
        page = (await client.get(f"{url}&limit=1&skip={skip}", headers=alice.headers)).json()
        assert page["total"] == 3
        subjects += [i["subject"] for i in page["items"]]
    assert sorted(subjects) == ["Mail to Ada", "On ACME", "With both"]

    calls = (await client.get(f"{url}&kind=call", headers=alice.headers)).json()
    assert calls["total"] == 2


async def test_include_contacts_needs_an_organization(client: AsyncClient, alice: Account) -> None:
    response = await client.get("/interactions/?include_contacts=true", headers=alice.headers)
    assert response.status_code == 422


async def test_another_users_organization_lists_no_interactions(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    acme, people = await _acme(client, alice)
    await _log(client, alice, "On ACME", organization_ids=[acme])
    await _log(client, alice, "With Ada", contact_ids=people[:1])

    response = await client.get(
        f"/interactions/?organization_id={acme}&include_contacts=true", headers=bob.headers
    )

    assert response.json()["items"] == []
    assert response.json()["total"] == 0


@pytest.mark.parametrize(
    ("sent", "moment"),
    [
        ("2026-12-31", datetime(2026, 12, 31, tzinfo=UTC)),
        ("2026-12-31T10:00:00", datetime(2026, 12, 31, 10, tzinfo=UTC)),
        ("2026-12-31T10:00:00+01:00", datetime(2026, 12, 31, 9, tzinfo=UTC)),
    ],
)
async def test_an_occurred_at_without_an_offset_is_read_as_utc(
    client: AsyncClient, alice: Account, sent: str, moment: datetime
) -> None:
    """An inbound entry is compared with the clock, which a naive value broke (#711)."""
    inbound = {"direction": "inbound", "subject": "Re: hello"}
    created = await create_resource(
        client, alice, "/interactions/", {**inbound, "occurred_at": sent}
    )
    assert datetime.fromisoformat(created["occurred_at"]) == moment

    other = await create_resource(client, alice, "/interactions/", {**inbound, "occurred_at": PAST})
    patched = await client.patch(
        f"/interactions/{other['id']}", json={"occurred_at": sent}, headers=alice.headers
    )
    assert patched.status_code == 200, patched.text
    assert datetime.fromisoformat(patched.json()["occurred_at"]) == moment
