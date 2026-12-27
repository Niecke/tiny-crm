"""The slice of the Paperless-ngx REST API the document hand-over uses (#481).

A thin async wrapper over httpx2, as app/google_client.py is. `PaperlessClient`
is the interface the job talks to, so the tests put a fake in its place.

* The API is reached by the cluster-internal Service, whose name Paperless does
  not accept as a host. Every request therefore carries the host of the public
  URL.
* Paperless (3.0 on) accepts the same file twice, so nothing here repeats an
  upload: a failed one says whether the file may have arrived.
* Error messages name the call and the status, never a body or the token: they
  end up in logs and in `paperless_handovers.error`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx2

from app.config import settings

# Paperless answers versions 9 and 10; the task list below is version 10's.
API_VERSION = 10
TIMEOUT_SECONDS = 60
# Paperless' limit on the name of a tag or correspondent.
NAME_LIMIT = 128
# MatchingModel: no automatic assignment to other documents.
MATCH_NONE = 0


class PaperlessError(RuntimeError):
    """Paperless did not do what was asked. The text is safe to log and show."""

    # True when it is about the one file, and says nothing about the setup.
    about_one_file = False


class TransientPaperlessError(PaperlessError):
    """Not reachable or not able to answer; the same request may work later.
    For an upload it also means the file certainly did not arrive."""


class PermanentPaperlessError(PaperlessError):
    """Paperless refused the request; sending it again gets the same answer."""


class UncertainUploadError(PaperlessError):
    """The upload failed in a way that does not say whether the file arrived."""


@dataclass(frozen=True)
class PaperlessTask:
    # pending, started, success, failure or revoked
    status: str
    # The document the consumption made, once it succeeded.
    document_id: int | None


class PaperlessClient(Protocol):
    async def find_by_checksum(self, sha256: str) -> int | None:
        """The id of a document holding exactly these bytes."""
        ...

    async def ensure_tag(self, name: str) -> int: ...

    async def ensure_correspondent(self, name: str) -> int: ...

    async def upload(
        self,
        *,
        content: bytes,
        filename: str,
        content_type: str,
        title: str,
        created: datetime,
        correspondent: int | None,
        tags: list[int],
    ) -> str:
        """Hand the file over; the id of the task that consumes it."""
        ...

    async def task(self, task_id: str) -> PaperlessTask | None: ...


# What the hand-over calls, and the permission each one needs.
_CHECKS = (
    ("GET", "/api/documents/", "view Document"),
    ("GET", "/api/tags/", "view Tag"),
    ("GET", "/api/correspondents/", "view Correspondent"),
    ("GET", "/api/tasks/", "view PaperlessTask"),
    ("POST", "/api/documents/post_document/", "add Document"),
    ("POST", "/api/tags/", "add Tag"),
    ("POST", "/api/correspondents/", "add Correspondent"),
)


def _unreadable(call: str) -> PermanentPaperlessError:
    return PermanentPaperlessError(f"Paperless gave an unreadable answer to {call}")


def _refused(status: int, call: str) -> PermanentPaperlessError:
    if status == 401:
        return PermanentPaperlessError("Paperless refused the token (401)")
    if status == 403:
        return PermanentPaperlessError(
            f"The Paperless user lacks a permission for {call} (403): "
            "see deploy/README.md, Turning on Paperless"
        )
    return PermanentPaperlessError(f"Paperless answered HTTP {status} to {call}")


class HttpPaperlessClient:
    def __init__(
        self,
        api_url: str,
        token: str,
        public_url: str,
        # Injected by the tests; production talks to the network.
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_url = api_url.rstrip("/")
        self._headers = {
            "Authorization": f"Token {token.strip()}",
            "Accept": f"application/json; version={API_VERSION}",
            "Host": urlsplit(public_url).netloc,
        }
        self._transport = transport

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx2.Response:
        async with httpx2.AsyncClient(transport=self._transport, timeout=TIMEOUT_SECONDS) as client:
            return await client.request(
                method, f"{self._api_url}{path}", headers=self._headers, **kwargs
            )

    async def _json(self, call: str, method: str, path: str, **kwargs: Any) -> Any:
        """A request that may be repeated: everything but the upload."""
        try:
            response = await self._request(method, path, **kwargs)
        except httpx2.HTTPError as exc:
            raise TransientPaperlessError(
                f"Could not reach Paperless ({call}): {type(exc).__name__}"
            ) from None
        if not response.is_success:
            status = response.status_code
            if status == 429 or status >= 500:
                raise TransientPaperlessError(f"Paperless answered HTTP {status} to {call}")
            raise _refused(status, call)
        try:
            return response.json()
        except ValueError:
            raise _unreadable(call) from None

    async def _results(self, call: str, path: str, params: dict[str, str]) -> list[Any]:
        body = await self._json(call, "GET", path, params=params)
        results = body.get("results") if isinstance(body, dict) else None
        if not isinstance(results, list):
            raise _unreadable(call)
        return results

    async def check(self) -> None:
        """Whether the token holds every permission the hand-over needs: the
        requests of deploy/README.md, Turning on Paperless, step 3. An empty
        POST is refused after the permission check, so nothing is created.

        Raises PaperlessError naming every missing permission.
        """
        # At once, so that a slow Paperless stays within the test's time limit.
        try:
            responses = await asyncio.gather(
                *(
                    self._request(method, path, **({} if method == "GET" else {"json": {}}))
                    for method, path, _ in _CHECKS
                )
            )
        except httpx2.HTTPError as exc:
            raise TransientPaperlessError(
                f"Could not reach Paperless: {type(exc).__name__}"
            ) from None
        problems: list[str] = []
        for (method, path, permission), response in zip(_CHECKS, responses, strict=True):
            expected = (200,) if method == "GET" else (400, 415)
            status = response.status_code
            if status in expected:
                continue
            if status == 401:
                raise _refused(status, path)
            if status == 403:
                problems.append(f"no permission to {permission}")
            elif status == 400:
                raise PermanentPaperlessError(
                    "Paperless answered HTTP 400: PAPERLESS_PUBLIC_URL may not be its own URL"
                )
            else:
                problems.append(f"HTTP {status} to {method} {path}")
        if problems:
            raise PermanentPaperlessError(f"Paperless: {', '.join(problems)}")

    async def find_by_checksum(self, sha256: str) -> int | None:
        # Paperless 3.0 and later stores the SHA-256 of the original (2.x: MD5),
        # checked against 3.5.1.
        results = await self._results(
            "the duplicate check", "/api/documents/", {"checksum__iexact": sha256}
        )
        return int(results[0]["id"]) if results else None

    async def ensure_tag(self, name: str) -> int:
        return await self._ensure("tag", "/api/tags/", name)

    async def ensure_correspondent(self, name: str) -> int:
        return await self._ensure("correspondent", "/api/correspondents/", name)

    async def _ensure(self, kind: str, path: str, name: str) -> int:
        name = name[:NAME_LIMIT].strip()
        found = await self._results(f"the {kind} lookup", path, {"name__iexact": name})
        if found:
            exact = [item for item in found if item["name"] == name]
            return int((exact or found)[0]["id"])
        created = await self._json(
            f"creating the {kind}",
            "POST",
            path,
            json={"name": name, "matching_algorithm": MATCH_NONE},
        )
        return int(created["id"])

    async def upload(
        self,
        *,
        content: bytes,
        filename: str,
        content_type: str,
        title: str,
        created: datetime,
        correspondent: int | None,
        tags: list[int],
    ) -> str:
        data: dict[str, Any] = {
            "title": title,
            "created": created.isoformat(),
            "tags": [str(tag) for tag in tags],
        }
        if correspondent is not None:
            data["correspondent"] = str(correspondent)
        try:
            response = await self._request(
                "POST",
                "/api/documents/post_document/",
                data=data,
                files={"document": (filename, content, content_type)},
            )
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
            # No connection, so nothing was sent.
            raise TransientPaperlessError(
                f"Could not reach Paperless (the upload): {type(exc).__name__}"
            ) from None
        except httpx2.HTTPError as exc:
            raise UncertainUploadError(
                f"The upload to Paperless broke off: {type(exc).__name__}"
            ) from None
        status = response.status_code
        if status == 429:
            raise TransientPaperlessError("Paperless answered HTTP 429 to the upload")
        if status >= 500:
            raise UncertainUploadError(f"Paperless answered HTTP {status} to the upload")
        if status in (400, 413):
            refused = PermanentPaperlessError(
                f"Paperless does not accept this file (HTTP {status})"
            )
            refused.about_one_file = True
            raise refused
        if not response.is_success:
            raise _refused(status, "the upload")
        try:
            task_id = response.json()
        except ValueError:
            task_id = None
        if not isinstance(task_id, str) or not task_id:
            raise UncertainUploadError("Paperless gave an unreadable answer to the upload")
        return task_id

    async def task(self, task_id: str) -> PaperlessTask | None:
        results = await self._results("the task lookup", "/api/tasks/", {"task_id": task_id})
        if not results:
            return None
        task = results[0]
        documents = task.get("related_document_ids") or []
        return PaperlessTask(
            status=str(task.get("status", "")).lower(),
            document_id=int(documents[0]) if documents else None,
        )


def get_paperless_client() -> PaperlessClient | None:
    """The configured client, or None while the Paperless settings are missing."""
    if settings.missing_paperless_settings():
        return None
    assert settings.paperless_api_url is not None
    assert settings.paperless_api_token is not None
    assert settings.paperless_public_url is not None
    return HttpPaperlessClient(
        settings.paperless_api_url,
        settings.paperless_api_token,
        settings.paperless_public_url,
    )
