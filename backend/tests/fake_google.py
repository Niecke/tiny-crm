"""An in-memory Google account for the sync tests: OAuth plus the People API.

Implements app.google_client.PeopleClient against a dict of people, with the
behaviour the sync relies on — sync tokens that hand out only what changed
(deletes as tombstones), etags that must match, updates that replace exactly
the named person fields — and a log of every call, so a test can say what was
sent to Google and what was not.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from cryptography.fernet import Fernet
from httpx2 import AsyncClient

from app.config import settings
from app.google_client import (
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

    def authorization_url(self, state: str) -> str:
        return f"https://accounts.google.example/auth?state={state}"

    async def exchange_code(self, code: str) -> GrantedTokens:
        self.calls.append(("exchange", code))
        if code != GOOD_CODE:
            raise GoogleError("Google answered HTTP 400 to the code exchange (invalid_grant)")
        return GrantedTokens(self.refresh_token, "access-1", self.email)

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


async def start_connect(client: AsyncClient, account: Account) -> tuple[str, str]:
    """GET /google/connect as `account`: the state and the browser's nonce cookie."""
    started = await client.get("/google/connect", headers=account.headers)
    assert started.status_code == 200, started.text
    state = started.json()["authorization_url"].split("state=", 1)[1]
    # Set Secure, which the test client (http://test) would not send back.
    nonce = started.cookies[NONCE_COOKIE]
    client.cookies.clear()
    return state, nonce


async def connect(client: AsyncClient, account: Account, code: str = GOOD_CODE) -> str:
    """Go through the consent dance as `account`; the callback's Location."""
    state, nonce = await start_connect(client, account)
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
