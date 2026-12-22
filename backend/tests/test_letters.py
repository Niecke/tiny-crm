"""Letters on a deal (#535): draft, edit, send, duplicate, download, delete."""

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pymupdf
import pytest
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import LetterSender
from app.letter_pdf import LetterRenderError
from app.main import app
from app.models import Deal, DealStageEvent, Interaction, Task
from app.models.letter import Letter
from app.models.letter_sender import CompanySettings, UserLetterSender
from app.routers import letters as letters_router
from app.routers.briefing import current_time
from tests.conftest import Account, create_resource, erase

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clock() -> Any:
    app.dependency_overrides[current_time] = lambda: NOW
    yield
    app.dependency_overrides.pop(current_time, None)


async def _deal(
    client: AsyncClient,
    account: Account,
    *,
    stage: str = "draft",
    organization: dict[str, Any] | None = None,
    contact: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"title": "Cloud outreach", "stage": stage}
    if organization is not None:
        payload["organization_id"] = (
            await create_resource(client, account, "/organizations/", organization)
        )["id"]
    if contact is not None:
        payload["contact_id"] = (await create_resource(client, account, "/contacts/", contact))[
            "id"
        ]
    return await create_resource(client, account, "/deals/", payload)


async def _letter(client: AsyncClient, account: Account, deal: dict[str, Any]) -> dict[str, Any]:
    return await create_resource(client, account, "/letters/", {"deal_id": deal["id"]})


async def _fill(
    client: AsyncClient, account: Account, letter: dict[str, Any], **fields: Any
) -> dict[str, Any]:
    fields.setdefault("subject", "Zweiter Blick")
    response = await client.patch(
        f"/letters/{letter['id']}",
        json={"version": letter["version"], **fields},
        headers=account.headers,
    )
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


# --- Prefill -------------------------------------------------------------------


async def test_a_draft_without_organization_or_contact_has_the_neutral_text(
    client: AsyncClient, alice: Account
) -> None:
    letter = await _letter(client, alice, await _deal(client, alice))
    assert letter["recipient_company"] == ""
    assert letter["recipient_contact"] is None
    assert letter["language"] is None
    assert letter["sent_on"] is None
    assert letter["deal_title"] == "Cloud outreach"
    assert letter["body"] == ("Sehr geehrte Damen und Herren,\n\n\n\nMit besten Grüßen aus Wien,")
    assert "{" not in letter["body"]


async def test_a_draft_takes_the_company_and_the_address_of_the_contact(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(
        client,
        alice,
        organization={"name": "Musterfirma GmbH", "address": "Zentrale 1\n1100 Wien"},
        contact={
            "name": "Erika Muster",
            "street": "Musterstraße 12",
            "postal_code": "1010",
            "city": "Wien",
        },
    )
    letter = await _letter(client, alice, deal)
    assert letter["recipient_company"] == "Musterfirma GmbH"
    assert letter["recipient_contact"] == "z. H. Erika Muster"
    assert letter["recipient_address"] == "Musterstraße 12"
    assert letter["recipient_city"] == "1010 Wien"


async def test_a_prefill_is_one_line_and_not_longer_than_a_line_may_be(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(
        client,
        alice,
        organization={"name": "O" * 400},
        contact={"name": "Erika\nMuster", "street": "Musterstraße 12\nTop 3", "city": "Wien"},
    )
    letter = await _letter(client, alice, deal)
    assert letter["recipient_address"] == "Musterstraße 12 Top 3"
    assert letter["recipient_contact"] == "z. H. Erika Muster"
    assert len(letter["recipient_company"]) == 300
    filled = await _fill(client, alice, letter, subject="Hallo")
    assert filled["recipient_address"] == "Musterstraße 12 Top 3"


async def test_a_draft_splits_the_one_line_address_of_the_organization(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(
        client, alice, organization={"name": "Foo GmbH", "address": "Hauptstr. 1, 1010 Wien"}
    )
    letter = await _letter(client, alice, deal)
    assert letter["recipient_address"] == "Hauptstr. 1"
    assert letter["recipient_city"] == "1010 Wien"
    assert letter["recipient_contact"] is None


async def test_a_draft_for_an_english_contact_is_english(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(
        client,
        alice,
        organization={"name": "Foo Ltd"},
        contact={"name": "Jane Roe", "preferred_language": "en"},
    )
    letter = await _letter(client, alice, deal)
    assert letter["language"] == "en"
    assert letter["recipient_contact"] == "Attn. Jane Roe"
    assert letter["body"] == "Dear Sir or Madam,\n\n\n\nBest regards,"


# --- Create ----------------------------------------------------------------------


async def test_a_letter_can_be_started_on_a_deal_in_lead_too(
    client: AsyncClient, alice: Account
) -> None:
    await _letter(client, alice, await _deal(client, alice, stage="lead"))


@pytest.mark.parametrize("stage", ["won", "lost"])
async def test_no_letter_is_started_on_a_decided_deal(
    client: AsyncClient, alice: Account, stage: str
) -> None:
    deal = await _deal(client, alice, stage=stage)
    response = await client.post("/letters/", json={"deal_id": deal["id"]}, headers=alice.headers)
    assert response.status_code == 409


async def test_no_letter_is_started_on_an_archived_deal(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(client, alice)
    await client.post(f"/deals/{deal['id']}/archive", headers=alice.headers)
    response = await client.post("/letters/", json={"deal_id": deal["id"]}, headers=alice.headers)
    assert response.status_code == 409


@pytest.mark.parametrize("where", ["organization", "contact"])
async def test_no_letter_is_started_for_somebody_who_must_not_be_contacted(
    client: AsyncClient, alice: Account, where: str
) -> None:
    if where == "organization":
        deal = await _deal(client, alice, organization={"name": "Foo", "do_not_contact": True})
    else:
        deal = await _deal(client, alice, contact={"name": "Max", "do_not_contact": True})
    response = await client.post("/letters/", json={"deal_id": deal["id"]}, headers=alice.headers)
    assert response.status_code == 409
    assert "do not contact" in response.json()["detail"]


async def test_the_letters_of_a_deal_are_listed_newest_first(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(client, alice)
    other = await _deal(client, alice)
    first = await _letter(client, alice, deal)
    second = await _letter(client, alice, deal)
    await _letter(client, alice, other)
    page = (
        await client.get("/letters/", params={"deal_id": deal["id"]}, headers=alice.headers)
    ).json()
    assert page["total"] == 2
    assert [i["id"] for i in page["items"]] == [second["id"], first["id"]]


async def test_imported_letters_of_one_run_are_listed_by_their_own_dates(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    deal = await _deal(client, alice)
    async with session_factory() as session:
        for day in (date(2026, 3, 1), date(2026, 9, 1), date(2026, 6, 1)):
            session.add(
                Letter(
                    user_id=alice.id,
                    deal_id=UUID(deal["id"]),
                    recipient_company="Foo",
                    subject="s",
                    body="b",
                    letter_date=day,
                    sent_on=day,
                )
            )
        await session.commit()  # one transaction: one created_at for all three
    page = (
        await client.get("/letters/", params={"deal_id": deal["id"]}, headers=alice.headers)
    ).json()
    assert [i["sent_on"] for i in page["items"]] == ["2026-09-01", "2026-06-01", "2026-03-01"]


# --- Edit ------------------------------------------------------------------------


async def test_a_save_keeps_the_changes_and_moves_the_version(
    client: AsyncClient, alice: Account
) -> None:
    letter = await _letter(client, alice, await _deal(client, alice))
    saved = await _fill(
        client,
        alice,
        letter,
        subject="  Neuer Betreff ",
        qr_url="https://example.com/call",
        letter_date="2026-12-24",
        language="en",
        qr_code=False,
    )
    assert saved["subject"] == "Neuer Betreff"
    assert saved["qr_url"] == "https://example.com/call"
    assert saved["letter_date"] == "2026-12-24"
    assert saved["qr_code"] is False
    assert saved["version"] == letter["version"] + 1


async def test_saving_from_an_outdated_copy_is_refused(client: AsyncClient, alice: Account) -> None:
    letter = await _letter(client, alice, await _deal(client, alice))
    await _fill(client, alice, letter)
    response = await client.patch(
        f"/letters/{letter['id']}",
        json={"version": letter["version"], "subject": "Anders"},
        headers=alice.headers,
    )
    assert response.status_code == 409
    assert "reload" in response.json()["detail"]


@pytest.mark.parametrize(
    "fields",
    [
        {"subject": "Zwei\nZeilen"},
        {"recipient_company": "A\rB"},
        {"recipient_city": "x" * 301},
        {"body": "x" * 20_001},
        {"qr_url": "ftp://example.com"},
        {"language": "fr"},
        {"subject": None},
        {"body": None},
        {"qr_code": None},
        {"subject": "Eins\u2028Zwei"},
        {"subject": "Eins\x0bZwei"},
    ],
)
async def test_a_value_that_would_break_the_file_is_refused(
    client: AsyncClient, alice: Account, fields: dict[str, Any]
) -> None:
    letter = await _letter(client, alice, await _deal(client, alice))
    response = await client.patch(f"/letters/{letter['id']}", json=fields, headers=alice.headers)
    assert response.status_code == 422


async def test_blank_optional_fields_are_stored_as_nothing(
    client: AsyncClient, alice: Account
) -> None:
    letter = await _letter(client, alice, await _deal(client, alice))
    saved = await _fill(client, alice, letter, recipient_contact="   ", qr_url="")
    assert saved["recipient_contact"] is None
    assert saved["qr_url"] is None


# --- Send --------------------------------------------------------------------------


async def _ready(client: AsyncClient, alice: Account, deal: dict[str, Any]) -> dict[str, Any]:
    letter = await _letter(client, alice, deal)
    return await _fill(
        client,
        alice,
        letter,
        recipient_company="Foo GmbH",
        body="Sehr geehrte Damen und Herren,\n\nText\n\nMit besten Grüßen",
    )


async def _send(client: AsyncClient, account: Account, letter: dict[str, Any], **body: Any) -> Any:
    return await client.post(
        f"/letters/{letter['id']}/send",
        json={"version": letter["version"], **body},
        headers=account.headers,
    )


async def test_sending_freezes_the_letter_logs_the_interaction_and_moves_the_deal(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    deal = await _deal(
        client, alice, organization={"name": "Foo GmbH"}, contact={"name": "Erika Muster"}
    )
    letter = await _ready(client, alice, deal)

    response = await _send(client, alice, letter)
    assert response.status_code == 200, response.text
    sent = response.json()
    assert sent["sent_on"] == "2026-12-21"
    assert sent["letter_date"] == "2026-12-21"
    assert sent["interaction_id"] is not None

    interaction = (
        await client.get(f"/interactions/{sent['interaction_id']}", headers=alice.headers)
    ).json()
    assert interaction["kind"] == "letter"
    assert interaction["direction"] == "outbound"
    assert interaction["done"] is True
    assert interaction["subject"] == "Zweiter Blick"
    assert interaction["deal_ids"] == [deal["id"]]
    assert interaction["contact_ids"] == [deal["contact_id"]]
    assert interaction["organization_ids"] == [deal["organization_id"]]
    assert interaction["occurred_at"].startswith("2026-12-21T10:00:00")

    moved = (await client.get(f"/deals/{deal['id']}", headers=alice.headers)).json()
    assert moved["stage"] == "lead"
    async with session_factory() as session:
        events = await session.scalars(
            select(DealStageEvent).where(DealStageEvent.deal_id == UUID(deal["id"]))
        )
        assert [(e.from_stage, e.to_stage) for e in events] == [(None, "draft"), ("draft", "lead")]


async def test_an_earlier_sent_date_is_logged_at_noon_local_time(
    client: AsyncClient, alice: Account
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    sent = (await _send(client, alice, letter, sent_on="2026-12-18")).json()
    assert sent["sent_on"] == "2026-12-18"
    interaction = (
        await client.get(f"/interactions/{sent['interaction_id']}", headers=alice.headers)
    ).json()
    assert interaction["occurred_at"].startswith("2026-12-18T11:00:00")


async def test_a_letter_date_that_was_set_is_kept(client: AsyncClient, alice: Account) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    letter = await _fill(client, alice, letter, letter_date="2026-12-24")
    sent = (await _send(client, alice, letter)).json()
    assert sent["letter_date"] == "2026-12-24"
    assert sent["sent_on"] == "2026-12-21"


async def test_sending_can_schedule_a_follow_up(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    sent = (await _send(client, alice, letter, follow_up_days=10)).json()
    async with session_factory() as session:
        tasks = (await session.scalars(select(Task))).all()
    assert len(tasks) == 1
    assert str(tasks[0].interaction_id) == sent["interaction_id"]


async def test_an_interaction_already_logged_for_that_day_is_reused(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    deal = await _deal(client, alice)
    logged = await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "letter",
            "subject": "Brief an Foo",
            "occurred_at": "2026-12-18T09:30:00+01:00",
            "done": True,
            "deal_ids": [deal["id"]],
        },
    )
    letter = await _ready(client, alice, deal)
    sent = (await _send(client, alice, letter, sent_on="2026-12-18")).json()
    assert sent["interaction_id"] == logged["id"]
    async with session_factory() as session:
        assert len((await session.scalars(select(Interaction))).all()) == 1


async def test_a_draft_deal_moves_to_lead_when_an_interaction_is_reused(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(client, alice)
    assert deal["stage"] == "draft"
    await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "letter",
            "direction": "outbound",
            "subject": "Brief an Foo",
            "occurred_at": "2026-12-18T09:30:00+01:00",
            "done": True,
            "deal_ids": [deal["id"]],
        },
    )
    letter = await _ready(client, alice, deal)
    await _send(client, alice, letter, sent_on="2026-12-18")
    assert (await client.get(f"/deals/{deal['id']}", headers=alice.headers)).json()[
        "stage"
    ] == "lead"


async def test_only_the_deal_of_the_letter_moves_when_an_interaction_is_reused(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(client, alice)
    other = await _deal(client, alice)
    logged = await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "letter",
            "direction": "outbound",
            "subject": "Brief an Foo",
            "occurred_at": "2026-12-18T09:30:00+01:00",
            "done": True,
            "deal_ids": [deal["id"]],
        },
    )
    # Linked to a second, still drafted deal after the fact: nothing is sent for it.
    response = await client.patch(
        f"/interactions/{logged['id']}",
        json={"version": logged["version"], "deal_ids": [deal["id"], other["id"]]},
        headers=alice.headers,
    )
    assert response.status_code == 200, response.text
    letter = await _ready(client, alice, deal)
    await _send(client, alice, letter, sent_on="2026-12-18")
    stage = (await client.get(f"/deals/{other['id']}", headers=alice.headers)).json()["stage"]
    assert stage == "draft"


async def test_a_follow_up_is_scheduled_when_an_interaction_is_reused(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    deal = await _deal(client, alice)
    logged = await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "letter",
            "subject": "Brief an Foo",
            "occurred_at": "2026-12-18T09:30:00+01:00",
            "done": True,
            "deal_ids": [deal["id"]],
        },
    )
    letter = await _ready(client, alice, deal)
    sent = (await _send(client, alice, letter, sent_on="2026-12-18", follow_up_days=10)).json()
    assert sent["interaction_id"] == logged["id"]
    async with session_factory() as session:
        tasks = (await session.scalars(select(Task))).all()
    assert len(tasks) == 1
    assert str(tasks[0].interaction_id) == logged["id"]
    assert str(tasks[0].deal_id) == deal["id"]
    assert tasks[0].due_date is not None
    assert tasks[0].due_date.date() == date(2026, 12, 28)


async def test_one_interaction_is_not_used_for_two_letters(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    deal = await _deal(client, alice)
    first = await _ready(client, alice, deal)
    second = await _ready(client, alice, deal)
    one = (await _send(client, alice, first)).json()
    two = (await _send(client, alice, second)).json()
    assert one["interaction_id"] != two["interaction_id"]


@pytest.mark.parametrize("blank", ["recipient_company", "subject", "body"])
async def test_a_letter_with_a_blank_field_is_not_sent(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
    blank: str,
) -> None:
    deal = await _deal(client, alice)
    letter = await _ready(client, alice, deal)
    letter = await _fill(client, alice, letter, **{blank: "   "})
    response = await _send(client, alice, letter)
    assert response.status_code == 422
    async with session_factory() as session:
        assert (await session.scalars(select(Interaction))).all() == []
        assert (await session.get(Deal, UUID(deal["id"]))).stage == "draft"  # type: ignore[union-attr]


async def test_a_sent_date_in_the_future_is_refused(client: AsyncClient, alice: Account) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    response = await _send(client, alice, letter, sent_on="2026-12-22")
    assert response.status_code == 422


async def test_a_second_send_gives_409_and_logs_nothing_more(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    assert (await _send(client, alice, letter)).status_code == 200
    again = await client.post(f"/letters/{letter['id']}/send", json={}, headers=alice.headers)
    assert again.status_code == 409
    async with session_factory() as session:
        assert len((await session.scalars(select(Interaction))).all()) == 1


async def test_sending_from_an_outdated_copy_is_refused(
    client: AsyncClient, alice: Account
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    stale = {**letter, "version": letter["version"] - 1}
    assert (await _send(client, alice, stale)).status_code == 409


async def test_nothing_is_written_when_a_step_of_the_send_fails(
    client: AsyncClient,
    alice: Account,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deal = await _deal(client, alice)
    letter = await _ready(client, alice, deal)

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("app.routers.letters.find_letter_interaction", boom)
    with pytest.raises(RuntimeError):
        await _send(client, alice, letter)
    async with session_factory() as session:
        assert (await session.get(Letter, UUID(letter["id"]))).sent_on is None  # type: ignore[union-attr]
        assert (await session.scalars(select(Interaction))).all() == []


async def test_a_sent_letter_is_read_only(client: AsyncClient, alice: Account) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    sent = (await _send(client, alice, letter)).json()
    response = await client.patch(
        f"/letters/{letter['id']}",
        json={"subject": "Nachträglich", "version": sent["version"]},
        headers=alice.headers,
    )
    assert response.status_code == 409
    assert (await client.get(f"/letters/{letter['id']}", headers=alice.headers)).json()[
        "subject"
    ] == "Zweiter Blick"


async def test_an_archived_deal_blocks_editing_and_sending(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(client, alice)
    letter = await _ready(client, alice, deal)
    await client.post(f"/deals/{deal['id']}/archive", headers=alice.headers)
    assert (await _send(client, alice, letter)).status_code == 409
    patch = await client.patch(
        f"/letters/{letter['id']}", json={"subject": "x"}, headers=alice.headers
    )
    assert patch.status_code == 409


# --- Duplicate, download, delete ---------------------------------------------------


async def test_a_duplicate_is_a_new_draft_without_the_state_of_the_sending(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(client, alice)
    letter = await _ready(client, alice, deal)
    letter = await _fill(client, alice, letter, letter_date="2026-12-20", qr_url="https://x.at")
    sent = (await _send(client, alice, letter)).json()

    response = await client.post(f"/letters/{letter['id']}/duplicate", headers=alice.headers)
    assert response.status_code == 201, response.text
    copy = response.json()
    assert copy["id"] != sent["id"]
    assert copy["deal_id"] == deal["id"]
    assert copy["subject"] == sent["subject"]
    assert copy["body"] == sent["body"]
    assert copy["qr_url"] == "https://x.at"
    for cleared in ("sent_on", "letter_date", "interaction_id", "source_file"):
        assert copy[cleared] is None
    assert (
        await client.patch(f"/letters/{copy['id']}", json={"subject": "Neu"}, headers=alice.headers)
    ).status_code == 200


async def test_the_download_is_a_letter_file_the_parser_reads_back(
    client: AsyncClient, alice: Account
) -> None:
    from app.letters import parse_letter

    letter = await _ready(client, alice, await _deal(client, alice))
    letter = await _fill(client, alice, letter, letter_date="2026-12-20")
    response = await client.get(f"/letters/{letter['id']}/markdown", headers=alice.headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert (
        response.headers["content-disposition"] == 'attachment; filename="2026-12-20_foo_gmbh.md"'
    )
    parsed = parse_letter(response.text)
    assert parsed.recipient_company == "Foo GmbH"
    assert parsed.letter_date == date(2026, 12, 20)
    assert parsed.body.endswith("Mit besten Grüßen")


async def test_a_draft_or_a_sent_letter_can_be_deleted_and_its_interaction_stays(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(client, alice)
    draft = await _letter(client, alice, deal)
    assert (
        await client.delete(f"/letters/{draft['id']}", headers=alice.headers)
    ).status_code == 204

    letter = await _ready(client, alice, deal)
    sent = (await _send(client, alice, letter)).json()
    assert (
        await client.delete(f"/letters/{letter['id']}", headers=alice.headers)
    ).status_code == 204
    kept = await client.get(f"/interactions/{sent['interaction_id']}", headers=alice.headers)
    assert kept.status_code == 200
    page = (await client.get("/letters/", headers=alice.headers)).json()
    assert page["total"] == 0


async def test_deleting_the_interaction_leaves_the_letter_sent(
    client: AsyncClient, alice: Account
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    sent = (await _send(client, alice, letter)).json()
    assert (
        await erase(client, alice, f"/interactions/{sent['interaction_id']}")
    ).status_code == 204
    after = (await client.get(f"/letters/{letter['id']}", headers=alice.headers)).json()
    assert after["sent_on"] == "2026-12-21"
    assert after["interaction_id"] is None


async def test_erasing_the_deal_erases_its_letters(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    deal = await _deal(client, alice)
    await _ready(client, alice, deal)
    assert (await erase(client, alice, f"/deals/{deal['id']}")).status_code == 204
    async with session_factory() as session:
        assert (await session.scalars(select(Letter))).all() == []


# --- Ownership -----------------------------------------------------------------------


async def test_another_users_letter_and_deal_are_not_found(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    deal = await _deal(client, alice)
    letter = await _ready(client, alice, deal)
    own = f"/letters/{letter['id']}"
    calls = [
        client.post("/letters/", json={"deal_id": deal["id"]}, headers=bob.headers),
        client.get(own, headers=bob.headers),
        client.get(f"{own}/markdown", headers=bob.headers),
        client.patch(own, json={"subject": "x"}, headers=bob.headers),
        client.post(f"{own}/send", json={}, headers=bob.headers),
        client.post(f"{own}/duplicate", headers=bob.headers),
        client.delete(own, headers=bob.headers),
    ]
    for call in calls:
        assert (await call).status_code == 404
    assert (await client.get("/letters/", headers=bob.headers)).json()["total"] == 0


async def test_every_route_needs_a_login(client: AsyncClient) -> None:
    any_id = "00000000-0000-0000-0000-000000000000"
    calls = [
        client.get("/letters/"),
        client.post("/letters/", json={"deal_id": any_id}),
        client.get(f"/letters/{any_id}"),
        client.get(f"/letters/{any_id}/markdown"),
        client.patch(f"/letters/{any_id}", json={}),
        client.post(f"/letters/{any_id}/send", json={}),
        client.post(f"/letters/{any_id}/duplicate"),
        client.delete(f"/letters/{any_id}"),
    ]
    for call in calls:
        assert (await call).status_code == 401


async def test_no_second_follow_up_when_the_reused_interaction_has_one(
    client: AsyncClient, alice: Account, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    deal = await _deal(client, alice)
    logged = await create_resource(
        client,
        alice,
        "/interactions/",
        {
            "kind": "letter",
            "subject": "Brief an Foo",
            "occurred_at": "2026-12-18T09:30:00+01:00",
            "done": True,
            "deal_ids": [deal["id"]],
            "follow_up_days": 10,
        },
    )
    letter = await _ready(client, alice, deal)
    sent = (await _send(client, alice, letter, sent_on="2026-12-18", follow_up_days=10)).json()
    assert sent["interaction_id"] == logged["id"]
    async with session_factory() as session:
        assert len((await session.scalars(select(Task))).all()) == 1


async def test_a_draft_is_listed_by_the_day_it_was_created(
    client: AsyncClient, alice: Account
) -> None:
    deal = await _deal(client, alice)
    sent = await _ready(client, alice, deal)
    await _send(client, alice, sent, sent_on="2026-12-18")
    draft = await _letter(client, alice, deal)
    await _fill(client, alice, draft, letter_date="2026-12-01")
    items = (await client.get(f"/letters/?deal_id={deal['id']}", headers=alice.headers)).json()[
        "items"
    ]
    assert [i["id"] for i in items][0] == draft["id"]


# --- PDF (#536) -----------------------------------------------------------------------

_SENDER = LetterSender(
    firma="Beispiel GmbH",
    inhaber="Erika Mustermann",
    adresse_zeile1="Musterweg 1",
    adresse_zeile2="1010 Wien",
    ort_kurz="1010 Wien",
    email="office@beispiel.example",
    web="beispiel.example",
    gisa="00000000",
    fn="FN 000000 a",
    gericht="Handelsgericht Wien",
    tagline="Beratung und Software",
    rolle="Geschäftsführung",
    termin_url="https://beispiel.example/termin",
)


async def _fill_in_company(client: AsyncClient, root: Account, **fields: Any) -> None:
    body = _SENDER.model_dump(exclude={"inhaber", "rolle", "email", "termin_url"})
    response = await client.put("/admin/company", json={**body, **fields}, headers=root.headers)
    assert response.status_code == 200, response.text


async def _fill_in_sender(client: AsyncClient, account: Account, **fields: Any) -> None:
    body = _SENDER.model_dump(include={"inhaber", "rolle", "email", "termin_url"})
    response = await client.put(
        "/users/me/letter-sender", json={**body, **fields}, headers=account.headers
    )
    assert response.status_code == 200, response.text


@pytest.fixture
async def sender(session_factory: async_sessionmaker[AsyncSession], alice: Account) -> LetterSender:
    """The company data and Alice's own, as `_SENDER` has them."""
    personal = {"inhaber", "rolle", "email", "termin_url"}
    async with session_factory() as session:
        session.add(CompanySettings(id=1, **_SENDER.model_dump(exclude=personal)))
        session.add(UserLetterSender(user_id=alice.id, **_SENDER.model_dump(include=personal)))
        await session.commit()
    return _SENDER


async def _pdf_text(client: AsyncClient, account: Account, letter_id: str) -> str:
    response = await client.get(f"/letters/{letter_id}/pdf", headers=account.headers)
    assert response.status_code == 200, response.text
    with pymupdf.open(stream=response.content, filetype="pdf") as doc:
        return " ".join("".join(str(page.get_text()) for page in doc).split())


async def test_each_users_pdf_carries_the_company_and_their_own_name(
    client: AsyncClient, alice: Account, bob: Account, root: Account
) -> None:
    await _fill_in_company(client, root)
    await _fill_in_sender(client, alice, inhaber="Alice Ahorn", rolle="Inhaberin")
    await _fill_in_sender(
        client, bob, inhaber="Bob Birke", rolle="Techniker", email="bob@beispiel.example"
    )
    texts = {}
    for account in (alice, bob):
        letter = await _ready(client, account, await _deal(client, account))
        texts[account.id] = await _pdf_text(client, account, letter["id"])
    for text in texts.values():
        assert _SENDER.firma in text
    assert "Alice Ahorn" in texts[alice.id] and "Inhaberin" in texts[alice.id]
    assert "Bob Birke" not in texts[alice.id]
    assert "Bob Birke" in texts[bob.id] and "bob@beispiel.example" in texts[bob.id]
    assert "Alice Ahorn" not in texts[bob.id]
    # No company owner is set: the footer names nobody, least of all the signer.
    for text in texts.values():
        assert "Inhaber:" not in text


async def test_the_footer_names_the_company_owner_not_the_signer(
    client: AsyncClient, bob: Account, root: Account
) -> None:
    await _fill_in_company(client, root, firmeninhaber="Erika Eigner")
    await _fill_in_sender(client, bob, inhaber="Bob Birke")
    letter = await _ready(client, bob, await _deal(client, bob))
    text = await _pdf_text(client, bob, letter["id"])
    assert "Inhaber: Erika Eigner · FN 000000 a" in text
    assert "Inhaber: Bob Birke" not in text


async def test_a_notice_of_the_company_is_printed_instead_of_the_default(
    client: AsyncClient, alice: Account, root: Account
) -> None:
    await _fill_in_company(client, root, datenschutz_hinweis="Unser eigener Hinweistext.")
    await _fill_in_sender(client, alice)
    letter = await _ready(client, alice, await _deal(client, alice))
    text = await _pdf_text(client, alice, letter["id"])
    assert "Unser eigener Hinweistext." in text
    assert "Datenschutzhinweis (Art. 14" not in text


async def test_the_pdf_of_a_draft_is_an_attachment(
    client: AsyncClient, alice: Account, sender: LetterSender
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    letter = await _fill(client, alice, letter, letter_date="2026-12-20")
    response = await client.get(f"/letters/{letter['id']}/pdf", headers=alice.headers)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == (
        'attachment; filename="2026-12-20_foo_gmbh.pdf"'
    )
    assert response.content.startswith(b"%PDF-")


async def test_the_pdf_has_the_privacy_notice_unless_the_letter_was_imported(
    client: AsyncClient,
    alice: Account,
    sender: LetterSender,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def text_of_pdf(letter_id: str) -> str:
        response = await client.get(f"/letters/{letter_id}/pdf", headers=alice.headers)
        assert response.status_code == 200
        with pymupdf.open(stream=response.content, filetype="pdf") as doc:
            return str(doc[0].get_text())

    letter = await _ready(client, alice, await _deal(client, alice))
    assert "Datenschutzhinweis" in await text_of_pdf(letter["id"])

    async with session_factory() as session:
        row = await session.get(Letter, UUID(letter["id"]))
        assert row is not None
        row.source_file = "2026-01-01_foo_gmbh.md"
        await session.commit()
    assert "Datenschutzhinweis" not in await text_of_pdf(letter["id"])

    copy = await client.post(f"/letters/{letter['id']}/duplicate", headers=alice.headers)
    assert copy.status_code == 201, copy.text
    assert "Datenschutzhinweis" in await text_of_pdf(copy.json()["id"])


async def test_a_sent_letter_and_a_letter_on_an_archived_deal_render_too(
    client: AsyncClient, alice: Account, sender: LetterSender
) -> None:
    deal = await _deal(client, alice)
    letter = await _ready(client, alice, deal)
    assert (await _send(client, alice, letter)).status_code == 200
    await client.post(f"/deals/{deal['id']}/archive", headers=alice.headers)
    response = await client.get(f"/letters/{letter['id']}/pdf", headers=alice.headers)
    assert response.status_code == 200
    assert response.content.startswith(b"%PDF-")


async def test_without_company_data_the_pdf_is_503_and_says_where(
    client: AsyncClient, alice: Account
) -> None:
    await _fill_in_sender(client, alice)
    letter = await _ready(client, alice, await _deal(client, alice))
    response = await client.get(f"/letters/{letter['id']}/pdf", headers=alice.headers)
    assert response.status_code == 503
    assert "Account → Company" in response.json()["detail"]


async def test_without_the_users_own_data_the_pdf_is_503_and_says_where(
    client: AsyncClient, alice: Account, bob: Account, root: Account
) -> None:
    await _fill_in_company(client, root)
    # Somebody else's data is not used instead.
    await _fill_in_sender(client, bob)
    letter = await _ready(client, alice, await _deal(client, alice))
    response = await client.get(f"/letters/{letter['id']}/pdf", headers=alice.headers)
    assert response.status_code == 503
    assert "Account → Letter sender" in response.json()["detail"]


async def test_a_letter_over_the_limits_is_422(
    client: AsyncClient,
    alice: Account,
    sender: LetterSender,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    async with session_factory() as session:
        row = await session.get(Letter, UUID(letter["id"]))
        assert row is not None
        row.body = "> " * 30 + "x"
        await session.commit()
    response = await client.get(f"/letters/{letter['id']}/pdf", headers=alice.headers)
    assert response.status_code == 422


async def test_a_letter_with_deeply_nested_emphasis_is_422(
    client: AsyncClient,
    alice: Account,
    sender: LetterSender,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    async with session_factory() as session:
        row = await session.get(Letter, UUID(letter["id"]))
        assert row is not None
        row.body = "*a _b " * 40 + "x" + " b_ a*" * 40
        await session.commit()
    response = await client.get(f"/letters/{letter['id']}/pdf", headers=alice.headers)
    assert response.status_code == 422


async def test_another_users_letter_is_404_even_without_a_sender(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    response = await client.get(f"/letters/{letter['id']}/pdf", headers=bob.headers)
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (LetterRenderError("The PDF took too long to render", timeout=True), 504),
        (LetterRenderError("The PDF could not be rendered"), 500),
        (LetterRenderError("Other PDFs are still being rendered", busy=True), 503),
    ],
)
async def test_a_failed_render_is_a_clear_5xx(
    client: AsyncClient,
    alice: Account,
    sender: LetterSender,
    monkeypatch: pytest.MonkeyPatch,
    error: LetterRenderError,
    status: int,
) -> None:
    async def fail(data: dict[str, Any]) -> bytes:
        raise error

    monkeypatch.setattr(letters_router, "render_letter", fail)
    letter = await _ready(client, alice, await _deal(client, alice))
    response = await client.get(f"/letters/{letter['id']}/pdf", headers=alice.headers)
    assert response.status_code == status
    assert response.json()["detail"] == str(error)


async def test_the_pdf_of_another_users_letter_is_404_and_anonymous_is_401(
    client: AsyncClient, alice: Account, bob: Account, sender: LetterSender
) -> None:
    letter = await _ready(client, alice, await _deal(client, alice))
    own = f"/letters/{letter['id']}/pdf"
    assert (await client.get(own, headers=bob.headers)).status_code == 404
    assert (await client.get(own)).status_code == 401
