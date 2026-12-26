"""Filing mail sent by BCC (#463) or forwarded by Gmail (#602): the webhook Brevo
posts to, and what it files.

The payload builder follows the sample on
https://developers.brevo.com/docs/inbound-parse-webhooks.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx2 import AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import inbound_mail
from app.auth.mail_inbox import InboundMail, MailInbox
from app.auth.users import User
from app.config import settings
from app.models import IntegrationOutcome
from app.models.interaction import Interaction
from app.routers.inbound_mail import MAX_WEBHOOK_BODY_BYTES
from tests.conftest import Account, create_resource, erase
from tests.test_mail_inbox import DOMAIN, SECRET, URL, read, turn_on
from tests.test_sequences import deal, enroll, get_enrollment, template

WEBHOOK = "/inbound-mail/brevo"
BEARER = {"Authorization": f"Bearer {SECRET}"}
ANNA = "anna@acme.example"


@pytest.fixture(autouse=True)
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "inbound_mail_domain", DOMAIN)
    monkeypatch.setattr(settings, "inbound_mail_secret", SECRET)


@pytest.fixture
async def inbox(client: AsyncClient, alice: Account) -> str:
    """Alice's inbox address."""
    address: str = (await turn_on(client, alice))["address"]
    return address


def box(address: str) -> dict[str, str]:
    return {"Name": "Some One", "Address": address}


def mail(
    inbox: str,
    *,
    sender: str = "alice@example.com",
    to: tuple[str, ...] = (ANNA,),
    cc: tuple[str, ...] = (),
    **fields: object,
) -> dict[str, Any]:
    return {
        "Uuid": ["f8d3a4b2-0000-0000-0000-000000000000"],
        "MessageId": "<one@mail.example>",
        "InReplyTo": None,
        "From": box(sender),
        "To": [box(a) for a in to],
        "Recipients": [*to, *cc, inbox],
        "Cc": [box(a) for a in cc],
        "ReplyTo": None,
        "SentAtDate": "Mon, 21 Dec 2026 10:30:00 +0100",
        "Subject": "Our offer",
        "RawHtmlBody": "<p>Hello <b>Anna</b></p>",
        "RawTextBody": "Hello Anna (raw)",
        "ExtractedMarkdownMessage": "Hello Anna",
        "SpamScore": 3.3,
        "Attachments": [{"Name": "offer.pdf", "DownloadToken": "x"}],
        "Headers": {"Received": ["a", "b"]},
        **fields,
    }


async def deliver(client: AsyncClient, *items: object) -> Response:
    return await client.post(WEBHOOK, json={"items": list(items)}, headers=BEARER)


async def filed(client: AsyncClient, account: Account, **params: str) -> list[dict[str, Any]]:
    response = await client.get("/interactions/", params=params, headers=account.headers)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


async def contact(
    client: AsyncClient, account: Account, name: str, **fields: str
) -> dict[str, Any]:
    return await create_resource(client, account, "/contacts/", {"name": name, **fields})


# --- who may post -------------------------------------------------------------


@pytest.mark.parametrize("unset", ["inbound_mail_domain", "inbound_mail_secret"])
async def test_an_unconfigured_webhook_answers_503(
    client: AsyncClient,
    alice: Account,
    inbox: str,
    monkeypatch: pytest.MonkeyPatch,
    unset: str,
) -> None:
    monkeypatch.setattr(settings, unset, None)

    assert (await deliver(client, mail(inbox))).status_code == 503
    assert await filed(client, alice) == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Bearer "},
        {"Authorization": f"Basic {SECRET}"},
        {"Authorization": b"Bearer \xff"},
    ],
)
async def test_without_the_secret_nothing_is_written(
    client: AsyncClient, alice: Account, inbox: str, headers: dict[str, str]
) -> None:
    response = await client.post(WEBHOOK, json={"items": [mail(inbox)]}, headers=headers)

    assert response.status_code == 401
    assert await filed(client, alice) == []
    assert (await read(client, alice))["last_used_at"] is None


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"items": 1}'])
async def test_a_body_without_items_is_refused(client: AsyncClient, body: bytes) -> None:
    response = await client.post(WEBHOOK, content=body, headers=BEARER)
    assert response.status_code == 400


# --- what is filed ------------------------------------------------------------


async def test_a_sent_mail_becomes_a_done_outbound_email(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    anna = await contact(client, alice, "Anna", email=ANNA)

    assert (await deliver(client, mail(inbox))).status_code == 204

    [entry] = await filed(client, alice)
    assert entry["kind"] == "email"
    assert entry["direction"] == "outbound"
    assert entry["done"] is True
    assert entry["subject"] == "Our offer"
    assert entry["notes"] == "Hello Anna"
    assert datetime.fromisoformat(entry["occurred_at"]) == datetime(2026, 12, 21, 9, 30, tzinfo=UTC)
    assert entry["contact_ids"] == [anna["id"]]
    assert entry["deal_ids"] == []
    assert (await read(client, alice))["last_used_at"] is not None


async def test_every_contact_in_to_and_cc_is_linked(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    anna = await contact(client, alice, "Anna", email="  Anna@ACME.example ")
    ben = await contact(client, alice, "Ben", email="x@y.example", email_secondary="ben@b.example")
    cleo = await contact(client, alice, "Cleo", email="cleo@c.example")
    await contact(client, alice, "Dora", email="dora@d.example")
    # The user's own address is never a match, even filed as a contact.
    await contact(client, alice, "Myself", email=alice.email)

    await deliver(
        client,
        mail(inbox, to=(ANNA, "BEN@b.example"), cc=("cleo@c.example", alice.email, ANNA)),
    )

    [entry] = await filed(client, alice)
    assert sorted(entry["contact_ids"]) == sorted([anna["id"], ben["id"], cleo["id"]])


async def test_archived_and_other_users_contacts_are_not_linked(
    client: AsyncClient, alice: Account, bob: Account, inbox: str
) -> None:
    archived = await contact(client, alice, "Old Anna", email=ANNA)
    await client.post(f"/contacts/{archived['id']}/archive", headers=alice.headers)
    await contact(client, bob, "Bob's Anna", email=ANNA)

    await deliver(client, mail(inbox))

    [entry] = await filed(client, alice)
    assert entry["contact_ids"] == []
    assert await filed(client, bob) == []


async def test_a_mail_matching_nobody_is_filed_unlinked(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await deliver(client, mail(inbox))

    [entry] = await filed(client, alice, unlinked="true")
    assert entry["contact_ids"] == []
    contacts = await client.get("/contacts/", headers=alice.headers)
    assert contacts.json()["total"] == 0


@pytest.mark.parametrize("shape", ["strings", "mailboxes"])
async def test_both_shapes_of_recipients_and_an_upper_cased_address(
    client: AsyncClient, alice: Account, inbox: str, shape: str
) -> None:
    shouted = inbox.upper()
    recipients: list[object] = [shouted] if shape == "strings" else [box(shouted)]

    await deliver(client, mail(inbox, Recipients=recipients))

    assert len(await filed(client, alice)) == 1


async def test_a_mail_to_two_inboxes_is_filed_for_each(
    client: AsyncClient, alice: Account, bob: Account, inbox: str
) -> None:
    bobs = (await turn_on(client, bob))["address"]
    await client.patch(URL, json={"senders": [alice.email]}, headers=bob.headers)

    await deliver(client, mail(inbox, Recipients=[inbox, bobs]))

    assert len(await filed(client, alice)) == 1
    assert len(await filed(client, bob)) == 1


async def test_only_own_addresses_and_contacts_file(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    stranger = mail(inbox, sender="mallory@example.org")
    assert (await deliver(client, stranger)).status_code == 204
    assert await filed(client, alice) == []

    await client.patch(URL, json={"senders": ["me@work.example"]}, headers=alice.headers)
    await deliver(client, mail(inbox, sender="Me@Work.example"))

    assert len(await filed(client, alice)) == 1


@pytest.mark.parametrize(
    "address",
    ["0" * 32 + f"@{DOMAIN}", "{token}@elsewhere.example", f"@{DOMAIN}", "nonsense"],
)
async def test_an_unknown_address_files_nothing(
    client: AsyncClient, alice: Account, inbox: str, address: str
) -> None:
    recipient = address.format(token=inbox.split("@")[0])

    response = await deliver(client, mail(inbox, Recipients=[recipient]))

    assert response.status_code == 204
    assert await filed(client, alice) == []


@pytest.mark.parametrize("retire", ["replace", "off"])
async def test_a_retired_address_files_nothing(
    client: AsyncClient, alice: Account, inbox: str, retire: str
) -> None:
    if retire == "replace":
        await turn_on(client, alice)
    else:
        await client.delete(URL, headers=alice.headers)

    await deliver(client, mail(inbox))

    assert await filed(client, alice) == []


async def test_an_inactive_user_files_nothing(
    client: AsyncClient,
    alice: Account,
    inbox: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await session.execute(
            update(User).where(User.id == alice.id).values(is_active=False)  # type: ignore[arg-type]
        )
        await session.commit()

    assert (await deliver(client, mail(inbox))).status_code == 204

    async with session_factory() as session:
        assert (await session.scalars(select(Interaction))).all() == []


# --- twice --------------------------------------------------------------------


async def test_a_redelivery_files_nothing_even_after_a_delete(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await deliver(client, mail(inbox))
    assert (await deliver(client, mail(inbox))).status_code == 204
    [entry] = await filed(client, alice)

    deleted = await erase(client, alice, f"/interactions/{entry['id']}")
    assert deleted.status_code == 204
    await deliver(client, mail(inbox))

    assert await filed(client, alice) == []


async def test_without_a_message_id_the_content_tells_mails_apart(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    first = mail(inbox, MessageId="")
    await deliver(client, first, first, mail(inbox, MessageId=None, Subject="Another"))

    assert sorted(e["subject"] for e in await filed(client, alice)) == ["Another", "Our offer"]


# --- dates, subject and text --------------------------------------------------


@pytest.mark.parametrize(
    "sent_at",
    [None, "", "yesterday", "Fri, 01 Jan 2100 10:00:00 +0000", "Fri, 31 Dec 9999 23:59:59 -0100"],
)
async def test_a_missing_bad_or_future_date_means_now(
    client: AsyncClient, alice: Account, inbox: str, sent_at: str | None
) -> None:
    before = datetime.now(UTC)

    await deliver(client, mail(inbox, SentAtDate=sent_at))

    [entry] = await filed(client, alice)
    occurred = datetime.fromisoformat(entry["occurred_at"])
    assert before - timedelta(seconds=1) <= occurred <= datetime.now(UTC)


async def test_a_date_without_a_zone_is_utc(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await deliver(client, mail(inbox, SentAtDate="Mon, 21 Dec 2026 10:30:00 -0000"))

    [entry] = await filed(client, alice)
    assert datetime.fromisoformat(entry["occurred_at"]) == datetime(
        2026, 12, 21, 10, 30, tzinfo=UTC
    )


async def test_an_empty_subject_and_the_text_fallback(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await deliver(client, mail(inbox, Subject="  ", ExtractedMarkdownMessage=""))

    [entry] = await filed(client, alice)
    assert entry["subject"] == "(no subject)"
    assert entry["notes"] == "Hello Anna (raw)"


async def test_html_is_never_the_notes(client: AsyncClient, alice: Account, inbox: str) -> None:
    await deliver(client, mail(inbox, ExtractedMarkdownMessage=None, RawTextBody=None))

    [entry] = await filed(client, alice)
    assert entry["notes"] is None


async def test_long_text_is_cut_and_says_so(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await deliver(client, mail(inbox, ExtractedMarkdownMessage="x" * 60_000))

    [entry] = await filed(client, alice)
    assert len(entry["notes"]) == 50_000
    assert entry["notes"].endswith("x\n\n[truncated]")


async def test_characters_the_database_refuses_are_dropped(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    response = await deliver(
        client, mail(inbox, Subject="Nul\x00byte", ExtractedMarkdownMessage="a\x00b")
    )

    assert response.status_code == 204
    [entry] = await filed(client, alice)
    assert (entry["subject"], entry["notes"]) == ("Nulbyte", "ab")


# --- incoming mail ------------------------------------------------------------


def incoming(inbox: str, *, sender: str = ANNA, **fields: Any) -> dict[str, Any]:
    """A contact's mail to Alice, forwarded: the envelope names the inbox only."""
    fields.setdefault("Recipients", [inbox])
    return mail(inbox, sender=sender, to=("alice@example.com",), **fields)


async def nothing_was_kept(
    client: AsyncClient, alice: Account, factory: async_sessionmaker[AsyncSession]
) -> None:
    assert await filed(client, alice) == []
    assert (await read(client, alice))["last_used_at"] is None
    async with factory() as session:
        assert (await session.scalars(select(InboundMail))).all() == []


async def test_a_contacts_mail_becomes_a_done_inbound_email(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    anna = await contact(client, alice, "Anna", email=ANNA)

    assert (await deliver(client, incoming(inbox))).status_code == 204

    [entry] = await filed(client, alice)
    assert entry["kind"] == "email"
    assert entry["direction"] == "inbound"
    assert entry["done"] is True
    assert entry["subject"] == "Our offer"
    assert entry["notes"] == "Hello Anna"
    assert datetime.fromisoformat(entry["occurred_at"]) == datetime(2026, 12, 21, 9, 30, tzinfo=UTC)
    assert entry["contact_ids"] == [anna["id"]]
    assert (await read(client, alice))["last_used_at"] is not None


async def test_every_contact_holding_the_sender_is_linked_and_no_other(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    anna = await contact(client, alice, "Anna", email="x@y.example", email_secondary=ANNA)
    other = await contact(client, alice, "Anna too", email="  Anna@ACME.example ")
    await contact(client, alice, "Cleo", email="cleo@c.example")

    await deliver(client, incoming(inbox, sender=" ANNA@Acme.example ", Cc=[box("cleo@c.example")]))

    [entry] = await filed(client, alice)
    assert sorted(entry["contact_ids"]) == sorted([anna["id"], other["id"]])


@pytest.mark.parametrize("who", ["nobody", "archived", "bobs"])
async def test_a_mail_from_anyone_else_is_dropped(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    inbox: str,
    session_factory: async_sessionmaker[AsyncSession],
    who: str,
) -> None:
    if who == "archived":
        archived = await contact(client, alice, "Old Anna", email=ANNA)
        await client.post(f"/contacts/{archived['id']}/archive", headers=alice.headers)
    elif who == "bobs":
        await contact(client, bob, "Bob's Anna", email=ANNA)

    assert (await deliver(client, incoming(inbox))).status_code == 204

    await nothing_was_kept(client, alice, session_factory)
    assert await filed(client, bob) == []


async def test_a_dropped_mail_is_filed_once_its_sender_is_a_contact(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await deliver(client, incoming(inbox))
    await contact(client, alice, "Anna", email=ANNA)

    await deliver(client, incoming(inbox))

    assert len(await filed(client, alice)) == 1


async def test_a_bcc_mail_that_comes_back_is_not_filed_again(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await contact(client, alice, "Anna", email=ANNA)

    await deliver(client, mail(inbox), incoming(inbox))

    [entry] = await filed(client, alice)
    assert entry["direction"] == "outbound"


async def test_a_contacts_mail_delivered_twice_is_filed_once(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await contact(client, alice, "Anna", email=ANNA)

    await deliver(client, incoming(inbox), incoming(inbox))

    [entry] = await filed(client, alice)
    assert entry["direction"] == "inbound"


async def test_an_own_address_that_is_also_a_contact_stays_outbound(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await contact(client, alice, "Myself", email=alice.email)

    await deliver(client, mail(inbox))

    [entry] = await filed(client, alice)
    assert entry["direction"] == "outbound"


@pytest.mark.parametrize(
    "headers",
    [
        {"Auto-Submitted": "auto-replied"},
        {"auto-submitted": "auto-generated; reason=x"},
        {"X-Autoreply": "yes"},
        {"X-Autorespond": ""},
        {"Precedence": "auto_reply"},
        {"Precedence": "Bulk"},
        {"Precedence": ["list"]},
        {"List-Id": "<news.acme.example>"},
    ],
)
async def test_an_automatic_mail_is_dropped(
    client: AsyncClient,
    alice: Account,
    inbox: str,
    session_factory: async_sessionmaker[AsyncSession],
    headers: dict[str, object],
) -> None:
    await contact(client, alice, "Anna", email=ANNA)

    assert (await deliver(client, incoming(inbox, Headers=headers))).status_code == 204

    await nothing_was_kept(client, alice, session_factory)


@pytest.mark.parametrize("headers", [None, {"Auto-Submitted": "No"}, {"Precedence": "first-class"}])
async def test_a_mail_written_by_a_person_is_filed(
    client: AsyncClient, alice: Account, inbox: str, headers: dict[str, str] | None
) -> None:
    await contact(client, alice, "Anna", email=ANNA)

    await deliver(client, incoming(inbox, Headers=headers))

    assert len(await filed(client, alice)) == 1


async def test_a_reply_ends_a_running_sequence_but_an_auto_reply_does_not(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    anna = await contact(client, alice, "Anna", email=ANNA)
    tpl = await template(client, alice)
    the_deal = await deal(client, alice, anna)
    await enroll(client, alice, tpl["id"], the_deal["id"])

    await deliver(client, incoming(inbox, Headers={"Auto-Submitted": "auto-replied"}))
    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "active"

    await deliver(client, incoming(inbox, SentAtDate=None))
    assert (await get_enrollment(client, alice, the_deal["id"]))["status"] == "replied"


# --- Gmail's forwarding confirmation -----------------------------------------

GMAIL = "forwarding-noreply@google.com"
CONFIRM = "https://mail-settings.google.com/mail/vf-%5BANGjdJ9%5D-Ab_cd"
CANCEL = "https://mail-settings.google.com/mail/uf-%5BANGjdJ9%5D-Ab_cd"


def confirmation(
    inbox: str,
    *,
    body: str,
    subject: str = "Gmail Forwarding Confirmation",
    sender: str = GMAIL,
    **fields: Any,
) -> dict[str, Any]:
    fields.setdefault("Recipients", [inbox])
    fields.setdefault("RawTextBody", body)
    fields.setdefault("ExtractedMarkdownMessage", None)
    return mail(inbox, sender=sender, to=(inbox,), Subject=subject, **fields)


@pytest.mark.parametrize(
    ("fields", "code", "link"),
    [
        ({"subject": "(#123456789) Gmail Forwarding", "body": "Hi"}, "123456789", None),
        ({"body": "Confirmation Code: 987654321\n"}, "987654321", None),
        ({"body": f"Click:\n{CONFIRM}\nTo cancel:\n{CANCEL}"}, None, CONFIRM),
        (
            {"body": "<https://mail.google.com/mail/vf-abc>."},
            None,
            "https://mail.google.com/mail/vf-abc",
        ),
        (
            {"body": "", "ExtractedMarkdownMessage": f"[{CONFIRM}]({CONFIRM})"},
            None,
            CONFIRM,
        ),
        ({"subject": "(#123456789)", "body": CONFIRM}, "123456789", CONFIRM),
    ],
)
async def test_a_confirmation_is_kept_and_not_filed(
    client: AsyncClient,
    alice: Account,
    inbox: str,
    session_factory: async_sessionmaker[AsyncSession],
    fields: dict[str, str],
    code: str | None,
    link: str | None,
) -> None:
    # A contact with Google's address, and an automatic header, change nothing.
    await contact(client, alice, "Google", email=GMAIL)
    item = confirmation(inbox, Headers={"Auto-Submitted": "auto-generated"}, **fields)

    assert (await deliver(client, item)).status_code == 204

    forwarding = (await read(client, alice))["forwarding"]
    assert (forwarding["code"], forwarding["link"]) == (code, link)
    await nothing_was_kept(client, alice, session_factory)


async def test_a_newer_confirmation_replaces_the_older(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    await deliver(client, confirmation(inbox, subject="(#111111111)", body=CONFIRM))
    await deliver(client, confirmation(inbox, subject="(#222222222)", body="Hi"))

    forwarding = (await read(client, alice))["forwarding"]
    assert (forwarding["code"], forwarding["link"]) == ("222222222", None)


@pytest.mark.parametrize(
    "body",
    [
        CANCEL,
        "https://evil.example/mail/vf-abc",
        "https://mail.google.com.evil.example/mail/vf-abc",
        "http://mail.google.com/mail/vf-abc",
        "https://mail.google.com/mail/vf-" + "a" * 2048,
        "https://mail.google.com/mail/vf-/../uf-abc",
        "https://mail.google.com/mail/vf-a/./b",
        "https://mail.google.com/mail/vf-/%2E%2e/uf-abc",
    ],
)
async def test_only_googles_confirm_link_is_kept(
    client: AsyncClient, alice: Account, inbox: str, body: str
) -> None:
    await deliver(client, confirmation(inbox, body=body))

    assert (await read(client, alice))["forwarding"] is None


async def test_the_confirmation_of_another_sender_is_not_kept(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    item = confirmation(inbox, subject="(#123456789)", body=CONFIRM, sender="x@google.com")

    await deliver(client, item)

    assert (await read(client, alice))["forwarding"] is None


# --- failures and logs --------------------------------------------------------


async def test_a_malformed_item_does_not_lose_the_others(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    response = await deliver(client, {"Subject": "no sender"}, "nonsense", mail(inbox))

    assert response.status_code == 204
    assert len(await filed(client, alice)) == 1


async def test_an_unexpected_error_asks_for_a_retry_and_leaves_nothing(
    client: AsyncClient,
    alice: Account,
    inbox: str,
    monkeypatch: pytest.MonkeyPatch,
    session_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("Our offer")

    with monkeypatch.context() as patch:
        patch.setattr(inbound_mail, "apply_create", broken)
        assert (await deliver(client, mail(inbox))).status_code == 429

    assert "RuntimeError" in caplog.text
    assert "Our offer" not in caplog.text
    async with session_factory() as session:
        assert (await session.scalars(select(InboundMail))).all() == []
        assert (await session.scalars(select(Interaction))).all() == []
        [row] = (await session.scalars(select(MailInbox))).all()
        assert row.last_used_at is None

    # The retry files it.
    assert (await deliver(client, mail(inbox))).status_code == 204
    assert len(await filed(client, alice)) == 1


async def test_nothing_of_the_mail_reaches_the_logs(
    client: AsyncClient, alice: Account, inbox: str, caplog: pytest.LogCaptureFixture
) -> None:
    await contact(client, alice, "Anna", email=ANNA)
    caplog.set_level(logging.DEBUG, logger="app")

    await deliver(
        client,
        mail(inbox),
        mail(inbox),
        mail(inbox, sender="mallory@example.org"),
        incoming(inbox, MessageId="<two@mail.example>"),
        confirmation(inbox, subject="(#987654321) Forwarding", body=f"Confirm: {CONFIRM}"),
        confirmation(inbox, body="Nothing to read"),
        {"From": "mallory@example.org", "Subject": "Our offer"},
    )

    # Only the app's own records: the test client logs the URL it requested.
    records = [r for r in caplog.records if r.name.startswith("app")]
    assert any(r.name == "app.inbound_mail" for r in records)
    logged = " ".join(f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in records)
    secrets = (inbox.split("@")[0], SECRET, ANNA, alice.email, "mallory", "offer", "Hello")
    for secret in (*secrets, "987654321", "vf-", "Nothing to read"):
        assert secret not in logged


# --- size ---------------------------------------------------------------------


async def test_a_mail_over_the_default_body_limit_is_filed(
    client: AsyncClient, alice: Account, inbox: str
) -> None:
    html = "<p>" + "x" * (3 * 1024 * 1024) + "</p>"

    response = await deliver(client, mail(inbox, RawHtmlBody=html))

    assert response.status_code == 204, response.text
    assert len(await filed(client, alice)) == 1


@pytest.mark.parametrize(("headers", "status"), [(BEARER, 413), ({}, 401)], ids=["token", "none"])
async def test_a_body_over_the_webhook_limit_is_refused(
    client: AsyncClient, headers: dict[str, str], status: int
) -> None:
    response = await client.post(
        WEBHOOK,
        content=b"x" * (MAX_WEBHOOK_BODY_BYTES + 1),
        headers={**headers, "Content-Type": "application/json"},
    )

    assert response.status_code == status, response.text


async def test_a_wrong_token_records_nothing(
    client: AsyncClient, inbox: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """Anyone on the internet can send one, and must not turn the entry red."""
    response = await client.post(WEBHOOK, json={"items": []}, headers={})
    assert response.status_code == 401

    async with session_factory() as session:
        assert await session.get(IntegrationOutcome, "inbound_mail") is None

    assert (await deliver(client, mail(inbox))).status_code == 204
    async with session_factory() as session:
        row = await session.get(IntegrationOutcome, "inbound_mail")
    assert row is not None and row.last_ok_at is not None
