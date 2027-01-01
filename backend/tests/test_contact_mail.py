"""Sending a mail to a contact through Gmail (#625), and the mail sync leaving
what was sent from here alone."""

import asyncio
import email
import email.policy
import logging
from email.message import EmailMessage
from typing import Any
from uuid import UUID

import pytest
from httpx2 import AsyncClient, Response
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import mail_sending
from app.auth.users import User
from app.config import settings
from app.db import one_at_a_time, try_one_at_a_time
from app.gmail_client import SendUncertain
from app.google_client import GoogleApiError
from app.mail_filing import file_message, filing_lock, gmail_key
from app.models import Deal, InboundMail
from tests.conftest import Account, create_resource, erase
from tests.fake_google import FakeGmail, FakeGoogle, connect, invalid_grant
from tests.gmail_helpers import ANNA, Mailbox, Sessions

SUBJECT = "Angebot für Müller"
TEXT = "Grüße aus Wien\n\nBis bald"


@pytest.fixture
async def box(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    gmail_api: FakeGmail,
    session_factory: Sessions,
) -> Mailbox:
    assert (await connect(client, alice, send=True)).endswith("=connected")
    return Mailbox(client, alice, google, gmail_api, session_factory)


async def contact(box: Mailbox, **fields: Any) -> dict[str, Any]:
    fields.setdefault("first_contact_basis", "existing_relationship")
    return await box.contact(**fields)


async def send(
    box: Mailbox, to_contact: dict[str, Any], account: Account | None = None, **fields: Any
) -> Response:
    body = {"to": to_contact["email"], "subject": SUBJECT, "text": TEXT, **fields}
    return await box.client.post(
        f"/contacts/{to_contact['id']}/mail",
        json=body,
        headers=(account or box.account).headers,
    )


async def get(box: Mailbox, path: str) -> dict[str, Any]:
    response = await box.client.get(path, headers=box.account.headers)
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


async def deal(box: Mailbox, **fields: Any) -> dict[str, Any]:
    fields.setdefault("stage", "draft")
    return await create_resource(box.client, box.account, "/deals/", {"title": "Website", **fields})


async def nothing_filed(box: Mailbox) -> None:
    assert await box.filed() == []
    assert (await get(box, "/tasks/"))["total"] == 0


def sent(box: Mailbox) -> EmailMessage:
    assert len(box.gmail.outbox) == 1
    return email.message_from_bytes(box.gmail.outbox[0], policy=email.policy.default)


# --- Sending --------------------------------------------------------------------------


async def test_a_mail_is_sent_and_filed(box: Mailbox) -> None:
    async with box.sessions() as session:
        user = await session.get(User, box.account.id)
        assert user is not None
        user.name = "Jürgen Groß"
        await session.commit()
    anna = await contact(box)

    response = await send(box, anna, subject=f"  {SUBJECT} ", to=" Anna@ACME.example")

    assert response.status_code == 201, response.text
    created = response.json()
    assert (created["kind"], created["direction"], created["done"]) == ("email", "outbound", True)
    assert (created["subject"], created["notes"]) == (SUBJECT, TEXT)
    assert created["contact_ids"] == [anna["id"]]
    assert created["deal_ids"] == []
    assert [i["id"] for i in await box.filed()] == [created["id"]]
    mail = sent(box)
    assert mail["From"].addresses[0].display_name == "Jürgen Groß"
    assert mail["From"].addresses[0].addr_spec == "alice@gmail.example"
    assert str(mail["To"]) == ANNA
    assert mail["Subject"] == SUBJECT
    assert mail.get_content().replace("\r\n", "\n").rstrip("\n") == TEXT
    assert mail["Date"] is not None
    assert mail["Message-ID"] is None


async def test_the_second_address_can_be_written_to(box: Mailbox) -> None:
    anna = await contact(box, email_secondary="anna@home.example")

    assert (await send(box, anna, to="anna@home.example")).status_code == 201

    assert str(sent(box)["To"]) == "anna@home.example"


async def test_a_deal_moves_to_lead_and_the_follow_up_is_filed(box: Mailbox) -> None:
    anna = await contact(box)
    website = await deal(box, contact_id=anna["id"])

    response = await send(box, anna, deal_id=website["id"], follow_up_days=10)

    assert response.status_code == 201, response.text
    assert response.json()["deal_ids"] == [website["id"]]
    assert (await get(box, f"/deals/{website['id']}"))["stage"] == "lead"
    tasks = (await get(box, "/tasks/"))["items"]
    assert [(t["contact_id"], t["deal_id"]) for t in tasks] == [(anna["id"], website["id"])]


# --- Refusals -------------------------------------------------------------------------


async def refused(box: Mailbox, response: Response, status: int) -> None:
    assert response.status_code == status, response.text
    assert box.gmail.called("send") == []
    await nothing_filed(box)


async def test_sending_turned_off_or_google_disconnected_refuses(box: Mailbox) -> None:
    anna = await contact(box)
    await box.client.delete("/google/sending", headers=box.account.headers)
    await refused(box, await send(box, anna), 409)

    await box.client.delete("/google/connection", headers=box.account.headers)
    await refused(box, await send(box, anna), 409)


@pytest.mark.parametrize("path", ["/google/sending", "/google/connection"])
async def test_a_waiting_mail_is_not_sent_once_sending_is_off(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    anna = await contact(box)
    waiting = asyncio.Event()

    async def wait_for_lock(session: AsyncSession, key: str) -> None:
        waiting.set()
        await one_at_a_time(session, key)

    monkeypatch.setattr(mail_sending, "one_at_a_time", wait_for_lock)
    async with box.sessions() as holder:
        await one_at_a_time(holder, filing_lock(box.account.id))
        sending = asyncio.create_task(send(box, anna))
        await asyncio.wait_for(waiting.wait(), timeout=5)
        off = await box.client.delete(path, headers=box.account.headers)
        assert off.status_code == 204, off.text
        await holder.rollback()

    await refused(box, await asyncio.wait_for(sending, timeout=5), 409)


@pytest.mark.parametrize("path", ["/google/sending", "/google/connection"])
async def test_turning_sending_off_waits_for_a_mail_going_out(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    anna = await contact(box)
    gmail_send = box.gmail.send
    turning_off: list[asyncio.Task[Response]] = []

    async def turned_off_meanwhile(access: str, raw: bytes) -> str:
        off = asyncio.create_task(box.client.delete(path, headers=box.account.headers))
        turning_off.append(off)
        done, _ = await asyncio.wait({off}, timeout=0.5)
        assert not done
        return await gmail_send(access, raw)

    monkeypatch.setattr(box.gmail, "send", turned_off_meanwhile)

    response = await send(box, anna)

    assert response.status_code == 201, response.text
    assert (await asyncio.wait_for(turning_off[0], timeout=5)).status_code == 204


@pytest.mark.parametrize(
    "fields",
    [{"do_not_contact": True}, {"first_contact_basis": "postal_or_in_person_only"}],
)
async def test_a_contact_who_may_not_be_mailed_is_refused(
    box: Mailbox, fields: dict[str, Any]
) -> None:
    await refused(box, await send(box, await contact(box, **fields)), 409)


async def test_a_do_not_contact_organization_is_refused(box: Mailbox) -> None:
    organization = await create_resource(
        box.client, box.account, "/organizations/", {"name": "ACME", "do_not_contact": True}
    )
    anna = await contact(box, organization_id=organization["id"])

    response = await send(box, anna)

    await refused(box, response, 409)
    assert response.json()["detail"] == "Do not contact"


@pytest.mark.parametrize("own_organization", [False, True])
async def test_a_deal_of_a_do_not_contact_organization_is_refused(
    box: Mailbox, own_organization: bool
) -> None:
    blocked = await create_resource(
        box.client, box.account, "/organizations/", {"name": "ACME", "do_not_contact": True}
    )
    fields: dict[str, Any] = {}
    if own_organization:
        other = await create_resource(box.client, box.account, "/organizations/", {"name": "B"})
        fields["organization_id"] = other["id"]
    anna = await contact(box, **fields)
    website = await deal(box, contact_id=anna["id"], organization_id=blocked["id"])

    response = await send(box, anna, deal_id=website["id"])

    await refused(box, response, 409)
    assert response.json()["detail"] == "Do not contact"


async def test_a_subject_with_an_encoded_word_is_refused(box: Mailbox) -> None:
    response = await send(box, await contact(box), subject="Re: =?utf-8?q?abc?=")

    await refused(box, response, 422)
    assert response.json()["detail"] == 'The subject cannot contain "=?"'


async def test_a_tab_in_the_subject_becomes_a_space(box: Mailbox) -> None:
    response = await send(box, await contact(box), subject="Offer\t2027")

    assert response.status_code == 201, response.text
    assert response.json()["subject"] == "Offer 2027"
    assert sent(box)["Subject"] == "Offer 2027"


async def test_an_archived_contact_is_refused(box: Mailbox) -> None:
    anna = await contact(box)
    await box.client.post(f"/contacts/{anna['id']}/archive", headers=box.account.headers)

    await refused(box, await send(box, anna), 409)


async def test_an_address_of_someone_else_is_refused(box: Mailbox) -> None:
    await refused(box, await send(box, await contact(box), to="eve@evil.example"), 422)


@pytest.mark.parametrize(
    "address",
    [
        "anna",
        "anna@",
        "a@acme.example, b@acme.example",
        "müller@acme.example",
        "a@müller.example",
        "a@=?utf-8?q?b.com=2Cv=40evil.com?=",
    ],
)
async def test_a_stored_address_that_is_none_is_refused(box: Mailbox, address: str) -> None:
    response = await send(box, await contact(box, email=address))

    await refused(box, response, 422)
    assert response.json()["detail"] == "This is not a valid email address"


async def test_an_archived_or_anonymized_deal_is_refused(box: Mailbox) -> None:
    anna = await contact(box)
    archived = await deal(box)
    await box.client.post(f"/deals/{archived['id']}/archive", headers=box.account.headers)
    await refused(box, await send(box, anna, deal_id=archived["id"]), 409)

    anonymized = await deal(box)
    async with box.sessions() as session:
        await session.execute(
            update(Deal).where(Deal.id == UUID(anonymized["id"])).values(anonymized_at=func.now())
        )
        await session.commit()
    await refused(box, await send(box, anna, deal_id=anonymized["id"]), 409)


@pytest.mark.parametrize(
    "fields",
    [
        {"subject": "Hello\r\nBcc: eve@evil.example"},
        {"subject": "Hello\u2028there"},
        {"subject": "   "},
        {"subject": "x" * 256},
        {"text": " \n "},
        {"text": "a\x00b"},
        {"text": "x" * 50_001},
        {"follow_up_days": 0},
        {"follow_up_days": 366},
    ],
)
async def test_a_mail_that_cannot_be_sent_as_written_is_refused(
    box: Mailbox, fields: dict[str, Any]
) -> None:
    await refused(box, await send(box, await contact(box), **fields), 422)


async def test_another_users_contact_and_deal_are_not_found(box: Mailbox, bob: Account) -> None:
    anna = await contact(box)
    bobs_deal = await create_resource(box.client, bob, "/deals/", {"title": "Bob's"})
    await connect(box.client, bob, send=True)

    await refused(box, await send(box, anna, account=bob), 404)
    await refused(box, await send(box, anna, deal_id=bobs_deal["id"]), 404)


async def test_without_a_token_nothing_is_sent(box: Mailbox) -> None:
    anna = await contact(box)

    response = await box.client.post(
        f"/contacts/{anna['id']}/mail", json={"to": ANNA, "subject": "s", "text": "t"}
    )

    await refused(box, response, 401)


async def test_without_the_google_settings_it_says_so(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.google_client import get_people_client
    from app.main import app

    anna = await contact(box)
    app.dependency_overrides[get_people_client] = lambda: None
    monkeypatch.setattr(settings, "google_client_id", None)

    response = await send(box, anna)

    await refused(box, response, 503)
    assert "GOOGLE_CLIENT_ID" in response.json()["detail"]


# --- When Google does not take the mail ------------------------------------------------


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (GoogleApiError("Google answered HTTP 429 to messages.send", 429), "was not sent"),
        (SendUncertain("Google answered HTTP 503 to messages.send"), "Check the Sent folder"),
    ],
    ids=["refused", "uncertain"],
)
async def test_a_mail_google_did_not_confirm_files_nothing(
    box: Mailbox, error: Exception, says: str
) -> None:
    anna = await contact(box)
    website = await deal(box, contact_id=anna["id"])
    box.gmail.send_error = error

    response = await send(box, anna, deal_id=website["id"], follow_up_days=10)

    assert response.status_code == 502
    assert says in response.json()["detail"]
    assert box.gmail.called("send") == [""]
    await nothing_filed(box)
    assert (await get(box, f"/deals/{website['id']}"))["stage"] == "draft"


async def test_a_lost_grant_sends_nothing(box: Mailbox) -> None:
    anna = await contact(box)
    box.google.refresh_error = invalid_grant()

    response = await send(box, anna)

    await refused(box, response, 502)
    assert "reconnect Google" in response.json()["detail"]


async def test_a_mail_sent_but_not_saved_says_not_to_send_again(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    anna = await contact(box)
    commit = AsyncSession.commit

    async def fails_after_sending(session: AsyncSession) -> None:
        if box.gmail.outbox:
            raise SQLAlchemyError(f"insert failed: {SUBJECT}")
        await commit(session)

    monkeypatch.setattr(AsyncSession, "commit", fails_after_sending)

    response = await send(box, anna)

    monkeypatch.undo()
    assert response.status_code == 502
    assert "was sent" in response.json()["detail"]
    assert SUBJECT not in caplog.text
    assert await box.filed() == []


async def test_the_logs_hold_nothing_of_the_mail(
    box: Mailbox, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    anna = await contact(box)
    assert (await send(box, anna)).status_code == 201
    box.gmail.send_error = GoogleApiError("Google answered HTTP 400 to messages.send", 400)
    assert (await send(box, anna)).status_code == 502

    for secret in (ANNA, "alice@gmail.example", "Angebot", "Grüße", "access-1", "refresh-1"):
        assert secret not in caplog.text


async def test_sends_are_rate_limited(box: Mailbox, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "rate_limit_mail_sends", 1)
    anna = await contact(box)

    assert (await send(box, anna)).status_code == 201
    assert (await send(box, anna)).status_code == 429
    assert len(box.gmail.outbox) == 1


# --- Mail reading leaves it alone ------------------------------------------------------


async def claims(box: Mailbox) -> int:
    async with box.sessions() as session:
        return await session.scalar(select(func.count()).select_from(InboundMail)) or 0


async def test_the_sync_does_not_file_a_sent_mail_again(box: Mailbox) -> None:
    await box.turn_on()
    anna = await contact(box)
    await box.run()
    assert (await send(box, anna)).status_code == 201

    assert await box.run() == (1, 0)

    assert len(await box.filed()) == 1
    assert await claims(box) == 1


async def test_reading_turned_on_later_does_not_file_it_again(box: Mailbox) -> None:
    anna = await contact(box)
    assert (await send(box, anna)).status_code == 201

    await box.turn_on()
    await box.run()

    assert box.gmail.called("search")
    assert len(await box.filed()) == 1


async def test_a_deleted_sent_mail_does_not_come_back(box: Mailbox) -> None:
    anna = await contact(box)
    created = (await send(box, anna)).json()
    await erase(box.client, box.account, f"/interactions/{created['id']}")

    await box.turn_on()
    await box.run()

    assert await box.filed() == []


async def test_filing_waits_for_a_mail_being_sent(box: Mailbox) -> None:
    await contact(box)
    mail = box.gmail.sent(ANNA)
    async with box.sessions() as sending, box.sessions() as syncing:
        user = await syncing.get(User, box.account.id)
        assert user is not None
        await one_at_a_time(sending, filing_lock(box.account.id))
        filing = asyncio.create_task(
            file_message(syncing, user, set(), box.gmail, "access-1", mail)
        )
        done, _ = await asyncio.wait({filing}, timeout=0.5)
        assert not done

        await sending.rollback()

        assert await asyncio.wait_for(filing, timeout=5) is True


async def test_filing_does_not_hold_the_lock_while_it_reads_the_mail(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A send must not wait on a slow Gmail, and one that finishes meanwhile
    is still seen."""
    await contact(box)
    mail = box.gmail.sent(ANNA)
    read = box.gmail.message

    async def sent_meanwhile(access: str, message_id: str) -> dict[str, Any] | None:
        async with box.sessions() as sending:
            assert await try_one_at_a_time(sending, filing_lock(box.account.id))
            sending.add(InboundMail(user_id=box.account.id, message_key=gmail_key(mail)))
            await sending.commit()
        return await read(access, message_id)

    monkeypatch.setattr(box.gmail, "message", sent_meanwhile)
    async with box.sessions() as syncing:
        user = await syncing.get(User, box.account.id)
        assert user is not None

        assert await file_message(syncing, user, set(), box.gmail, "access-1", mail) is False

    assert await box.filed() == []
