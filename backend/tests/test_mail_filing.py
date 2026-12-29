"""Which mail becomes an interaction, and how (app/mail_filing.py, #463, #602,
#622), through the reading run against a fake Gmail."""

import hashlib
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx2 import AsyncClient
from sqlalchemy import select

from app import mail_filing
from app.models import InboundMail
from tests.conftest import Account, create_resource, erase
from tests.fake_google import FakeGmail, FakeGoogle, text_part
from tests.gmail_helpers import ANNA, Mailbox, Sessions
from tests.test_sequences import deal, enroll, get_enrollment, template


@pytest.fixture
async def box(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    gmail: FakeGmail,
    session_factory: Sessions,
) -> Mailbox:
    mailbox = Mailbox(client, alice, google, gmail, session_factory)
    await mailbox.turn_on()
    return mailbox


async def read(box: Mailbox) -> list[dict[str, Any]]:
    assert await box.run() == (1, 0)
    return await box.filed()


async def claims(box: Mailbox) -> int:
    async with box.sessions() as session:
        return len((await session.scalars(select(InboundMail))).all())


# --- direction and links ------------------------------------------------------------


async def test_a_contacts_mail_becomes_a_done_inbound_email(box: Mailbox) -> None:
    anna = await box.contact()
    other = await box.contact("Anna too", email="x@y.example", email_secondary=ANNA)
    await box.contact("Cleo", email="cleo@c.example")
    when = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    box.gmail.add("Anna <ANNA@Acme.example>", cc="cleo@c.example", sent_at=when)

    [entry] = await read(box)

    assert (entry["kind"], entry["direction"], entry["done"]) == ("email", "inbound", True)
    assert (entry["subject"], entry["notes"]) == ("Our offer", "Hello")
    assert datetime.fromisoformat(entry["occurred_at"]) == when
    assert sorted(entry["contact_ids"]) == sorted([anna["id"], other["id"]])


async def test_a_sent_mail_links_every_contact_in_to_cc_and_bcc(box: Mailbox) -> None:
    anna = await box.contact()
    ben = await box.contact("Ben", email="x@y.example", email_secondary="ben@b.example")
    cleo = await box.contact("Cleo", email="cleo@c.example")
    await box.contact("Dora", email="dora@d.example")
    # The user's own address is never a match, even filed as a contact.
    await box.contact("Myself", email=box.account.email)
    box.gmail.sent(
        f'"Doe, Anna" <{ANNA}>, stranger@x.example',
        cc=f"BEN@b.example, {box.account.email}",
        bcc="cleo@c.example",
    )

    [entry] = await read(box)

    assert entry["direction"] == "outbound"
    assert sorted(entry["contact_ids"]) == sorted([anna["id"], ben["id"], cleo["id"]])


async def test_a_sent_mail_to_no_contact_is_not_filed(box: Mailbox) -> None:
    box.gmail.sent("stranger@x.example")

    assert await read(box) == []
    assert await claims(box) == 0
    assert box.gmail.called("message") == []


async def test_a_forged_own_sender_without_the_sent_label_is_dropped(box: Mailbox) -> None:
    await box.contact("Myself", email=box.account.email)
    await box.contact()
    box.gmail.add(box.account.email, to=ANNA)
    box.gmail.add("alice@gmail.example", to=ANNA)

    assert await read(box) == []


async def test_a_sent_mail_to_a_send_as_alias_only_is_not_filed(box: Mailbox) -> None:
    await box.contact("Alias", email="alias@work.example")
    box.gmail.aliases.append("Alias@work.example")
    box.gmail.sent("alias@work.example")

    assert await read(box) == []


@pytest.mark.parametrize("who", ["nobody", "archived", "bobs"])
async def test_a_mail_from_anyone_else_is_never_fetched_in_full(
    box: Mailbox, bob: Account, who: str
) -> None:
    if who == "archived":
        archived = await box.contact("Old Anna")
        await box.client.post(f"/contacts/{archived['id']}/archive", headers=box.account.headers)
    elif who == "bobs":
        await create_resource(box.client, bob, "/contacts/", {"name": "Bob's", "email": ANNA})
    box.gmail.add(ANNA)

    assert await read(box) == []

    assert box.gmail.called("message") == []
    assert await claims(box) == 0
    assert await box.filed(bob) == []


@pytest.mark.parametrize("label", ["DRAFT", "SPAM", "TRASH", "CHAT"])
async def test_drafts_spam_trash_and_chats_are_skipped(box: Mailbox, label: str) -> None:
    await box.contact()
    box.gmail.add(ANNA, labels=(label,))
    box.gmail.sent(ANNA, labels=("SENT", label))

    assert await read(box) == []
    assert box.gmail.called("message") == []


@pytest.mark.parametrize(
    "headers",
    [
        {"Auto-Submitted": "auto-replied"},
        {"auto-submitted": "auto-generated; reason=x"},
        {"X-Autoreply": "yes"},
        {"X-Autorespond": "yes"},
        {"Precedence": "auto_reply"},
        {"Precedence": "Bulk"},
        {"Precedence": "list"},
        {"List-Id": "<news.acme.example>"},
    ],
)
async def test_an_automatic_mail_is_skipped_in_both_directions(
    box: Mailbox, headers: dict[str, str]
) -> None:
    await box.contact()
    box.gmail.add(ANNA, headers=headers)
    box.gmail.sent(ANNA, headers=headers)

    assert await read(box) == []
    assert box.gmail.called("message") == []


@pytest.mark.parametrize("headers", [{"Auto-Submitted": "No"}, {"Precedence": "first-class"}])
async def test_a_mail_written_by_a_person_is_filed(box: Mailbox, headers: dict[str, str]) -> None:
    await box.contact()
    box.gmail.add(ANNA, headers=headers)

    assert len(await read(box)) == 1


# --- once ---------------------------------------------------------------------------


async def test_a_deleted_interaction_does_not_come_back(box: Mailbox) -> None:
    await box.contact()
    box.gmail.add(ANNA)
    [entry] = await read(box)

    deleted = await erase(box.client, box.account, f"/interactions/{entry['id']}")
    assert deleted.status_code == 204
    # The same mail again, as a catch-up search returns it.
    box.gmail.expired = True

    assert await read(box) == []


async def test_the_same_message_id_is_filed_once(box: Mailbox) -> None:
    await box.contact()
    box.gmail.sent(ANNA, message_id="<one@mail.example>")
    box.gmail.add(ANNA, message_id="<one@mail.example>")

    [entry] = await read(box)
    assert entry["direction"] == "outbound"


async def test_without_a_message_id_the_gmail_id_tells_mails_apart(box: Mailbox) -> None:
    await box.contact()
    box.gmail.add(ANNA, message_id="")
    box.gmail.add(ANNA, message_id="", subject="Another")

    assert len(await read(box)) == 2


@pytest.mark.parametrize("stored", ["<one@mail.example>", "one@mail.example"])
async def test_a_mail_brevo_filed_is_not_filed_again(box: Mailbox, stored: str) -> None:
    await box.contact()
    key = hashlib.sha256(json.dumps(["id", stored]).encode()).hexdigest()
    async with box.sessions() as session:
        session.add(InboundMail(user_id=box.account.id, message_key=key))
        await session.commit()
    box.gmail.add(ANNA, message_id="<one@mail.example>")

    assert await read(box) == []
    assert box.gmail.called("message") == []


# --- subject, date and text -----------------------------------------------------------


async def test_an_empty_and_an_encoded_subject(box: Mailbox) -> None:
    await box.contact()
    box.gmail.add(ANNA, subject="  ")
    box.gmail.add(ANNA, subject="=?utf-8?q?Gr=C3=BC=C3=9Fe?=")

    assert sorted(e["subject"] for e in await read(box)) == ["(no subject)", "Grüße"]


@pytest.mark.parametrize(
    "sender", ["(" * 3000 + ")" * 3000 + " a@b.example", "a:" * 5000], ids=["comments", "groups"]
)
async def test_a_header_that_cannot_be_parsed_does_not_stop_the_run(
    box: Mailbox, sender: str
) -> None:
    await box.contact()
    box.gmail.add(sender)
    box.gmail.add(ANNA)

    [entry] = await read(box)

    assert entry["direction"] == "inbound"
    # The cursor moved past both, so neither mail is read again.
    await read(box)
    assert box.gmail.called("history")[-1] == str(box.gmail.history_id)


@pytest.mark.parametrize(
    "sender",
    ["[ACME] Anna <anna@acme.example>", "info@firma.at <anna@acme.example>"],
    ids=["brackets", "address as name"],
)
async def test_an_odd_display_name_does_not_lose_the_sender(box: Mailbox, sender: str) -> None:
    await box.contact()
    box.gmail.add(sender)

    [entry] = await read(box)

    assert entry["direction"] == "inbound"


async def test_an_odd_display_name_does_not_drop_the_recipients(box: Mailbox) -> None:
    anna = await box.contact()
    maria = await box.contact("Maria", email="maria@kunde.at")
    box.gmail.sent("info@firma.at <info@firma.at>, maria@kunde.at", cc=f"[ACME] Anna <{ANNA}>")

    [entry] = await read(box)

    assert sorted(entry["contact_ids"]) == sorted([anna["id"], maria["id"]])


async def test_a_display_name_does_not_pass_as_the_sender(box: Mailbox) -> None:
    await box.contact()
    box.gmail.add(f"{ANNA} <mallory@example.org>")

    assert await read(box) == []


async def test_a_malformed_encoded_subject_is_kept_as_it_is(box: Mailbox) -> None:
    await box.contact()
    box.gmail.add(ANNA, subject="=?utf-8?b?abcde?=")

    [entry] = await read(box)

    assert entry["subject"] == "=?utf-8?b?abcde?="


async def test_a_future_date_means_now(box: Mailbox) -> None:
    await box.contact()
    before = datetime.now(UTC)
    box.gmail.add(ANNA, sent_at=datetime(2101, 1, 1, tzinfo=UTC))

    [entry] = await read(box)
    assert before <= datetime.fromisoformat(entry["occurred_at"]) <= datetime.now(UTC)


def multipart(*parts: dict[str, Any], mime_type: str = "multipart/mixed") -> dict[str, Any]:
    return {"mimeType": mime_type, "filename": "", "body": {"size": 0}, "parts": list(parts)}


async def test_plain_text_is_preferred_and_attachments_are_ignored(box: Mailbox) -> None:
    await box.contact()
    held_back = {
        "mimeType": "text/plain",
        "filename": "",
        "headers": [{"name": "Content-Disposition", "value": "attachment"}],
        "body": {"attachmentId": "x"},
    }
    box.gmail.add(
        ANNA,
        payload=multipart(
            text_part("a file", filename="notes.txt"),
            held_back,
            multipart(
                text_part("<p>html</p>", "text/html"),
                text_part("the text"),
                mime_type="multipart/alternative",
            ),
        ),
    )

    [entry] = await read(box)
    assert entry["notes"] == "the text"
    assert box.gmail.called("attachment") == []


@pytest.mark.parametrize("mime_type", ["text/plain", "text/html"])
async def test_a_body_held_back_from_the_message_is_fetched(box: Mailbox, mime_type: str) -> None:
    await box.contact()
    part = text_part("a large text", mime_type)
    box.gmail.attachments["big"] = part["body"]["data"]
    part["body"] = {"attachmentId": "big", "size": 12}
    box.gmail.add(ANNA, payload=multipart(part))

    [entry] = await read(box)
    assert entry["notes"] == "a large text"
    assert box.gmail.called("attachment") == ["big"]


async def test_a_deeply_nested_mail_does_not_stop_the_run(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await box.contact()
    payload = text_part("deep down")
    for _ in range(5000):
        payload = multipart(payload)
    gmail_id = box.gmail.add(ANNA, payload=payload)

    async def message(access: str, message_id: str) -> dict[str, Any]:
        # Not copied, as the fake does: that recurses too.
        return box.gmail.messages[gmail_id]

    monkeypatch.setattr(box.gmail, "message", message)

    [entry] = await read(box)
    assert entry["notes"] == "deep down"


async def test_an_html_only_mail_becomes_plain_text(box: Mailbox) -> None:
    await box.contact()
    html = (
        "<html><head><title>T</title><style>p {color: red}</style></head><body>"
        "<script>alert(1)</script><p>Hello\n  <b>Anna</b>,</p><div>see you &amp; bye</div>"
        "<ul><li>one</li><li>two</li></ul></body></html>"
    )
    box.gmail.add(ANNA, payload=text_part(html, "text/html"))

    [entry] = await read(box)
    assert entry["notes"] == "Hello Anna,\n\nsee you & bye\n\none\n\ntwo"


async def test_long_runs_of_spaces_in_html_are_collapsed_quickly(box: Mailbox) -> None:
    await box.contact()
    # Minutes with a pattern that backtracks over the spaces.
    html = "<p>a" + "<b> </b>" * 400_000 + "b</p>"
    box.gmail.add(ANNA, payload=text_part(html, "text/html"))
    started = time.monotonic()

    [entry] = await read(box)

    assert entry["notes"] == "a b"
    assert time.monotonic() - started < 30


@pytest.mark.parametrize("charset", ["utf-8", "iso-8859-1", "no-such-charset", "idna"])
async def test_text_is_decoded(box: Mailbox, charset: str) -> None:
    await box.contact()
    part = text_part("Grüße", charset="iso-8859-1" if charset != "utf-8" else "utf-8")
    part["headers"] = [{"name": "Content-Type", "value": f"text/plain; charset={charset}"}]
    box.gmail.add(ANNA, payload=part)

    [entry] = await read(box)
    assert entry["notes"] == ("Gr��e" if charset in ("no-such-charset", "idna") else "Grüße")


async def test_a_mail_without_text_has_no_notes(box: Mailbox) -> None:
    await box.contact()
    box.gmail.add(ANNA, payload=multipart())

    [entry] = await read(box)
    assert entry["notes"] is None


async def test_long_text_is_cut_and_bad_characters_are_dropped(box: Mailbox) -> None:
    await box.contact()
    box.gmail.add(ANNA, subject="Nul\x00byte", text="a\x00b" + "x" * 60_000)

    [entry] = await read(box)
    assert entry["subject"] == "Nulbyte"
    assert entry["notes"].startswith("abx")
    assert len(entry["notes"]) == 50_000
    assert entry["notes"].endswith("x\n\n[truncated]")


# --- sequences, failures and logs -----------------------------------------------------


async def test_a_reply_ends_a_running_sequence_but_an_auto_reply_does_not(box: Mailbox) -> None:
    anna = await box.contact()
    tpl = await template(box.client, box.account)
    the_deal = await deal(box.client, box.account, anna)
    await enroll(box.client, box.account, tpl["id"], the_deal["id"])

    box.gmail.add(ANNA, headers={"Auto-Submitted": "auto-replied"})
    await read(box)
    enrollment = await get_enrollment(box.client, box.account, the_deal["id"])
    assert enrollment["status"] == "active"

    box.gmail.add(ANNA, sent_at=datetime.now(UTC))
    await read(box)
    enrollment = await get_enrollment(box.client, box.account, the_deal["id"])
    assert enrollment["status"] == "replied"


async def test_an_unexpected_error_leaves_nothing_of_that_mail(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await box.contact()
    # Back-filled by this run, so the next mail is read by the history alone.
    await box.run()
    box.gmail.add(ANNA)

    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("Our offer")

    with monkeypatch.context() as patch:
        patch.setattr(mail_filing, "apply_create", broken)
        assert await box.run() == (0, 1)

    assert "RuntimeError" in caplog.text
    assert "Our offer" not in caplog.text
    assert await claims(box) == 0
    error = (await box.status())["last_error"]
    assert error == "The sync failed unexpectedly (RuntimeError)"

    # The retry files it.
    assert len(await read(box)) == 1
    assert (await box.status())["last_error"] is None


async def test_nothing_of_the_mail_reaches_the_logs(
    box: Mailbox, caplog: pytest.LogCaptureFixture
) -> None:
    await box.contact()
    await box.contact("Odd", email='"odd one"@acme.example'.replace('"', ""))
    caplog.set_level(logging.DEBUG, logger="app")
    box.gmail.add(ANNA)
    box.gmail.sent(ANNA, subject="Another offer")
    box.gmail.add("mallory@example.org")

    await read(box)

    records = [r for r in caplog.records if r.name.startswith("app")]
    assert any(r.name == "app.mail_filing" for r in records)
    logged = " ".join(f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in records)
    for secret in (ANNA, box.account.email, "mallory", "offer", "Hello", "odd", "access-1"):
        assert secret not in logged
