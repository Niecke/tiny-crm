"""An in-memory Google account for the sync tests: OAuth, the People API and
Gmail (FakeGmail, implementing app.gmail_client.GmailClient).

Implements app.google_client.PeopleClient against a dict of people, with the
behaviour the sync relies on — sync tokens that hand out only what changed
(deletes as tombstones), etags that must match, updates that replace exactly
the named person fields — and a log of every call, so a test can say what was
sent to Google and what was not.
"""

from __future__ import annotations

import base64
import copy
import email
import email.policy
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from cryptography.fernet import Fernet
from httpx2 import AsyncClient

from app.config import settings
from app.gmail_client import Added, HistoryExpired, Message, get_gmail_client
from app.google_client import (
    GMAIL_SCOPE,
    GMAIL_SEND_SCOPE,
    SCOPES,
    Connections,
    EtagMismatch,
    GoogleAuthError,
    GoogleError,
    GrantedTokens,
    SyncTokenExpired,
    get_people_client,
)
from app.google_mapping import (
    UPDATE_PERSON_FIELDS,
    Fields,
    Person,
    apply_fields_to_person,
    person_to_fields,
)
from app.main import app
from app.routers.google import NONCE_COOKIE

if TYPE_CHECKING:
    from tests.conftest import Account

GOOD_CODE = "good-code"
MUTATIONS = {"create", "update", "update_one", "delete", "add_to_group", "create_group", "revoke"}


class FakeGoogle:
    def __init__(self, email: str = "alice@gmail.example") -> None:
        self.email = email
        self.refresh_token = "refresh-1"
        self.people: dict[str, Person] = {}
        self.tombstones: dict[str, int] = {}
        self.groups: dict[str, str] = {}  # name → resource name
        self.calls: list[tuple[str, Any]] = []
        self.revoked: list[str] = []
        self.refresh_error: Exception | None = None
        self.expire_next_sync_token = False
        # The batch update fails, and the contact is "edited" in Google
        # between the read and the write, so the first single update fails too.
        self.etag_race: str | None = None
        # The Gmail box of the consent screen: left unticked, and what Google
        # remembers of earlier grants (include_granted_scopes).
        self.refuse_mail = False
        self.mail_granted = False
        self.asked_mail = False
        # The same for the box that lets the app send mail.
        self.refuse_send = False
        self.send_granted = False
        self.asked_send = False
        self.login_hint: str | None = None
        self._seq = 0
        self._next_id = 0

    # --- Test helpers --------------------------------------------------------

    def _bump(self, person: Person, at: datetime | None = None) -> None:
        self._seq += 1
        person["_seq"] = self._seq
        person["etag"] = f"etag-{self._seq}"
        when = (at or datetime.now(UTC)).isoformat().replace("+00:00", "Z")
        person["metadata"] = {"sources": [{"type": "CONTACT", "updateTime": when}]}

    def label(self) -> str:
        return self.groups[settings.google_sync_label]

    def add(self, fields: Fields, labelled: bool = True, **extra: Any) -> str:
        self._next_id += 1
        name = f"people/c{self._next_id}"
        person = {**apply_fields_to_person({}, fields), **extra, "resourceName": name}
        if labelled:
            person["memberships"] = [
                {"contactGroupMembership": {"contactGroupResourceName": self._group()}}
            ]
        self._bump(person)
        self.people[name] = person
        return name

    def _group(self) -> str:
        label = settings.google_sync_label
        return self.groups.setdefault(label, f"contactGroups/{label.lower()}")

    def edit(self, name: str, at: datetime | None = None, **fields: str | None) -> None:
        """An edit made on the phone."""
        person = apply_fields_to_person(self.people[name], fields)
        self._bump(person, at)
        self.people[name] = person

    def unlabel(self, name: str) -> None:
        person = self.people[name]
        person["memberships"] = []
        self._bump(person)

    def remove(self, name: str) -> None:
        del self.people[name]
        self._seq += 1
        self.tombstones[name] = self._seq

    def fields(self, name: str) -> Fields:
        return person_to_fields(self.people[name])

    def mutations(self) -> list[str]:
        return [call for call, _ in self.calls if call in MUTATIONS]

    @staticmethod
    def _out(person: Person) -> Person:
        result = copy.deepcopy(person)
        result.pop("_seq", None)
        return result

    # --- OAuth ---------------------------------------------------------------

    def authorization_url(
        self, state: str, *, mail: bool, send: bool = False, login_hint: str | None = None
    ) -> str:
        self.asked_mail = mail
        self.asked_send = send
        self.login_hint = login_hint
        return f"https://accounts.google.example/auth?state={state}"

    async def exchange_code(self, code: str) -> GrantedTokens:
        self.calls.append(("exchange", code))
        if code != GOOD_CODE:
            raise GoogleError("Google answered HTTP 400 to the code exchange (invalid_grant)")
        if self.refuse_mail:
            self.mail_granted = False
        elif self.asked_mail:
            self.mail_granted = True
        if self.refuse_send:
            self.send_granted = False
        elif self.asked_send:
            self.send_granted = True
        scopes = set(SCOPES)
        if self.mail_granted:
            scopes.add(GMAIL_SCOPE)
        if self.send_granted:
            scopes.add(GMAIL_SEND_SCOPE)
        return GrantedTokens(self.refresh_token, "access-1", self.email, frozenset(scopes))

    async def refresh(self, refresh_token: str) -> str:
        self.calls.append(("refresh", refresh_token))
        if self.refresh_error is not None:
            raise self.refresh_error
        assert refresh_token == self.refresh_token
        return "access-1"

    async def revoke(self, token: str) -> None:
        self.calls.append(("revoke", token))
        self.revoked.append(token)

    # --- People --------------------------------------------------------------

    async def list_connections(self, access: str, sync_token: str | None) -> Connections:
        if sync_token is not None and self.expire_next_sync_token:
            self.expire_next_sync_token = False
            self.calls.append(("list", "expired"))
            raise SyncTokenExpired("Google answered HTTP 410 to connections.list", 410)
        self.calls.append(("list", "incremental" if sync_token else "full"))
        if sync_token is None:
            people = [self._out(p) for p in self.people.values()]
        else:
            since = int(sync_token)
            people = [self._out(p) for p in self.people.values() if p["_seq"] > since]
            people += [
                {"resourceName": name, "metadata": {"deleted": True}}
                for name, seq in self.tombstones.items()
                if seq > since
            ]
        return Connections(people, str(self._seq))

    async def get_people(self, access: str, resource_names: list[str]) -> list[Person]:
        self.calls.append(("get", list(resource_names)))
        return [self._out(self.people[n]) for n in resource_names if n in self.people]

    async def find_or_create_group(self, access: str, name: str) -> str:
        if name not in self.groups:
            self.calls.append(("create_group", name))
        return self._group()

    async def add_to_group(self, access: str, group: str, resource_names: list[str]) -> None:
        self.calls.append(("add_to_group", list(resource_names)))
        for name in resource_names:
            person = self.people[name]
            memberships = person.setdefault("memberships", [])
            entry = {"contactGroupMembership": {"contactGroupResourceName": group}}
            if entry not in memberships:
                memberships.append(entry)
                self._bump(person)

    async def create_contacts(self, access: str, people: list[Person]) -> list[Person]:
        self.calls.append(("create", len(people)))
        created = []
        for body in people:
            self._next_id += 1
            name = f"people/c{self._next_id}"
            person = {**copy.deepcopy(body), "resourceName": name}
            self._bump(person)
            self.people[name] = person
            created.append(self._out(person))
        return created

    def _check_and_apply(self, body: Person) -> Person:
        name = body["resourceName"]
        stored = self.people.get(name)
        if stored is None:
            raise GoogleError(f"Google answered HTTP 404 to an update of {name}")
        if body.get("etag") != stored["etag"]:
            raise EtagMismatch("Google answered HTTP 400 (failedPrecondition)", 400)
        for key in UPDATE_PERSON_FIELDS.split(","):
            if key in body:
                stored[key] = copy.deepcopy(body[key])
            else:
                stored.pop(key, None)
        self._bump(stored)
        return self._out(stored)

    async def update_contacts(self, access: str, people: list[Person]) -> list[Person]:
        self.calls.append(("update", [p["resourceName"] for p in people]))
        if self.etag_race is not None:
            # Edited on the phone between our read and this write.
            self._bump(self.people[self.etag_race])
            self.etag_race = None
            raise EtagMismatch("Google answered HTTP 400 (failedPrecondition)", 400)
        for body in people:
            if body.get("etag") != self.people[body["resourceName"]]["etag"]:
                raise EtagMismatch("Google answered HTTP 400 (failedPrecondition)", 400)
        return [self._check_and_apply(body) for body in people]

    async def update_contact(self, access: str, person: Person) -> Person:
        self.calls.append(("update_one", person["resourceName"]))
        return self._check_and_apply(person)

    async def delete_contact(self, access: str, resource_name: str) -> None:
        self.calls.append(("delete", resource_name))
        if resource_name in self.people:
            self.remove(resource_name)

    async def aclose(self) -> None:
        pass


def _b64(text: str, charset: str = "utf-8") -> str:
    return base64.urlsafe_b64encode(text.encode(charset)).decode().rstrip("=")


def text_part(
    text: str, mime_type: str = "text/plain", charset: str = "utf-8", filename: str = ""
) -> dict[str, Any]:
    return {
        "mimeType": mime_type,
        "filename": filename,
        "headers": [{"name": "Content-Type", "value": f'{mime_type}; charset="{charset}"'}],
        "body": {"data": _b64(text, charset)},
    }


class FakeGmail:
    """One mailbox. Addresses in headers are what a search matches."""

    def __init__(self, address: str = "alice@gmail.example") -> None:
        self.aliases = [address]
        self.messages: dict[str, Message] = {}
        self.history: list[tuple[int, str]] = []
        self.history_id = 100
        # Data of the parts held back from their message, by attachment id.
        self.attachments: dict[str, str] = {}
        self.expired = False
        self.calls: list[tuple[str, str]] = []
        # Raised by the next fetch of the headers of this message id.
        self.fail: dict[str, Exception] = {}
        # The raw messages handed to `send`, and what the next one raises.
        self.outbox: list[bytes] = []
        self.send_error: Exception | None = None
        self._next_id = 0

    # --- Test helpers ----------------------------------------------------------

    def add(
        self,
        sender: str = "anna@acme.example",
        to: str = "alice@gmail.example",
        *,
        cc: str = "",
        bcc: str = "",
        subject: str = "Our offer",
        text: str = "Hello",
        labels: tuple[str, ...] = ("INBOX",),
        message_id: str | None = None,
        headers: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
        sent_at: datetime | None = None,
    ) -> str:
        """A mail arriving (or, with SENT among the labels, sent) now."""
        self._next_id += 1
        gmail_id = f"m{self._next_id}"
        named = {
            "From": sender,
            "To": to,
            "Cc": cc,
            "Bcc": bcc,
            "Subject": subject,
            "Message-ID": f"<{gmail_id}@mail.example>" if message_id is None else message_id,
            **(headers or {}),
        }
        when = sent_at or datetime.now(UTC) - timedelta(minutes=1)
        self.messages[gmail_id] = {
            "id": gmail_id,
            "labelIds": list(labels),
            "internalDate": str(int(when.timestamp() * 1000)),
            "payload": {
                **(payload or text_part(text)),
                # A single-part mail's Content-Type is among the mail's own headers.
                "headers": [{"name": k, "value": v} for k, v in named.items() if v]
                + (payload or {}).get("headers", []),
            },
        }
        self.history_id += 1
        self.history.append((self.history_id, gmail_id))
        return gmail_id

    def sent(self, to: str = "anna@acme.example", **fields: Any) -> str:
        fields.setdefault("labels", ("SENT",))
        return self.add("alice@gmail.example", to, **fields)

    def called(self, name: str) -> list[str]:
        return [argument for call, argument in self.calls if call == name]

    # --- GmailClient ---------------------------------------------------------

    async def send(self, access: str, raw: bytes) -> str:
        """Filed in the mailbox as Gmail does, with a Message-ID of its own."""
        self.calls.append(("send", ""))
        if self.send_error is not None:
            error, self.send_error = self.send_error, None
            raise error
        self.outbox.append(raw)
        mail = email.message_from_bytes(raw, policy=email.policy.default)
        return self.add(
            str(mail["From"]),
            str(mail["To"]),
            subject=str(mail["Subject"]),
            text=mail.get_content(),
            labels=("SENT",),
            message_id=f"<replaced-{len(self.outbox)}@mail.gmail.example>",
        )

    async def profile_history_id(self, access: str) -> str:
        self.calls.append(("profile", ""))
        return str(self.history_id)

    async def own_addresses(self, access: str) -> list[str]:
        return list(self.aliases)

    async def added_since(self, access: str, history_id: str) -> Added:
        self.calls.append(("history", history_id))
        if self.expired:
            self.expired = False
            raise HistoryExpired("Google answered HTTP 404 to history.list", 404)
        ids = [i for seq, i in self.history if seq > int(history_id)]
        return Added(ids, str(self.history_id))

    async def search(self, access: str, query: str) -> list[str]:
        self.calls.append(("search", query))
        after = re.search(r"after:(\d+)", query)
        assert after is not None, query
        wanted = re.search(r"\{from:(\S+) ", query)
        found = []
        for gmail_id, message in self.messages.items():
            if int(message["internalDate"]) < int(after[1]) * 1000:
                continue
            if set(message["labelIds"]) & {"SPAM", "TRASH"}:
                continue
            headers = " ".join(
                h["value"].lower()
                for h in message["payload"]["headers"]
                if h["name"] in ("From", "To", "Cc", "Bcc")
            )
            if wanted is None or wanted[1] in headers:
                found.append(gmail_id)
        return found[::-1]

    async def headers(self, access: str, message_id: str) -> Message | None:
        self.calls.append(("headers", message_id))
        if error := self.fail.pop(message_id, None):
            raise error
        message = self.messages.get(message_id)
        if message is None:
            return None
        payload = {"headers": message["payload"]["headers"]}
        return copy.deepcopy({**message, "payload": payload})

    async def message(self, access: str, message_id: str) -> Message | None:
        self.calls.append(("message", message_id))
        return copy.deepcopy(self.messages.get(message_id))

    async def attachment(self, access: str, message_id: str, attachment_id: str) -> str | None:
        self.calls.append(("attachment", attachment_id))
        return self.attachments.get(attachment_id)

    async def aclose(self) -> None:
        pass


def invalid_grant() -> GoogleAuthError:
    return GoogleAuthError("Google no longer accepts the stored authorization — reconnect Google")


@pytest.fixture
def google_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "google_client_id", "client-id")
    monkeypatch.setattr(settings, "google_client_secret", "client-secret")
    monkeypatch.setattr(
        settings, "google_redirect_uri", "https://crm.example.com/api/google/callback"
    )
    monkeypatch.setattr(settings, "google_token_encryption_key", Fernet.generate_key().decode())


@pytest.fixture
def google(client: AsyncClient, google_settings: None) -> Iterator[FakeGoogle]:
    fake = FakeGoogle()
    app.dependency_overrides[get_people_client] = lambda: fake
    yield fake


@pytest.fixture
def gmail() -> FakeGmail:
    return FakeGmail()


@pytest.fixture
def gmail_api(client: AsyncClient, gmail: FakeGmail) -> FakeGmail:
    """`gmail`, also behind the API's own client (sending, #625)."""
    app.dependency_overrides[get_gmail_client] = lambda: gmail
    return gmail


async def start_connect(
    client: AsyncClient, account: Account, mail: bool = False, send: bool = False
) -> tuple[str, str]:
    """GET /google/connect as `account`: the state and the browser's nonce cookie."""
    started = await client.get(
        "/google/connect",
        params={"mail": str(mail).lower(), "send": str(send).lower()},
        headers=account.headers,
    )
    assert started.status_code == 200, started.text
    state = started.json()["authorization_url"].split("state=", 1)[1]
    # Set Secure, which the test client (http://test) would not send back.
    nonce = started.cookies[NONCE_COOKIE]
    client.cookies.clear()
    return state, nonce


async def connect(
    client: AsyncClient,
    account: Account,
    code: str = GOOD_CODE,
    *,
    mail: bool = False,
    send: bool = False,
) -> str:
    """Go through the consent dance as `account`; the callback's Location."""
    state, nonce = await start_connect(client, account, mail, send)
    callback = await client.get(
        "/google/callback",
        params={"state": state, "code": code},
        headers={"Cookie": f"{NONCE_COOKIE}={nonce}"},
    )
    assert callback.status_code == 303, callback.text
    location: str = callback.headers["location"]
    return location


async def connect_and_confirm(client: AsyncClient, account: Account) -> None:
    assert (await connect(client, account)).endswith("google=connected")
    confirmed = await client.post("/google/sync/confirm", headers=account.headers)
    assert confirmed.status_code == 200, confirmed.text
