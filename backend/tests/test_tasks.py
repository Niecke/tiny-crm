"""Tasks: CRUD, the done filter and due-date handling."""

from httpx2 import AsyncClient

from tests.conftest import Account, create_resource, erase


async def test_a_task_survives_a_full_round_trip(client: AsyncClient, alice: Account) -> None:
    created = await create_resource(
        client,
        alice,
        "/tasks/",
        {
            "title": "Call the accountant",
            "due_date": "2026-09-01T09:00:00Z",
            "priority": 2,
            "tags": ["finance"],
        },
    )

    fetched = await client.get(f"/tasks/{created['id']}", headers=alice.headers)
    assert fetched.status_code == 200
    assert fetched.json()["priority"] == 2
    assert fetched.json()["due_date"].startswith("2026-09-01T09:00:00")

    patched = await client.patch(
        f"/tasks/{created['id']}", json={"done": True}, headers=alice.headers
    )
    assert patched.status_code == 200
    assert patched.json()["done"] is True

    assert (await erase(client, alice, f"/tasks/{created['id']}")).status_code == 204
    assert (await client.get(f"/tasks/{created['id']}", headers=alice.headers)).status_code == 404


async def test_done_tasks_are_hidden_unless_asked_for(client: AsyncClient, alice: Account) -> None:
    open_task = await create_resource(client, alice, "/tasks/", {"title": "Still open"})
    done_task = await create_resource(client, alice, "/tasks/", {"title": "Finished"})
    await client.patch(f"/tasks/{done_task['id']}", json={"done": True}, headers=alice.headers)

    default_page = await client.get("/tasks/", headers=alice.headers)
    assert [t["id"] for t in default_page.json()["items"]] == [open_task["id"]]

    with_done = await client.get("/tasks/?include_done=true", headers=alice.headers)
    assert with_done.json()["total"] == 2


async def test_completing_a_task_records_when_and_reopening_it_forgets(
    client: AsyncClient, alice: Account
) -> None:
    task = await create_resource(client, alice, "/tasks/", {"title": "File the return"})
    assert task["completed_at"] is None

    async def patch(body: dict[str, object]) -> dict[str, object]:
        response = await client.patch(f"/tasks/{task['id']}", json=body, headers=alice.headers)
        assert response.status_code == 200, response.text
        saved: dict[str, object] = response.json()
        return saved

    completed_at = (await patch({"done": True}))["completed_at"]
    assert completed_at is not None

    # A form sends `done` with every save: editing a finished task keeps the
    # moment it was finished.
    assert (await patch({"title": "File the tax return", "done": True}))[
        "completed_at"
    ] == completed_at

    assert (await patch({"done": False}))["completed_at"] is None


async def test_a_task_entered_as_done_is_completed_then(
    client: AsyncClient, alice: Account
) -> None:
    task = await create_resource(client, alice, "/tasks/", {"title": "Already sent", "done": True})

    assert task["completed_at"] is not None


async def test_tasks_without_a_due_date_sort_last(client: AsyncClient, alice: Account) -> None:
    await create_resource(client, alice, "/tasks/", {"title": "Someday"})
    await create_resource(
        client, alice, "/tasks/", {"title": "Tomorrow", "due_date": "2026-08-27T08:00:00Z"}
    )

    items = (await client.get("/tasks/", headers=alice.headers)).json()["items"]

    assert [t["title"] for t in items] == ["Tomorrow", "Someday"]


async def test_a_task_without_a_title_is_rejected(client: AsyncClient, alice: Account) -> None:
    response = await client.post("/tasks/", json={"priority": 1}, headers=alice.headers)

    assert response.status_code == 422


async def test_due_before_counts_only_tasks_due_before_the_moment(
    client: AsyncClient, alice: Account
) -> None:
    await create_resource(client, alice, "/tasks/", {"title": "Someday"})
    await create_resource(
        client, alice, "/tasks/", {"title": "Overdue", "due_date": "2026-08-20T21:59:00Z"}
    )
    await create_resource(
        client, alice, "/tasks/", {"title": "Today", "due_date": "2026-08-26T21:59:00Z"}
    )
    await create_resource(
        client, alice, "/tasks/", {"title": "Tomorrow", "due_date": "2026-08-27T21:59:00Z"}
    )
    done = await create_resource(
        client, alice, "/tasks/", {"title": "Done", "due_date": "2026-08-20T21:59:00Z"}
    )
    await client.patch(f"/tasks/{done['id']}", json={"done": True}, headers=alice.headers)

    page = await client.get(
        "/tasks/", params={"due_before": "2026-08-27T00:00:00+02:00"}, headers=alice.headers
    )

    assert page.json()["total"] == 2
    assert [t["title"] for t in page.json()["items"]] == ["Overdue", "Today"]


async def test_tasks_search_filters_by_title_and_contact_name(
    client: AsyncClient, alice: Account
) -> None:
    contact = await create_resource(client, alice, "/contacts/", {"name": "Grace Hopper"})
    await create_resource(
        client, alice, "/tasks/", {"title": "Send the offer", "contact_id": contact["id"]}
    )
    await create_resource(client, alice, "/tasks/", {"title": "Call the accountant"})

    by_title = await client.get("/tasks/?search=accountant", headers=alice.headers)
    assert [t["title"] for t in by_title.json()["items"]] == ["Call the accountant"]

    by_contact = await client.get("/tasks/?search=hopper", headers=alice.headers)
    assert by_contact.json()["total"] == 1
    assert by_contact.json()["items"][0]["title"] == "Send the offer"


async def test_the_tag_filter_keeps_tasks_carrying_every_given_tag(
    client: AsyncClient, alice: Account
) -> None:
    await create_resource(client, alice, "/tasks/", {"title": "A", "tags": ["finance", "q3"]})
    await create_resource(client, alice, "/tasks/", {"title": "B", "tags": ["finance"]})
    await create_resource(client, alice, "/tasks/", {"title": "C"})

    one = await client.get("/tasks/?tag=finance", headers=alice.headers)
    both = await client.get("/tasks/?tag=finance&tag=q3", headers=alice.headers)
    unknown = await client.get("/tasks/?tag=nope", headers=alice.headers)

    assert sorted(t["title"] for t in one.json()["items"]) == ["A", "B"]
    assert one.json()["total"] == 2
    assert [t["title"] for t in both.json()["items"]] == ["A"]
    assert unknown.status_code == 200
    assert unknown.json()["total"] == 0


async def test_due_after_and_due_before_bound_a_window(client: AsyncClient, alice: Account) -> None:
    for title, due in [
        ("Before", "2026-09-01T09:00:00Z"),
        ("On the bound", "2026-09-02T00:00:00Z"),
        ("Inside", "2026-09-05T09:00:00Z"),
        ("After", "2026-09-10T00:00:00Z"),
    ]:
        await create_resource(client, alice, "/tasks/", {"title": title, "due_date": due})
    await create_resource(client, alice, "/tasks/", {"title": "Undated"})

    response = await client.get(
        "/tasks/?due_after=2026-09-02T00:00:00Z&due_before=2026-09-10T00:00:00Z",
        headers=alice.headers,
    )

    assert response.status_code == 200
    # due_after is inclusive, due_before exclusive as it always was.
    assert [t["title"] for t in response.json()["items"]] == ["On the bound", "Inside"]
    assert response.json()["total"] == 2


async def test_due_after_past_due_before_is_refused(client: AsyncClient, alice: Account) -> None:
    response = await client.get(
        "/tasks/?due_after=2026-09-10T00:00:00Z&due_before=2026-09-02T00:00:00Z",
        headers=alice.headers,
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "due_after must not be after due_before."


async def test_a_naive_due_bound_is_refused(client: AsyncClient, alice: Account) -> None:
    # Without an offset the moment is ambiguous, and it cannot be compared
    # with an aware bound: a 422, never a 500.
    mixed = await client.get(
        "/tasks/?due_after=2026-12-01T00:00:00&due_before=2026-12-08T00:00:00Z",
        headers=alice.headers,
    )
    naive = await client.get("/tasks/?due_before=2026-12-08T00:00:00", headers=alice.headers)

    assert mixed.status_code == 422
    assert naive.status_code == 422


async def test_an_unknown_task_sort_is_refused(client: AsyncClient, alice: Account) -> None:
    response = await client.get("/tasks/?sort=last_contact", headers=alice.headers)

    assert response.status_code == 422


async def test_sorting_by_priority_puts_the_most_important_first(
    client: AsyncClient, alice: Account
) -> None:
    for title, priority, due in [
        ("Low soon", 0, "2026-09-01T09:00:00Z"),
        ("High later", 2, "2026-09-09T09:00:00Z"),
        ("High undated", 2, None),
        ("High sooner", 2, "2026-09-03T09:00:00Z"),
        ("Medium", 1, "2026-09-20T09:00:00Z"),
    ]:
        await create_resource(
            client, alice, "/tasks/", {"title": title, "priority": priority, "due_date": due}
        )

    by_priority = await client.get("/tasks/?sort=priority", headers=alice.headers)
    by_due = await client.get("/tasks/", headers=alice.headers)

    assert by_priority.status_code == 200
    assert [t["title"] for t in by_priority.json()["items"]] == [
        "High sooner",
        "High later",
        "High undated",
        "Medium",
        "Low soon",
    ]
    # The default order is the due date, as before.
    assert [t["title"] for t in by_due.json()["items"]] == [
        "Low soon",
        "High sooner",
        "High later",
        "Medium",
        "High undated",
    ]


# --- Projects (#703) ---------------------------------------------------------


async def test_a_tasks_projects_can_be_set_changed_and_cleared(
    client: AsyncClient, alice: Account
) -> None:
    async def project(name: str) -> str:
        body = {"name": name, "start_date": "2026-08-01"}
        return str((await create_resource(client, alice, "/projects/", body))["id"])

    first, second = await project("Lumios"), await project("Bike app")
    task = await create_resource(
        client, alice, "/tasks/", {"title": "Ship", "project_ids": [first]}
    )
    assert task["project_ids"] == [first]

    async def patch(body: dict[str, object]) -> dict[str, object]:
        response = await client.patch(f"/tasks/{task['id']}", json=body, headers=alice.headers)
        assert response.status_code == 200, response.text
        saved: dict[str, object] = response.json()
        return saved

    moved = await patch({"project_ids": [second]})
    assert moved["project_ids"] == [second]
    assert moved["version"] == task["version"] + 1
    # Left out means left alone.
    assert (await patch({"title": "Ship it"}))["project_ids"] == [second]
    assert (await patch({"project_ids": []}))["project_ids"] == []
    await patch({"project_ids": [first, second]})
    assert (await patch({"project_ids": None}))["project_ids"] == []


async def test_a_task_cannot_join_another_users_project(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    theirs = await create_resource(
        client, bob, "/projects/", {"name": "Bob's", "start_date": "2026-08-01"}
    )
    body = {"title": "Sneak in", "project_ids": [theirs["id"]]}
    assert (await client.post("/tasks/", json=body, headers=alice.headers)).status_code == 404

    task = await create_resource(client, alice, "/tasks/", {"title": "Mine"})
    patched = await client.patch(
        f"/tasks/{task['id']}", json={"project_ids": [theirs["id"]]}, headers=alice.headers
    )
    assert patched.status_code == 404
