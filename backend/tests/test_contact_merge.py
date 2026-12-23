"""POST /contacts/{id}/merge: folding a duplicate into the contact kept (#141)."""

from datetime import UTC, datetime, timedelta
from typing import Any

from httpx2 import AsyncClient

from tests.conftest import Account, create_resource
from tests.test_cross_user_isolation import fake_object_store  # noqa: F401  (fixture)

OCCURRED_AT = (datetime.now(UTC) - timedelta(days=1)).isoformat()


async def _contact(client: AsyncClient, account: Account, **fields: Any) -> dict[str, Any]:
    return await create_resource(client, account, "/contacts/", {"name": "Ada Lovelace", **fields})


async def _merge(client: AsyncClient, account: Account, survivor_id: str, duplicate_id: str) -> Any:
    return await client.post(
        f"/contacts/{survivor_id}/merge",
        json={"duplicate_id": duplicate_id},
        headers=account.headers,
    )


async def _get(client: AsyncClient, account: Account, path: str) -> dict[str, Any]:
    response = await client.get(path, headers=account.headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_everything_on_the_duplicate_moves_to_the_survivor(
    client: AsyncClient, alice: Account
) -> None:
    survivor = await _contact(client, alice)
    duplicate = await _contact(client, alice)
    dup_id, keep_id = duplicate["id"], survivor["id"]

    deal = await create_resource(client, alice, "/deals/", {"title": "Deal", "contact_id": dup_id})
    task = await create_resource(client, alice, "/tasks/", {"title": "Task", "contact_id": dup_id})
    capture = await create_resource(client, alice, "/captures/", {"raw": "Ada Lovelace"})
    converted = await client.post(
        f"/captures/{capture['id']}/convert",
        json={"contact_id": dup_id},
        headers=alice.headers,
    )
    assert converted.status_code == 201, converted.text
    only_dup = await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Call", "occurred_at": OCCURRED_AT, "contact_ids": [dup_id]},
    )
    both = await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Meeting", "occurred_at": OCCURRED_AT, "contact_ids": [keep_id, dup_id]},
    )
    project = await create_resource(
        client,
        alice,
        "/projects/",
        {"name": "Engine", "start_date": "2026-08-01", "contact_ids": [dup_id]},
    )
    document = await client.post(
        "/documents/",
        data={"title": "NDA", "tags": "[]", "contact_ids": f'["{dup_id}"]'},
        files={"file": ("nda.txt", b"nda\n", "text/plain")},
        headers=alice.headers,
    )
    assert document.status_code == 201, document.text

    response = await _merge(client, alice, keep_id, dup_id)
    assert response.status_code == 200, response.text
    assert response.json()["id"] == keep_id

    assert (await _get(client, alice, f"/deals/{deal['id']}"))["contact_id"] == keep_id
    assert (await _get(client, alice, f"/tasks/{task['id']}"))["contact_id"] == keep_id
    assert (await _get(client, alice, f"/captures/{capture['id']}"))["contact_id"] == keep_id
    assert (await _get(client, alice, f"/interactions/{only_dup['id']}"))["contact_ids"] == [
        keep_id
    ]
    assert (await _get(client, alice, f"/interactions/{both['id']}"))["contact_ids"] == [keep_id]
    assert (await _get(client, alice, f"/projects/{project['id']}"))["contact_ids"] == [keep_id]
    doc_id = document.json()["id"]
    assert (await _get(client, alice, f"/documents/{doc_id}"))["contact_ids"] == [keep_id]

    timeline = await _get(client, alice, f"/contacts/{keep_id}/timeline")
    kinds = {item["item_type"] for item in timeline["items"]}
    assert {"interaction", "deal", "task", "document"} <= kinds


async def test_blanks_are_filled_and_the_survivors_own_values_kept(
    client: AsyncClient, alice: Account
) -> None:
    survivor = await _contact(
        client, alice, email="ada@work.example", tags=["vip", "math"], city="London"
    )
    duplicate = await _contact(
        client,
        alice,
        email="ada@old.example",
        phone="+44 20 1234",
        city="Somerset",
        tags=["math", "poet"],
    )

    response = await _merge(client, alice, survivor["id"], duplicate["id"])

    assert response.status_code == 200, response.text
    merged = response.json()
    assert merged["email"] == "ada@work.example"
    assert merged["city"] == "London"
    assert merged["phone"] == "+44 20 1234"
    assert merged["tags"] == ["vip", "math", "poet"]


async def test_the_rate_is_taken_as_a_pair_or_not_at_all(
    client: AsyncClient, alice: Account
) -> None:
    rated = {"known_day_rate": "800.00", "rate_currency": "EUR"}
    bare = await _contact(client, alice)
    has_rate = await _contact(client, alice, **rated)
    other_rate = await _contact(client, alice, known_day_rate="900.00", rate_currency="CHF")

    filled = (await _merge(client, alice, bare["id"], has_rate["id"])).json()
    assert (filled["known_day_rate"], filled["rate_currency"]) == ("800.00", "EUR")

    kept = (await _merge(client, alice, bare["id"], other_rate["id"])).json()
    assert (kept["known_day_rate"], kept["rate_currency"]) == ("800.00", "EUR")


async def test_emails_and_phones_are_merged_as_a_set(client: AsyncClient, alice: Account) -> None:
    survivor = await _contact(
        client, alice, email_secondary="ada@x.example", phone="+44 1", phone_secondary="+44 2"
    )
    duplicate = await _contact(
        client, alice, email=" ADA@x.example", email_secondary="ada@y.example", phone="+44 3"
    )

    merged = (await _merge(client, alice, survivor["id"], duplicate["id"])).json()

    # The address both have is not doubled, the one only the duplicate has is kept.
    assert (merged["email"], merged["email_secondary"]) == ("ada@y.example", "ada@x.example")
    # No free slot: the survivor's own numbers stay as they are.
    assert (merged["phone"], merged["phone_secondary"]) == ("+44 1", "+44 2")


async def test_googles_deleted_marker_is_not_copied_to_the_survivor(
    client: AsyncClient, alice: Account
) -> None:
    survivor = await _contact(client, alice, tags=["math"])
    duplicate = await _contact(client, alice, tags=["google-deleted", "poet"])

    merged = (await _merge(client, alice, survivor["id"], duplicate["id"])).json()

    assert merged["tags"] == ["math", "poet"]


async def test_moved_records_get_a_new_version_and_a_history_entry(
    client: AsyncClient, alice: Account
) -> None:
    survivor = await _contact(client, alice)
    duplicate = await _contact(client, alice)
    keep_id, dup_id = survivor["id"], duplicate["id"]
    deal = await create_resource(client, alice, "/deals/", {"title": "Deal", "contact_id": dup_id})
    call = await create_resource(
        client,
        alice,
        "/interactions/",
        {"subject": "Call", "occurred_at": OCCURRED_AT, "contact_ids": [dup_id]},
    )

    assert (await _merge(client, alice, keep_id, dup_id)).status_code == 200

    # A form opened before the merge would put the deal back on the duplicate.
    stale = await client.patch(
        f"/deals/{deal['id']}",
        json={"contact_id": dup_id, "version": deal["version"]},
        headers=alice.headers,
    )
    assert stale.status_code == 409, stale.text
    stale_call = await client.patch(
        f"/interactions/{call['id']}",
        json={"contact_ids": [dup_id], "version": call["version"]},
        headers=alice.headers,
    )
    assert stale_call.status_code == 409, stale_call.text

    deal_history = (await _get(client, alice, f"/history/deal/{deal['id']}"))["items"]
    assert deal_history[0]["changes"]["contact_id"] == {"old": dup_id, "new": keep_id}
    call_history = (await _get(client, alice, f"/history/interaction/{call['id']}"))["items"]
    assert call_history[0]["changes"]["contact_ids"] == {"old": [dup_id], "new": [keep_id]}


async def test_the_duplicate_is_archived_and_both_sides_have_history(
    client: AsyncClient, alice: Account
) -> None:
    survivor = await _contact(client, alice)
    duplicate = await _contact(client, alice, phone="+44 20 1234")

    assert (await _merge(client, alice, survivor["id"], duplicate["id"])).status_code == 200

    archived = await _get(client, alice, f"/contacts/{duplicate['id']}")
    assert archived["archived_at"] is not None

    kept = (await _get(client, alice, f"/history/contact/{survivor['id']}"))["items"]
    assert kept[0]["action"] == "update"
    assert kept[0]["changes"]["phone"] == {"old": None, "new": "+44 20 1234"}
    gone = (await _get(client, alice, f"/history/contact/{duplicate['id']}"))["items"]
    assert gone[0]["action"] == "archive"


async def test_a_merge_that_fills_nothing_leaves_no_update_entry(
    client: AsyncClient, alice: Account
) -> None:
    survivor = await _contact(client, alice)
    duplicate = await _contact(client, alice)

    assert (await _merge(client, alice, survivor["id"], duplicate["id"])).status_code == 200

    history = (await _get(client, alice, f"/history/contact/{survivor['id']}"))["items"]
    assert [entry["action"] for entry in history if entry["action"] == "update"] == []


async def test_a_contact_cannot_be_merged_into_itself(client: AsyncClient, alice: Account) -> None:
    contact = await _contact(client, alice)

    assert (await _merge(client, alice, contact["id"], contact["id"])).status_code == 422


async def test_an_archived_contact_on_either_side_is_refused(
    client: AsyncClient, alice: Account
) -> None:
    live = await _contact(client, alice)
    archived = await _contact(client, alice)
    assert (
        await client.post(f"/contacts/{archived['id']}/archive", headers=alice.headers)
    ).status_code == 200

    assert (await _merge(client, alice, live["id"], archived["id"])).status_code == 409
    assert (await _merge(client, alice, archived["id"], live["id"])).status_code == 409


async def test_an_unknown_contact_on_either_side_is_a_404(
    client: AsyncClient, alice: Account
) -> None:
    contact = await _contact(client, alice)
    missing = "00000000-0000-0000-0000-000000000001"

    assert (await _merge(client, alice, contact["id"], missing)).status_code == 404
    assert (await _merge(client, alice, missing, contact["id"])).status_code == 404


async def test_the_interval_fills_a_blank_but_not_a_stopped_survivor(
    client: AsyncClient, alice: Account
) -> None:
    blank = await _contact(client, alice)
    with_interval = await _contact(client, alice, keep_in_touch_days=60)
    merged = await _merge(client, alice, blank["id"], with_interval["id"])
    assert merged.json()["keep_in_touch_days"] == 60

    stopped = await _contact(client, alice)
    await client.post(f"/keep-in-touch/{stopped['id']}/stop", headers=alice.headers)
    other = await _contact(client, alice, keep_in_touch_days=60)
    kept = await _merge(client, alice, stopped["id"], other["id"])
    assert kept.json()["keep_in_touch_days"] is None
    assert kept.json()["keep_in_touch_stopped_on"] is not None


async def test_the_snooze_and_stop_dates_are_not_copied(
    client: AsyncClient, alice: Account
) -> None:
    survivor = await _contact(client, alice)
    duplicate = await _contact(client, alice, keep_in_touch_days=60)
    await client.post(f"/keep-in-touch/{duplicate['id']}/snooze", headers=alice.headers)
    merged = await _merge(client, alice, survivor["id"], duplicate["id"])
    assert merged.json()["keep_in_touch_days"] == 60
    assert merged.json()["keep_in_touch_snoozed_until"] is None
    assert merged.json()["keep_in_touch_stopped_on"] is None
