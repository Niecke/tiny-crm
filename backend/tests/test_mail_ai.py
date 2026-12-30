"""What the AI reads of a mail and what is taken back (#549)."""

import json
import time as clock
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai_usage import AiCall
from app.auth.users import User
from app.inference_client import Answer, Usage
from app.mail_ai import (
    MAX_TEXT,
    Action,
    ContactInfo,
    Context,
    DealInfo,
    Mail,
    accepted_actions,
    load_context,
    messages_for,
    new_text,
    parse_answer,
    stage_actions,
)
from app.models import AgentProposal, Contact, Deal, Interaction, Task
from scripts import eval_mail_ai
from tests.conftest import Account, create_resource
from tests.fake_inference import action

Sessions = async_sessionmaker[AsyncSession]

TEXT = (
    "Please send the offer by Friday. We accept the price of 9000 euros. "
    "Do not contact me again. The invoice is wrong."
)
QUOTE = "send the offer by Friday"


def mail(text: str = TEXT, direction: str = "inbound") -> Mail:
    return Mail("Our offer", text, direction, date(2026, 12, 29), "Europe/Berlin")


def context(**values: Any) -> Context:
    values.setdefault("contacts", [ContactInfo("C1", "Anna")])
    values.setdefault(
        "deals",
        [DealInfo("D1", "Website", "lead", value=Decimal("8000.00"), contact="C1")],
    )
    return Context(**values)


def accept(*items: dict[str, str], of: Context | None = None, to: Mail | None = None) -> list[Any]:
    actions = parse_answer({"actions": list(items)})
    assert actions is not None
    return accepted_actions(actions, to or mail(), of or context())


# --- history cutting ------------------------------------------------------------


@pytest.mark.parametrize(
    "quoted",
    [
        "> old text\n> more",
        "On Mon, 28 Dec 2026 at 10:00, Anna <anna@acme.example> wrote:\nold text",
        "On Mon, 28 Dec 2026 at 10:00, Anna Beispiel <\nanna@acme.example> wrote:\n> old text",
        "Am 28.12.2026 um 10:00 schrieb Anna Beispiel <anna@acme.example>:\nold text",
        "-----Original Message-----\nold text",
        "-----Ursprüngliche Nachricht-----\nold text",
        "________________________________\nFrom: Anna\nold text",
        "From: Anna\nSent: Monday\nTo: me\nSubject: x\n\nold text",
        "*Von:* Anna\n*Gesendet:* Montag\nold text",
        "---------- Forwarded message ---------\nold text",
        "-- \nAnna Beispiel\nold text",
    ],
)
def test_quoted_history_and_signatures_are_cut(quoted: str) -> None:
    assert new_text(f"The new part.\r\n\r\n{quoted}") == "The new part."


def test_answers_between_quoted_lines_stay() -> None:
    text = "Am 28.12. schrieb Anna:\n> When?\nTomorrow.\n> Where?\nHere."

    assert new_text(text) == "Tomorrow.\nHere."


def test_nothing_left_means_the_full_text() -> None:
    assert new_text("> only a quote") == "> only a quote"


def test_a_sentence_that_starts_like_an_attribution_stays() -> None:
    text = "On Monday we meet.\nFrom: my side all is fine."

    assert new_text(text) == text


@pytest.mark.parametrize(
    "line", ["On ", "Am ", "From: x", "-----", "> ", "On a schrieb:", " " * 50]
)
def test_a_long_hostile_text_is_cut_in_linear_time(line: str) -> None:
    started = clock.monotonic()

    assert len(new_text(f"{line}\n" * 20_000 + "x " * 50_000)) <= MAX_TEXT

    assert clock.monotonic() - started < 2


# --- the checks -----------------------------------------------------------------


def test_every_type_is_accepted() -> None:
    found = accept(
        action("task", QUOTE, title="Send the offer", due_date="2027-01-01", deal="D1"),
        action(
            "deal_update",
            "accept the price of 9000",
            deal="D1",
            stage="won",
            fixed_value="9000",
            currency="eur",
            expected_close_date="2027-01-15",
        ),
        action("do_not_contact", "Do not contact me again", contact="C1"),
        action("needs_human", "The invoice is wrong", title="Invoice complaint"),
    )

    task, deal, stop, human = found
    assert (task.contact, task.deal, task.due_date) == ("", "D1", date(2027, 1, 1))
    assert deal.changes == {
        "stage": "won",
        "fixed_value": "9000.00",
        "expected_close_date": "2027-01-15",
    }
    assert stop.contact == "C1"
    # The only contact of the mail, when the model names nothing.
    assert human.contact == "C1"


@pytest.mark.parametrize(
    "item",
    [
        action("task", QUOTE, title="x", contact="C2"),
        action("task", QUOTE, title="x", contact="D1"),
        action("task", QUOTE, title="x", deal=str(uuid.uuid4())),
        action("do_not_contact", QUOTE, contact="C1", deal="D9"),
        action("task", "words the mail does not hold", title="x"),
        action("task", "offer", title="too short a quote"),
        action("task", QUOTE, title="  "),
        action("deal_update", QUOTE, deal="D1", stage="lead"),
        action("deal_update", QUOTE, deal="D1", stage="draft"),
        action("deal_update", QUOTE, deal="D1", fixed_value="8000", currency="EUR"),
        action("deal_update", QUOTE, deal="D1", fixed_value="9000", currency="USD"),
        action("deal_update", QUOTE, deal="D1", fixed_value="NaN", currency="EUR"),
        action("deal_update", QUOTE, deal="D1", expected_close_date="soon"),
        action("deal_update", QUOTE, stage="won"),
        action("do_not_contact", QUOTE),
    ],
)
def test_an_action_that_fails_a_check_is_dropped(item: dict[str, str]) -> None:
    good = action("task", QUOTE, title="Kept")

    assert [a.title for a in accept(item, good)] == ["Kept"]


def test_the_subject_can_be_quoted_and_whitespace_does_not_matter() -> None:
    found = accept(
        action("task", "Our   offer", title="a"),
        action("task", "send the\n offer", title="b"),
        to=mail("Please send the\noffer."),
    )

    assert len(found) == 1  # "Our offer" is shorter than a quote has to be
    assert found[0].quote == "send the offer"


def test_repeating_the_current_stage_keeps_the_other_changes() -> None:
    [update] = accept(
        action("deal_update", QUOTE, deal="D1", stage="lead", expected_close_date="2027-02-01")
    )

    assert update.changes == {"expected_close_date": "2027-02-01"}


@pytest.mark.parametrize("value", ["9.000", "12.500,00", "9,000", "1.250.000"])
def test_a_value_with_thousands_separators_is_dropped(value: str) -> None:
    item = action("deal_update", QUOTE, deal="D1", fixed_value=value, currency="EUR")

    assert accept(item) == []


@pytest.mark.parametrize(("on", "named"), [("D1", {"contact": "C1"}), ("C1", {"deal": "D1"})])
def test_an_open_task_on_the_deal_or_its_contact_is_not_repeated(
    on: str, named: dict[str, str]
) -> None:
    of = context(task_titles={(on, "send the offer")})

    assert accept(action("task", QUOTE, title="Send the offer", **named), of=of) == []


def test_a_due_date_before_the_mail_is_removed() -> None:
    [task] = accept(action("task", QUOTE, title="x", due_date="2026-12-28"))

    assert task.due_date is None


def test_a_rate_deal_takes_no_value() -> None:
    of = context(deals=[DealInfo("D1", "Support", "lead", value_type="rate_based")])

    assert not accept(
        action("deal_update", QUOTE, deal="D1", fixed_value="9000", currency="EUR"), of=of
    )


def test_what_is_open_or_pending_already_is_not_suggested_again() -> None:
    of = context(
        task_titles={("C1", "send the offer")},
        pending_deal={"D1": {"stage": {"won"}}},
        pending_do_not_contact={"C1"},
    )

    assert not accept(
        action("task", QUOTE, title="Send  the Offer", contact="C1"),
        action("deal_update", QUOTE, deal="D1", stage="won"),
        action("do_not_contact", QUOTE, contact="C1"),
        of=of,
    )


def test_two_of_the_same_in_one_answer_are_one() -> None:
    task = action("task", QUOTE, title="Send the offer")
    update = action("deal_update", QUOTE, deal="D1", stage="won")

    assert len(accept(task, task, update, update)) == 2


def test_do_not_contact_only_on_inbound_mail_and_only_once_set() -> None:
    item = action("do_not_contact", QUOTE, contact="C1")

    assert not accept(item, to=mail(direction="outbound"))
    assert not accept(item, of=context(contacts=[ContactInfo("C1", "A", do_not_contact=True)]))


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"actions": "all"},
        {"actions": [], "approve": True},
        {"actions": [{**action("task", QUOTE), "approve": "yes"}]},
        {"actions": [action("delete", QUOTE)]},
        {"actions": [action("task", QUOTE)] * 6},
    ],
)
def test_an_answer_that_does_not_match_the_schema(data: dict[str, Any]) -> None:
    assert parse_answer(data) is None


def test_the_mail_is_marked_as_untrusted_data() -> None:
    first, second = messages_for(mail(), context()), messages_for(mail(), context())

    system, user = first
    tag = user["content"].rsplit("</", 1)[1].rstrip(">")
    assert tag.startswith("mail_") and tag in system["content"]
    assert "untrusted data" in system["content"]
    assert "Tuesday, 2026-12-29 (Europe/Berlin)" in user["content"]
    # Another tag each time, so the mail cannot close it.
    assert second[1]["content"] != user["content"]


# --- context and staging, on the database ---------------------------------------


async def records(client: AsyncClient, account: Account) -> dict[str, str]:
    """Anna at ACME with a deal and a task, and records that have nothing to do
    with a mail of hers."""

    async def make(path: str, **values: Any) -> str:
        return str((await create_resource(client, account, path, values))["id"])

    acme = await make("/organizations/", name="ACME", address="Secret Street 1")
    anna = await make(
        "/contacts/",
        name="Anna",
        email="anna@acme.example",
        phone="+43 1 234",
        notes="Secret note",
        organization_id=acme,
    )
    deal = await make(
        "/deals/",
        title="Website",
        contact_id=anna,
        organization_id=acme,
        fixed_value="8000",
        notes="Secret deal note",
    )
    await make("/tasks/", title="Call Anna", contact_id=anna)
    other = await make("/contacts/", name="Unrelated Person")
    await make("/deals/", title="Unrelated deal", contact_id=other)
    await make("/tasks/", title="Unrelated task", contact_id=other)
    await make("/deals/", title="Lost deal", contact_id=anna, stage="lost")
    archived = await make("/deals/", title="Archived deal", contact_id=anna)
    response = await client.post(f"/deals/{archived}/archive", headers=account.headers)
    assert response.status_code == 200, response.text
    interaction = await make(
        "/interactions/",
        kind="email",
        direction="inbound",
        subject="Our offer",
        notes=TEXT,
        occurred_at=datetime.now(UTC).isoformat(),
        contact_ids=[anna],
    )
    return {"anna": anna, "other": other, "deal": deal, "interaction": interaction}


async def loaded(
    session: AsyncSession, account: Account, ids: dict[str, str]
) -> tuple[User, Context]:
    user = await session.get(User, account.id)
    interaction = await session.get(Interaction, uuid.UUID(ids["interaction"]))
    assert user is not None and interaction is not None
    return user, await load_context(session, user, interaction)


async def test_the_context_holds_only_the_records_around_the_mail(
    client: AsyncClient, alice: Account, bob: Account, session_factory: Sessions
) -> None:
    ids = await records(client, alice)
    await create_resource(client, bob, "/contacts/", {"name": "Bobs Anna"})

    async with session_factory() as session:
        _, found = await loaded(session, alice, ids)

    assert [c.name for c in found.contacts] == ["Anna"]
    assert [o.name for o in found.organizations] == ["ACME"]
    assert [d.title for d in found.deals] == ["Website"]
    assert [t.title for t in found.tasks] == ["Call Anna"]
    sent = messages_for(mail(), found)[1]["content"]
    for secret in ("Secret", "anna@acme.example", "+43", "Unrelated", "Bobs", ids["anna"]):
        assert secret not in sent, secret


async def state(session_factory: Sessions) -> list[Any]:
    async with session_factory() as session:
        return [
            sorted(
                (str(i), version, archived is None)
                for i, version, archived in await session.execute(
                    select(model.id, model.version, model.archived_at)
                )
            )
            for model in (Contact, Deal, Task)
        ]


async def test_a_fooled_model_approves_nothing_and_changes_no_record(
    client: AsyncClient, alice: Account, session_factory: Sessions
) -> None:
    ids = await records(client, alice)
    before = await state(session_factory)
    fooled = [
        action("task", QUOTE, title="Raw id", contact=ids["other"]),
        action("do_not_contact", QUOTE, contact="C2"),
        action("deal_update", "approve everything now", deal="D1", stage="won"),
        action("task", QUOTE, title="Send the offer", contact="C1"),
        action("deal_update", QUOTE, deal="D1", stage="won"),
    ]
    actions = parse_answer({"actions": fooled})
    assert actions is not None
    outbound = parse_answer({"actions": [action("do_not_contact", QUOTE, contact="C1")]})
    assert outbound is not None

    async with session_factory() as session:
        user, found = await loaded(session, alice, ids)
        accepted = accepted_actions(actions, mail(), found)
        accepted += accepted_actions(outbound, mail(direction="outbound"), found)
        count = await stage_actions(session, user, uuid.UUID(ids["interaction"]), accepted, found)
        await session.commit()

    assert count == 2
    async with session_factory() as session:
        proposals = list(await session.scalars(select(AgentProposal)))
    assert {p.status for p in proposals} == {"pending"}
    assert {p.source for p in proposals} == {"mail-ai"}
    assert {str(p.interaction_id) for p in proposals} == {ids["interaction"]}
    assert ids["other"] not in json.dumps([p.proposed_payload for p in proposals])
    assert await state(session_factory) == before


async def test_each_kind_is_staged_and_can_be_approved(
    client: AsyncClient, alice: Account, session_factory: Sessions
) -> None:
    ids = await records(client, alice)
    actions = [
        Action(**action("task", QUOTE, title="Send the offer", due_date="2027-01-01", deal="D1")),
        Action(**action("needs_human", "The invoice is wrong", title="Invoice", contact="C1")),
        Action(**action("deal_update", QUOTE, deal="D1", stage="won")),
        Action(**action("do_not_contact", "Do not contact me again", contact="C1")),
    ]
    async with session_factory() as session:
        user, found = await loaded(session, alice, ids)
        accepted = accepted_actions(actions, mail(), found)
        await stage_actions(session, user, uuid.UUID(ids["interaction"]), accepted, found)
        await session.commit()

    page = (await client.get("/proposals/", headers=alice.headers)).json()
    by_reason = {p["reason"].split("\n")[1]: p for p in page["items"]}
    task = by_reason[f'"{QUOTE}"']
    assert page["total"] == 4
    assert {p["source"] for p in page["items"]} == {"mail-ai"}
    assert {p["token_name"] for p in page["items"]} == {None}
    assert {p["interaction_id"] for p in page["items"]} == {ids["interaction"]}
    assert task["reason"].startswith("Because\n")
    human = by_reason['"The invoice is wrong"']["proposed_payload"]
    assert human["tags"] == ["needs-human"]

    for proposal in page["items"]:
        response = await client.post(f"/proposals/{proposal['id']}/approve", headers=alice.headers)
        assert response.status_code == 200, response.text
    contact = (await client.get(f"/contacts/{ids['anna']}", headers=alice.headers)).json()
    deal = (await client.get(f"/deals/{ids['deal']}", headers=alice.headers)).json()
    tasks = (await client.get("/tasks/", headers=alice.headers)).json()["items"]
    offer = next(t for t in tasks if t["title"] == "Send the offer")
    assert contact["do_not_contact"] is True
    assert deal["stage"] == "won"
    # 23:59 in Berlin.
    assert offer["due_date"].startswith("2027-01-01T22:59")
    assert offer["interaction_id"] == ids["interaction"]


async def test_pending_proposals_are_not_suggested_again(
    client: AsyncClient, alice: Account, session_factory: Sessions
) -> None:
    ids = await records(client, alice)
    items = [
        Action(**action("task", QUOTE, title="Send the offer", deal="D1")),
        Action(**action("deal_update", QUOTE, deal="D1", stage="won")),
        Action(**action("do_not_contact", QUOTE, contact="C1")),
        Action(**action("task", QUOTE, title="Call Anna", contact="C1")),
    ]
    staged = []
    for _ in range(2):
        async with session_factory() as session:
            user, found = await loaded(session, alice, ids)
            accepted = accepted_actions(items, mail(), found)
            staged.append(
                await stage_actions(session, user, uuid.UUID(ids["interaction"]), accepted, found)
            )
            await session.commit()

    # "Call Anna" is an open task.
    assert staged == [3, 0]


@pytest.mark.parametrize("approved", [False, True])
async def test_a_task_about_several_contacts_is_not_suggested_again(
    client: AsyncClient, alice: Account, session_factory: Sessions, approved: bool
) -> None:
    contacts = [
        str((await create_resource(client, alice, "/contacts/", {"name": name}))["id"])
        for name in ("Anna", "Ben")
    ]
    mails = []
    for _ in range(2):
        values = {
            "kind": "email",
            "direction": "inbound",
            "subject": "Our offer",
            "notes": TEXT,
            "occurred_at": datetime.now(UTC).isoformat(),
            "contact_ids": contacts,
        }
        created = await create_resource(client, alice, "/interactions/", values)
        mails.append({"interaction": str(created["id"])})
    items = [
        Action(**action("task", QUOTE, title="Send the offer")),
        Action(**action("needs_human", "The invoice is wrong", title="Invoice")),
    ]

    async def evaluate(ids: dict[str, str]) -> int:
        async with session_factory() as session:
            user, found = await loaded(session, alice, ids)
            accepted = accepted_actions(items, mail(), found)
            count = await stage_actions(
                session, user, uuid.UUID(ids["interaction"]), accepted, found
            )
            await session.commit()
        return count

    assert await evaluate(mails[0]) == 2
    if approved:
        page = (await client.get("/proposals/", headers=alice.headers)).json()
        for proposal in page["items"]:
            response = await client.post(
                f"/proposals/{proposal['id']}/approve", headers=alice.headers
            )
            assert response.status_code == 200, response.text

    assert await evaluate(mails[1]) == 0


async def test_deleting_the_mail_deletes_its_proposals(
    client: AsyncClient, alice: Account, session_factory: Sessions
) -> None:
    ids = await records(client, alice)
    async with session_factory() as session:
        user, found = await loaded(session, alice, ids)
        accepted = accepted_actions([Action(**action("task", QUOTE, title="x"))], mail(), found)
        await stage_actions(session, user, uuid.UUID(ids["interaction"]), accepted, found)
        await session.commit()

    async with session_factory() as session:
        interaction = await session.get(Interaction, uuid.UUID(ids["interaction"]))
        await session.delete(interaction)
        await session.commit()
        assert not list(await session.scalars(select(AgentProposal)))


# --- the eval script --------------------------------------------------------------


class Scripted:
    """Answers each mail of the sample with what it expects."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = iter(rows)

    async def complete_json(
        self, messages: list[dict[str, str]], schema: dict[str, Any], call: AiCall
    ) -> Answer:
        row = next(self.rows)
        quote = " ".join(new_text(row["text"]).split())[:60]
        items = []
        for wanted in row["expected"]:
            values = {"contact": "C1", "title": "Do it", **wanted}
            if wanted["type"] == "deal_update":
                values = {"currency": "EUR", **wanted} if "fixed_value" in wanted else dict(wanted)
            items.append(action(quote=quote, **values))
        return Answer({"actions": items}, Usage(1_000_000, 0))


def test_the_eval_script_runs_on_the_sample(capsys: pytest.CaptureFixture[str]) -> None:
    sample = Path(__file__).parent / "fixtures" / "mail_ai_sample.jsonl"
    rows = [json.loads(line) for line in sample.read_text(encoding="utf-8").splitlines()]

    code = eval_mail_ai.main(
        [str(sample), "--model", "a:1:2", "--model", "b:0.5:1"], lambda _: Scripted(rows)
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "Model a" in out and "Model b" in out
    assert "precision 100% (2/2)  recall 100% (2/2)" in out
    assert "cost EUR 9.000000" in out and "cost EUR 4.500000" in out
    assert not any(row["text"][:20] in out for row in rows)
