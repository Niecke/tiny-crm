"""The slice of Google's OAuth and People API the contact sync uses (#232).

`GoogleHttp` holds the sending, retrying and error mapping, which the Gmail
client (app/gmail_client.py) shares.

A thin async wrapper over httpx2, the HTTP client app/mail.py uses too; no
Google SDK. `PeopleClient` is the interface the sync talks to, so the tests
put an in-memory fake in its place (tests/test_google_sync.py), the way
business-card scanning swaps out its reader.

* A 429, a 5xx or a 403 naming a rate limit is retried with exponential
  backoff; anything else is raised.
  A create is not idempotent: it is retried only when Google certainly did
  not act on it (429, or the connection never opened), never after a 5xx or
  a lost answer, which could leave the first attempt's contacts in place.
* Mutations go out one after another, never in parallel — Google asks for
  that per user ("Mutate requests for the same user should be sent
  sequentially").
* Error messages name the call and the status, never a request or response
  body: those hold contact data, and these messages end up in logs and in
  `google_accounts.last_error`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx2

from app.config import settings
from app.google_mapping import READ_PERSON_FIELDS, UPDATE_PERSON_FIELDS, Person

logger = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
PEOPLE_URL = "https://people.googleapis.com/v1"

# Contacts read and write. openid + email add the account's address to the
# token response (as the id_token), which the account page shows and a
# reconnect is compared by; the contacts scope alone does not reveal it.
SCOPES = ("openid", "email", "https://www.googleapis.com/auth/contacts")
# Asked for on top when the user turns mail reading on (app/gmail_sync.py).
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
# And this one when they turn sending on (app/mail_sending.py).
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"

# The People API's own ceilings.
BATCH_LIMIT = 200
GROUP_MODIFY_LIMIT = 1000
PAGE_SIZE = 1000

TIMEOUT_SECONDS = 30
MAX_ATTEMPTS = 4
# Gmail reports a spent quota as 403, not 429.
RATE_LIMIT_REASONS = frozenset({"userRateLimitExceeded", "rateLimitExceeded"})


class GoogleError(RuntimeError):
    """Google did not do what was asked. The text is safe to log and show."""


class GoogleUnreached(GoogleError):
    """The connection never opened, so Google certainly did not act."""


class GoogleAuthError(GoogleError):
    """The stored grant is no good any more (`invalid_grant`): revoked in the
    Google account, expired, or issued to another OAuth client. Only a
    reconnect fixes it."""


class GoogleApiError(GoogleError):
    def __init__(self, message: str, status: int, reason: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason


class SyncTokenExpired(GoogleApiError):
    """The incremental-sync cursor is too old; the next pull has to be full."""


class EtagMismatch(GoogleApiError):
    """The contact changed in Google since it was read (`failedPrecondition`)."""


@dataclass(frozen=True)
class GrantedTokens:
    refresh_token: str
    access_token: str
    email: str
    # What the user actually allowed: each box can be left unticked.
    scopes: frozenset[str]


@dataclass(frozen=True)
class Connections:
    people: list[Person]
    next_sync_token: str | None


class PeopleClient(Protocol):
    """What the sync needs from Google. `access` is a fresh access token."""

    def authorization_url(
        self, state: str, *, mail: bool, send: bool = False, login_hint: str | None = None
    ) -> str: ...

    async def exchange_code(self, code: str) -> GrantedTokens: ...

    async def refresh(self, refresh_token: str) -> str: ...

    async def revoke(self, token: str) -> None: ...

    async def list_connections(self, access: str, sync_token: str | None) -> Connections:
        """Every contact (sync_token None) or what changed since the token.
        Raises SyncTokenExpired when the token is too old."""
        ...

    async def get_people(self, access: str, resource_names: list[str]) -> list[Person]: ...

    async def find_or_create_group(self, access: str, name: str) -> str: ...

    async def add_to_group(self, access: str, group: str, resource_names: list[str]) -> None: ...

    async def create_contacts(self, access: str, people: list[Person]) -> list[Person]:
        """The created contacts, in the order given."""
        ...

    async def update_contacts(self, access: str, people: list[Person]) -> list[Person]:
        """Each person carries its resourceName and etag. Raises EtagMismatch
        if any of them changed in Google since it was read."""
        ...

    async def update_contact(self, access: str, person: Person) -> Person: ...

    async def delete_contact(self, access: str, resource_name: str) -> None:
        """Gone already counts as done."""
        ...


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _email_from_id_token(id_token: str | None) -> str | None:
    """The `email` claim, read without checking the signature: the token came
    straight from Google's token endpoint over TLS, in answer to our own
    request, which is the case OpenID Connect lets a client trust as is."""
    if not id_token:
        return None
    try:
        payload = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return None
    email = claims.get("email") if isinstance(claims, dict) else None
    return email if isinstance(email, str) else None


def _reason(response: httpx2.Response) -> str | None:
    """Google's machine-readable reason: `invalid_grant`, `EXPIRED_SYNC_TOKEN`,
    `failedPrecondition`, … — read from the error body, never copied whole."""
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if isinstance(error, str):
        return error
    if not isinstance(error, dict):
        return None
    for detail in error.get("details") or []:
        if isinstance(detail, dict) and detail.get("reason"):
            return str(detail["reason"])
    for item in error.get("errors") or []:
        if isinstance(item, dict) and item.get("reason"):
            return str(item["reason"])
    status = error.get("status")
    return str(status) if status else None


def _rate_limited(response: httpx2.Response) -> bool:
    """A 403 that only asks to wait. The reason sits in `errors`, which
    `_reason` does not read when the answer also carries `details`."""
    if response.status_code != 403:
        return False
    try:
        error = response.json()["error"]
        return any(item.get("reason") in RATE_LIMIT_REASONS for item in error["errors"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


class GoogleHttp:
    """What every Google client does with HTTP: send, retry, explain."""

    def __init__(
        self,
        # Injected by the tests; production talks to the network.
        transport: httpx2.AsyncBaseTransport | None = None,
        backoff_seconds: float = 1.0,
    ) -> None:
        self._http = httpx2.AsyncClient(transport=transport, timeout=TIMEOUT_SECONDS)
        self._backoff = backoff_seconds

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send(
        self,
        call: str,
        method: str,
        url: str,
        access: str | None = None,
        *,
        idempotent: bool = True,
        **kwargs: Any,
    ) -> httpx2.Response:
        headers = {"Authorization": f"Bearer {access}"} if access else {}
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = await self._http.request(method, url, headers=headers, **kwargs)
            except httpx2.HTTPError as exc:
                never_sent = isinstance(exc, (httpx2.ConnectError, httpx2.ConnectTimeout))
                if attempt + 1 == MAX_ATTEMPTS or not (idempotent or never_sent):
                    error = GoogleUnreached if never_sent else GoogleError
                    raise error(f"Could not reach Google ({call}): {type(exc).__name__}") from None
            else:
                transient = (
                    response.status_code == 429
                    or _rate_limited(response)
                    or (idempotent and response.status_code >= 500)
                )
                if not transient or attempt + 1 == MAX_ATTEMPTS:
                    return response
            await asyncio.sleep(self._backoff * 2**attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    def _raise_for(self, call: str, response: httpx2.Response) -> None:
        if response.is_success:
            return
        reason = _reason(response)
        message = f"Google answered HTTP {response.status_code} to {call}" + (
            f" ({reason})" if reason else ""
        )
        if reason == "invalid_grant":
            raise GoogleAuthError(
                "Google no longer accepts the stored authorization — reconnect Google"
            )
        if response.status_code == 401:
            raise GoogleAuthError(message)
        # Google's samples treat 410 as an expired sync token; the reference
        # names the reason. Either one is enough.
        if response.status_code == 410 or reason == "EXPIRED_SYNC_TOKEN":
            raise SyncTokenExpired(message, response.status_code, reason)
        if reason in ("failedPrecondition", "FAILED_PRECONDITION"):
            raise EtagMismatch(message, response.status_code, reason)
        raise GoogleApiError(message, response.status_code, reason)

    async def _json(
        self,
        call: str,
        method: str,
        url: str,
        access: str | None = None,
        *,
        idempotent: bool = True,
        **kwargs: Any,
    ) -> dict[str, Any]:
        response = await self._send(call, method, url, access, idempotent=idempotent, **kwargs)
        self._raise_for(call, response)
        if not response.content:
            return {}
        body = response.json()
        return body if isinstance(body, dict) else {}


class HttpPeopleClient(GoogleHttp):
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        transport: httpx2.AsyncBaseTransport | None = None,
        backoff_seconds: float = 1.0,
    ) -> None:
        super().__init__(transport, backoff_seconds)
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri

    # --- OAuth ------------------------------------------------------------

    def authorization_url(
        self, state: str, *, mail: bool, send: bool = False, login_hint: str | None = None
    ) -> str:
        scopes = [*SCOPES]
        if mail:
            scopes.append(GMAIL_SCOPE)
        if send:
            scopes.append(GMAIL_SEND_SCOPE)
        query = {
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            # A refresh token, and a fresh one on every connect: without
            # prompt=consent Google hands one out only on the very first.
            "access_type": "offline",
            "prompt": "consent",
            # A reconnect for contacts alone keeps the Gmail grants given before.
            "include_granted_scopes": "true",
            "state": state,
        }
        if login_hint is not None:
            query["login_hint"] = login_hint
        return f"{AUTH_URL}?{urlencode(query)}"

    async def exchange_code(self, code: str) -> GrantedTokens:
        body = await self._json(
            "the code exchange",
            "POST",
            TOKEN_URL,
            data={
                "code": code,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "redirect_uri": self._redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        refresh_token = body.get("refresh_token")
        access_token = body.get("access_token")
        email = _email_from_id_token(body.get("id_token"))
        if not refresh_token or not access_token or not email:
            raise GoogleError("Google's answer to the code exchange lacked a token or the address")
        scopes = frozenset(str(body.get("scope") or "").split())
        return GrantedTokens(str(refresh_token), str(access_token), email, scopes)

    async def refresh(self, refresh_token: str) -> str:
        body = await self._json(
            "the token refresh",
            "POST",
            TOKEN_URL,
            data={
                "refresh_token": refresh_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "grant_type": "refresh_token",
            },
        )
        access_token = body.get("access_token")
        if not access_token:
            raise GoogleError("Google's answer to the token refresh lacked an access token")
        return str(access_token)

    async def revoke(self, token: str) -> None:
        response = await self._send("the revoke", "POST", REVOKE_URL, data={"token": token})
        # 400 invalid_token: revoked already, from the Google account's side.
        if response.status_code != 400:
            self._raise_for("the revoke", response)

    # --- People -----------------------------------------------------------

    async def list_connections(self, access: str, sync_token: str | None) -> Connections:
        people: list[Person] = []
        page_token: str | None = None
        next_sync_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "personFields": READ_PERSON_FIELDS,
                "pageSize": PAGE_SIZE,
                "requestSyncToken": "true",
            }
            if sync_token:
                params["syncToken"] = sync_token
            if page_token:
                params["pageToken"] = page_token
            body = await self._json(
                "connections.list",
                "GET",
                f"{PEOPLE_URL}/people/me/connections",
                access,
                params=params,
            )
            people.extend(body.get("connections") or [])
            next_sync_token = body.get("nextSyncToken") or next_sync_token
            page_token = body.get("nextPageToken")
            if not page_token:
                return Connections(people, next_sync_token)

    async def get_people(self, access: str, resource_names: list[str]) -> list[Person]:
        people: list[Person] = []
        for chunk in _chunks(resource_names, BATCH_LIMIT):
            body = await self._json(
                "people.getBatchGet",
                "GET",
                f"{PEOPLE_URL}/people:batchGet",
                access,
                params=[("personFields", READ_PERSON_FIELDS)]
                + [("resourceNames", name) for name in chunk],
            )
            for item in body.get("responses") or []:
                if item.get("person"):
                    people.append(item["person"])
        return people

    async def find_or_create_group(self, access: str, name: str) -> str:
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {"pageSize": PAGE_SIZE, "groupFields": "name,groupType"}
            if page_token:
                params["pageToken"] = page_token
            body = await self._json(
                "contactGroups.list", "GET", f"{PEOPLE_URL}/contactGroups", access, params=params
            )
            for group in body.get("contactGroups") or []:
                if group.get("groupType") == "USER_CONTACT_GROUP" and group.get("name") == name:
                    return str(group["resourceName"])
            page_token = body.get("nextPageToken")
            if not page_token:
                break
        created = await self._json(
            "contactGroups.create",
            "POST",
            f"{PEOPLE_URL}/contactGroups",
            access,
            json={"contactGroup": {"name": name}},
        )
        return str(created["resourceName"])

    async def add_to_group(self, access: str, group: str, resource_names: list[str]) -> None:
        for chunk in _chunks(resource_names, GROUP_MODIFY_LIMIT):
            await self._json(
                "contactGroups.members.modify",
                "POST",
                f"{PEOPLE_URL}/{group}/members:modify",
                access,
                json={"resourceNamesToAdd": chunk},
            )

    async def create_contacts(self, access: str, people: list[Person]) -> list[Person]:
        created: list[Person] = []
        for chunk in _chunks(people, BATCH_LIMIT):
            body = await self._json(
                "people.batchCreateContacts",
                "POST",
                f"{PEOPLE_URL}/people:batchCreateContacts",
                access,
                idempotent=False,
                json={
                    "contacts": [{"contactPerson": person} for person in chunk],
                    "readMask": READ_PERSON_FIELDS,
                },
            )
            created.extend(item["person"] for item in body.get("createdPeople") or [])
        return created

    async def update_contacts(self, access: str, people: list[Person]) -> list[Person]:
        updated: list[Person] = []
        for chunk in _chunks(people, BATCH_LIMIT):
            body = await self._json(
                "people.batchUpdateContacts",
                "POST",
                f"{PEOPLE_URL}/people:batchUpdateContacts",
                access,
                json={
                    "contacts": {person["resourceName"]: person for person in chunk},
                    "updateMask": UPDATE_PERSON_FIELDS,
                    "readMask": READ_PERSON_FIELDS,
                },
            )
            results = body.get("updateResult") or {}
            updated.extend(
                results[person["resourceName"]]["person"]
                for person in chunk
                if person["resourceName"] in results
            )
        return updated

    async def update_contact(self, access: str, person: Person) -> Person:
        return await self._json(
            "people.updateContact",
            "PATCH",
            f"{PEOPLE_URL}/{person['resourceName']}:updateContact",
            access,
            params={"updatePersonFields": UPDATE_PERSON_FIELDS, "personFields": READ_PERSON_FIELDS},
            json=person,
        )

    async def delete_contact(self, access: str, resource_name: str) -> None:
        response = await self._send(
            "people.deleteContact", "DELETE", f"{PEOPLE_URL}/{resource_name}:deleteContact", access
        )
        if response.status_code != 404:
            self._raise_for("people.deleteContact", response)


def http_client() -> HttpPeopleClient | None:
    """The configured client, or None while the Google settings are missing."""
    if settings.missing_google_settings():
        return None
    assert settings.google_client_id is not None
    assert settings.google_client_secret is not None
    assert settings.google_redirect_uri is not None
    return HttpPeopleClient(
        settings.google_client_id, settings.google_client_secret, settings.google_redirect_uri
    )


async def get_people_client() -> AsyncIterator[PeopleClient | None]:
    """The client for one request, or None when Google is not set up.

    A FastAPI dependency, so the tests swap in a fake with
    app.dependency_overrides, like get_card_reader.
    """
    client = http_client()
    if client is None:
        yield None
        return
    try:
        yield client
    finally:
        await client.aclose()
