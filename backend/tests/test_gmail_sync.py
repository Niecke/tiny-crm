"""The mail reading run (app/gmail_sync.py, #622): the history cursor, the
back-fill, and what one failure may stop."""

from datetime import UTC, datetime, timedelta
from itertools import count

import pytest
from httpx2 import AsyncClient
from sqlalchemy import func, select, update

from app import gmail_sync
from app.auth.users import User
from app.db import try_one_at_a_time
from app.gmail_client import Message
from app.google_client import GoogleError
from app.models import GoogleMailBackfill, GoogleMailSync, InboundMail
from tests.conftest import Account, erase
from tests.fake_google import FakeGmail, FakeGoogle, connect, invalid_grant
from tests.gmail_helpers import ANNA, Mailbox, Sessions
from tests.test_sequences import deal, enroll, get_enrollment, template

OLD = timedelta(days=100)


@pytest.fixture
def box(
    client: AsyncClient,
    alice: Account,
    google: FakeGoogle,
    gmail: FakeGmail,
    session_factory: Sessions,
) -> Mailbox:
    return Mailbox(client, alice, google, gmail, session_factory)


def old_mail(box: Mailbox, sender: str = ANNA, **fields: object) -> str:
    return box.gmail.add(sender, sent_at=datetime.now(UTC) - OLD, **fields)  # type: ignore[arg-type]


async def cursor(box: Mailbox) -> str | None:
    async with box.sessions() as session:
        return await session.scalar(select(GoogleMailSync.history_id))


# --- new mail -------------------------------------------------------------------------


async def test_the_first_run_takes_the_cursor_and_the_next_reads_from_it(box: Mailbox) -> None:
    await box.turn_on()
    assert await cursor(box) == "100"
    assert (await box.status())["last_synced_at"] is not None
    await box.contact()
    await box.run()
    box.gmail.add(ANNA)

    await box.run()

    assert box.gmail.called("history")[-1] == "100"
    assert await cursor(box) == "101"
    assert len(await box.filed()) == 1


async def test_an_expired_cursor_leads_to_a_search(box: Mailbox) -> None:
    await box.contact()
    await box.turn_on()
    box.gmail.add(ANNA)
    box.gmail.expired = True

    assert await box.run() == (1, 0)

    query = box.gmail.called("search")[-1]
    assert query.startswith("after:")
    since = int(query.removeprefix("after:"))
    assert since == pytest.approx((datetime.now(UTC) - timedelta(days=1)).timestamp(), abs=60)
    assert len(await box.filed()) == 1
    assert await cursor(box) == "101"


async def test_a_failure_keeps_the_cursor_and_what_was_filed(box: Mailbox) -> None:
    await box.contact()
    await box.turn_on()
    box.gmail.add(ANNA)
    second = box.gmail.add(ANNA)
    box.gmail.fail[second] = GoogleError("Google answered HTTP 500 to messages.get")

    assert await box.run() == (0, 1)

    assert await cursor(box) == "100"
    assert len(await box.filed()) == 1
    status = await box.status()
    assert status["last_error"] == "Google answered HTTP 500 to messages.get"

    assert await box.run() == (1, 0)
    assert len(await box.filed()) == 2
    assert await cursor(box) == "102"
    assert (await box.status())["last_error"] is None


async def test_a_refused_grant_shows_on_the_account(box: Mailbox) -> None:
    await box.turn_on()
    box.google.refresh_error = invalid_grant()

    assert await box.run() == (0, 1)

    assert "reconnect Google" in (await box.status())["last_error"]


async def test_one_users_failure_does_not_stop_the_other(
    box: Mailbox, bob: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    await box.turn_on()
    await connect(box.client, bob, mail=True)
    real = box.google.refresh
    calls = count()

    async def first_fails(token: str) -> str:
        if next(calls) == 0:
            raise invalid_grant()
        return await real(token)

    monkeypatch.setattr(box.google, "refresh", first_fails)

    assert await box.run() == (1, 1)


async def test_each_user_gets_only_their_own_contacts_mail(box: Mailbox, bob: Account) -> None:
    await box.contact()
    await box.turn_on()
    await connect(box.client, bob, mail=True)
    old_mail(box)

    assert await box.run() == (2, 0)

    assert len(await box.filed()) == 1
    assert await box.filed(bob) == []


async def test_an_inactive_user_and_a_running_one_are_left_alone(box: Mailbox) -> None:
    await box.turn_on()
    async with box.sessions() as session:
        assert await try_one_at_a_time(session, gmail_sync.lock_key(box.account.id))
        assert await box.run() == (0, 0)
    async with box.sessions() as session:
        await session.execute(
            update(User).where(User.id == box.account.id).values(is_active=False)  # type: ignore[arg-type]
        )
        await session.commit()
    box.gmail.calls.clear()

    assert await box.run() == (0, 0)
    assert box.gmail.calls == []


async def test_turning_reading_off_during_a_run_ends_it_quietly(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await box.contact()
    await box.turn_on()
    box.gmail.add(ANNA)
    real = box.gmail.message

    async def turned_off(access: str, message_id: str) -> object:
        await box.client.delete("/google/mail", headers=box.account.headers)
        return await real(access, message_id)

    monkeypatch.setattr(box.gmail, "message", turned_off)

    assert await box.run() == (1, 0)
    assert (await box.status())["enabled"] is False


@pytest.mark.parametrize("email", ["alice@gmail.example", "new@gmail.example"])
@pytest.mark.parametrize("fails", [False, True])
async def test_reading_set_up_anew_during_a_run_is_left_alone(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch, email: str, fails: bool
) -> None:
    await box.contact()
    await box.turn_on()
    box.gmail.add(ANNA)
    real = box.gmail.message

    async def replaced(access: str, message_id: str) -> object:
        await box.client.delete("/google/connection", headers=box.account.headers)
        box.google.email = email
        await connect(box.client, box.account, mail=True)
        if fails:
            raise GoogleError("Google answered HTTP 401 to messages.get")
        return await real(access, message_id)

    monkeypatch.setattr(box.gmail, "message", replaced)

    await box.run()

    assert await box.filed() == []
    assert await cursor(box) is None
    status = await box.status()
    assert (status["enabled"], status["last_synced_at"], status["last_error"]) == (True, None, None)


# --- earlier mail ---------------------------------------------------------------------


async def test_a_contact_added_later_gets_their_earlier_mail_once(box: Mailbox) -> None:
    await box.turn_on()
    old_mail(box)
    box.gmail.sent(ANNA, sent_at=datetime.now(UTC) - OLD)
    box.gmail.add(ANNA, sent_at=datetime.now(UTC) - timedelta(days=731), subject="Too old")
    await box.run()
    assert await box.filed() == []
    anna = await box.contact(email="  Anna@ACME.example ")
    assert (await box.status())["backfill_pending"] == 1

    await box.run()
    await box.run()

    filed = await box.filed()
    assert sorted(e["direction"] for e in filed) == ["inbound", "outbound"]
    assert all(e["contact_ids"] == [anna["id"]] for e in filed)
    assert (await box.status())["backfill_pending"] == 0
    searches = box.gmail.called("search")
    assert len(searches) == 1
    assert searches[0].startswith(f"{{from:{ANNA} to:{ANNA} cc:{ANNA} bcc:{ANNA}}} after:")


async def test_an_imported_contact_gets_their_earlier_mail(box: Mailbox) -> None:
    await box.turn_on()
    old_mail(box)
    card = f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Anna\r\nEMAIL:{ANNA}\r\nEND:VCARD\r\n"
    imported = await box.client.post(
        "/contacts/import/vcard",
        files={"file": ("a.vcf", card.encode(), "text/vcard")},
        headers=box.account.headers,
    )
    assert imported.status_code < 300, imported.text

    await box.run()

    assert len(await box.filed()) == 1


async def test_a_new_second_address_is_searched(box: Mailbox) -> None:
    await box.turn_on()
    old_mail(box, "anna@new.example")
    anna = await box.contact()
    await box.run()
    assert await box.filed() == []

    changed = await box.client.patch(
        f"/contacts/{anna['id']}",
        json={"email_secondary": "anna@new.example", "version": anna["version"]},
        headers=box.account.headers,
    )
    assert changed.status_code == 200, changed.text
    await box.run()

    assert len(await box.filed()) == 1


async def test_a_restored_contact_is_searched_again(box: Mailbox) -> None:
    await box.turn_on()
    anna = await box.contact()
    await box.run()
    path = f"/contacts/{anna['id']}"
    await box.client.post(f"{path}/archive", headers=box.account.headers)
    old_mail(box)
    await box.run()
    async with box.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(GoogleMailBackfill)) == 0

    await box.client.post(f"{path}/restore", headers=box.account.headers)
    await box.run()

    assert len(await box.filed()) == 1


async def test_a_second_contact_is_linked_to_the_mail_already_filed(box: Mailbox) -> None:
    await box.turn_on()
    anna = await box.contact()
    ben = "ben@b.example"
    box.gmail.sent(f"{ANNA}, {ben}", sent_at=datetime.now(UTC) - OLD)
    await box.run()
    [first] = await box.filed()

    other = await box.contact("Ben", email=ben)
    await box.run()

    [entry] = await box.filed()
    assert entry["id"] == first["id"]
    assert sorted(entry["contact_ids"]) == sorted([anna["id"], other["id"]])
    assert entry["version"] == first["version"] + 1


async def test_a_deleted_mail_is_not_brought_back_for_a_second_contact(box: Mailbox) -> None:
    await box.turn_on()
    await box.contact()
    box.gmail.sent(f"{ANNA}, ben@b.example", sent_at=datetime.now(UTC) - OLD)
    await box.run()
    [entry] = await box.filed()
    await erase(box.client, box.account, f"/interactions/{entry['id']}")

    await box.contact("Ben", email="ben@b.example")
    await box.run()

    assert await box.filed() == []
    async with box.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(InboundMail)) == 1


async def test_earlier_mail_does_not_end_a_sequence_started_since(box: Mailbox) -> None:
    await box.turn_on()
    anna = await box.contact()
    tpl = await template(box.client, box.account)
    the_deal = await deal(box.client, box.account, anna)
    await enroll(box.client, box.account, tpl["id"], the_deal["id"])
    old_mail(box)

    await box.run()

    assert len(await box.filed()) == 1
    enrollment = await get_enrollment(box.client, box.account, the_deal["id"])
    assert enrollment["status"] == "active"


async def test_own_and_unusable_addresses_are_never_searched(box: Mailbox) -> None:
    await box.turn_on()
    await box.contact("Myself", email=box.account.email)
    async with box.sessions() as session:
        # The API refuses such an address; an import may still hold one.
        from app.models import Contact

        session.add(Contact(user_id=box.account.id, name="Odd", email="a{b}@x.example", tags=[]))
        await session.commit()

    await box.run()

    assert box.gmail.called("search") == []
    assert (await box.status())["backfill_pending"] == 0


async def test_a_long_run_renews_the_access_token(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await box.contact()
    await box.turn_on()
    box.gmail.add(ANNA)
    box.gmail.add(ANNA)
    ticks = count(step=gmail_sync.ACCESS_SECONDS + 1)
    monkeypatch.setattr(gmail_sync, "_clock", lambda: next(ticks))
    tokens = count(1)
    used: list[str] = []

    async def fresh(refresh_token: str) -> str:
        return f"access-{next(tokens)}"

    real = box.gmail.headers

    async def headers(access: str, message_id: str) -> Message | None:
        used.append(access)
        return await real(access, message_id)

    monkeypatch.setattr(box.google, "refresh", fresh)
    monkeypatch.setattr(box.gmail, "headers", headers)

    assert await box.run() == (1, 0)

    assert used[:2] == ["access-1", "access-2"]


async def test_after_the_time_limit_the_next_run_goes_on(
    box: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    await box.turn_on()
    await box.contact()
    await box.contact("Ben", email="ben@b.example")
    ticks = count(step=gmail_sync.BACKFILL_SECONDS)
    monkeypatch.setattr(gmail_sync, "_clock", lambda: next(ticks))

    assert await box.run() == (1, 0)

    assert len(box.gmail.called("search")) == 1
    assert (await box.status())["backfill_pending"] == 1
    await box.run()
    assert (await box.status())["backfill_pending"] == 0
