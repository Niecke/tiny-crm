"""delete_object_all_versions against a stub S3 client.

The listing and the batched delete are what decide whether a "deleted"
document is really gone from a versioned bucket, so they are tested here
without a bucket. The genuine round-trip is ci/smoke.sh.
"""

from collections.abc import AsyncIterator
from typing import Any

import pytest

from app import storage


class StubPaginator:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages = pages
        self.calls: list[dict[str, Any]] = []

    async def paginate(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        self.calls.append(kwargs)
        for page in self.pages:
            yield page


class StubS3:
    def __init__(self, pages: list[dict[str, Any]], errors: list[dict[str, str]]) -> None:
        self.paginator = StubPaginator(pages)
        self.errors = errors
        self.deleted: list[list[dict[str, str]]] = []

    def get_paginator(self, name: str) -> StubPaginator:
        assert name == "list_object_versions"
        return self.paginator

    async def delete_objects(self, **kwargs: Any) -> dict[str, Any]:
        self.deleted.append(kwargs["Delete"]["Objects"])
        return {"Errors": self.errors} if self.errors else {}

    async def __aenter__(self) -> "StubS3":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


def _install(
    monkeypatch: pytest.MonkeyPatch,
    pages: list[dict[str, Any]],
    errors: list[dict[str, str]] | None = None,
) -> StubS3:
    s3 = StubS3(pages, errors or [])
    monkeypatch.setattr(storage._session, "client", lambda *args, **kwargs: s3)
    return s3


def _version(key: str, version_id: str) -> dict[str, str]:
    return {"Key": key, "VersionId": version_id}


async def test_every_version_and_delete_marker_of_the_key_is_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s3 = _install(
        monkeypatch,
        [
            {
                "Versions": [_version("u/doc", "v1"), _version("u/doc", "v2")],
                "DeleteMarkers": [_version("u/doc", "m1")],
            },
            {"Versions": [_version("u/doc", "v3")]},
        ],
    )

    await storage.delete_object_all_versions("u/doc")

    assert s3.paginator.calls[0]["Prefix"] == "u/doc"
    assert s3.deleted == [
        [
            _version("u/doc", "v1"),
            _version("u/doc", "v2"),
            _version("u/doc", "m1"),
            _version("u/doc", "v3"),
        ]
    ]


async def test_keys_that_only_share_the_prefix_are_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s3 = _install(
        monkeypatch,
        [
            {
                "Versions": [_version("u/doc", "v1"), _version("u/doc_preview", "p1")],
                "DeleteMarkers": [_version("u/doc_preview", "pm1")],
            }
        ],
    )

    await storage.delete_object_all_versions("u/doc")

    assert s3.deleted == [[_version("u/doc", "v1")]]


async def test_an_unversioned_object_is_deleted_by_its_null_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s3 = _install(monkeypatch, [{"Versions": [_version("u/doc", "null")]}])

    await storage.delete_object_all_versions("u/doc")

    assert s3.deleted == [[_version("u/doc", "null")]]


async def test_nothing_stored_means_no_delete_request(monkeypatch: pytest.MonkeyPatch) -> None:
    s3 = _install(monkeypatch, [{}])

    await storage.delete_object_all_versions("u/doc")

    assert s3.deleted == []


async def test_more_than_a_thousand_versions_go_in_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    versions = [_version("u/doc", f"v{n}") for n in range(2500)]
    s3 = _install(monkeypatch, [{"Versions": versions[:1200]}, {"Versions": versions[1200:]}])

    await storage.delete_object_all_versions("u/doc")

    assert [len(batch) for batch in s3.deleted] == [1000, 1000, 500]
    assert [entry for batch in s3.deleted for entry in batch] == versions


async def test_a_refused_version_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(
        monkeypatch,
        [{"Versions": [_version("u/doc", "v1")]}],
        errors=[{"Key": "u/doc", "VersionId": "v1", "Code": "AccessDenied", "Message": "No"}],
    )

    with pytest.raises(storage.StorageEraseError, match="AccessDenied"):
        await storage.delete_object_all_versions("u/doc")
