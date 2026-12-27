"""Documents through the API, with the object store faked in memory.

Only the S3 calls are replaced — routing, ownership, the size cap and the
database row all run for real. The genuine S3 round-trip is ci/smoke.sh.
"""

import json
from collections.abc import AsyncIterator, Iterator
from typing import BinaryIO

import pymupdf
import pytest
from httpx2 import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.routers import documents
from app.storage import StorageEraseError
from tests.conftest import Account, erase


class FakeStore(dict[str, bytes]):
    """The bucket: the current bytes per key, plus every version ever written.

    The dict itself is what a reader sees. `versions` is what a versioned
    bucket keeps behind it — what a plain delete would have left behind.
    """

    def __init__(self) -> None:
        super().__init__()
        self.versions: dict[str, list[bytes]] = {}
        self.fail_erase = False

    def put(self, key: str, data: bytes) -> None:
        self[key] = data
        self.versions.setdefault(key, []).append(data)


@pytest.fixture
def object_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeStore]:
    store = FakeStore()

    async def put_object(key: str, data: bytes, content_type: str) -> None:
        store.put(key, bytes(data))

    async def put_object_stream(key: str, fileobj: BinaryIO, content_type: str) -> None:
        fileobj.seek(0)
        store.put(key, fileobj.read())

    async def get_object_stream(key: str) -> AsyncIterator[bytes]:
        yield store[key]

    async def delete_object_all_versions(key: str) -> None:
        if store.fail_erase:
            raise StorageEraseError(f"Could not erase 1 version(s) of '{key}': AccessDenied")
        store.pop(key, None)
        store.versions.pop(key, None)

    monkeypatch.setattr(documents, "put_object", put_object)
    monkeypatch.setattr(documents, "put_object_stream", put_object_stream)
    monkeypatch.setattr(documents, "get_object_stream", get_object_stream)
    monkeypatch.setattr(documents, "delete_object_all_versions", delete_object_all_versions)
    yield store


async def _upload(
    client: AsyncClient,
    account: Account,
    *,
    title: str = "Notes",
    filename: str = "notes.txt",
    content: bytes = b"hello from the test suite\n",
    content_type: str = "text/plain",
    tags: list[str] | None = None,
) -> dict[str, object]:
    response = await client.post(
        "/documents/",
        data={"title": title, "tags": json.dumps(tags or [])},
        files={"file": (filename, content, content_type)},
        headers=account.headers,
    )
    assert response.status_code == 201, response.text
    uploaded: dict[str, object] = response.json()
    return uploaded


async def test_a_document_round_trips_through_the_store(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    content = b"hello from the test suite\n"
    document = await _upload(client, alice, content=content)

    assert document["format"] == "txt"
    assert document["size"] == len(content)
    assert document["has_preview"] is False
    assert list(object_store.values()) == [content]

    downloaded = await client.get(f"/documents/{document['id']}/content", headers=alice.headers)
    assert downloaded.status_code == 200
    assert downloaded.content == content
    assert "attachment" in downloaded.headers["content-disposition"]


async def test_content_disposition_sanitizes_control_chars_and_supports_utf8(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    # Title with newlines, quotes, backslashes, and German umlauts
    title = 'Vertrag\r\n"Entwurf"\\2026 Überweisung'
    document = await _upload(client, alice, title=title)

    downloaded = await client.get(f"/documents/{document['id']}/content", headers=alice.headers)
    assert downloaded.status_code == 200

    disposition = downloaded.headers["content-disposition"]
    # No raw CR or LF in headers
    assert "\r" not in disposition
    assert "\n" not in disposition
    # Check ASCII fallback excludes quotes, backslashes and control chars
    assert 'filename="VertragEntwurf2026 berweisung.txt"' in disposition
    # Check UTF-8 RFC 5987 encoding
    assert (
        "filename*=UTF-8''Vertrag%0D%0A%22Entwurf%22%5C2026%20%C3%9Cberweisung.txt" in disposition
    )


async def test_content_disposition_fallback_for_purely_non_ascii_title(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    document = await _upload(client, alice, title="🚀✨")

    downloaded = await client.get(f"/documents/{document['id']}/content", headers=alice.headers)
    assert downloaded.status_code == 200

    disposition = downloaded.headers["content-disposition"]
    assert 'filename="document.txt"' in disposition
    assert "filename*=UTF-8''%F0%9F%9A%80%E2%9C%A8.txt" in disposition


async def test_replacing_the_content_updates_the_row_and_the_store(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    document = await _upload(client, alice)
    replacement = b"# Rewritten\n"

    response = await client.put(
        f"/documents/{document['id']}/content",
        files={"file": ("notes.md", replacement, "text/markdown")},
        headers=alice.headers,
    )

    assert response.status_code == 200
    assert response.json()["format"] == "markdown"
    assert response.json()["size"] == len(replacement)
    assert list(object_store.values()) == [replacement]


async def test_metadata_can_be_edited_without_touching_the_file(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    document = await _upload(client, alice)

    response = await client.patch(
        f"/documents/{document['id']}",
        json={"title": "Renamed", "tags": ["contract"]},
        headers=alice.headers,
    )

    assert response.status_code == 200
    assert response.json()["title"] == "Renamed"
    assert response.json()["tags"] == ["contract"]
    assert len(object_store) == 1


async def test_deleting_a_document_removes_the_object(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    document = await _upload(client, alice)

    response = await erase(client, alice, f"/documents/{document['id']}")

    assert response.status_code == 204
    assert object_store == {}
    assert (
        await client.get(f"/documents/{document['id']}", headers=alice.headers)
    ).status_code == 404


async def test_deleting_erases_every_version_of_the_file_and_its_preview(
    client: AsyncClient,
    alice: Account,
    object_store: FakeStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def render_preview(file: object, fmt: str) -> bytes:
        return b"jpeg bytes"

    monkeypatch.setattr(documents, "_render_preview", render_preview)
    document = await _upload(client, alice, content=b"first draft\n")
    replaced = await client.put(
        f"/documents/{document['id']}/content",
        files={"file": ("notes.txt", b"second draft\n", "text/plain")},
        headers=alice.headers,
    )
    assert replaced.status_code == 200
    key = str(document["storage_key"])
    # What a plain delete would have left readable by version id.
    assert object_store.versions[key] == [b"first draft\n", b"second draft\n"]
    assert len(object_store.versions[f"{key}_preview"]) == 2

    response = await erase(client, alice, f"/documents/{document['id']}")

    assert response.status_code == 204
    assert object_store == {}
    assert object_store.versions == {}


async def test_a_preview_left_by_a_replacement_without_one_is_erased_too(
    client: AsyncClient,
    alice: Account,
    object_store: FakeStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previews: list[bytes | None] = [b"jpeg bytes", None]

    async def render_preview(file: object, fmt: str) -> bytes | None:
        return previews.pop(0)

    monkeypatch.setattr(documents, "_render_preview", render_preview)
    document = await _upload(client, alice)
    replaced = await client.put(
        f"/documents/{document['id']}/content",
        files={"file": ("notes.txt", b"no preview this time\n", "text/plain")},
        headers=alice.headers,
    )
    assert replaced.json()["has_preview"] is False

    response = await erase(client, alice, f"/documents/{document['id']}")

    assert response.status_code == 204
    assert object_store.versions == {}


async def test_a_failed_erase_keeps_the_row_so_it_can_be_retried(
    client: AsyncClient, alice: Account, object_store: FakeStore
) -> None:
    document = await _upload(client, alice)
    object_store.fail_erase = True

    response = await erase(client, alice, f"/documents/{document['id']}")

    assert response.status_code == 502
    still_there = await client.get(f"/documents/{document['id']}", headers=alice.headers)
    assert still_there.status_code == 200
    assert len(object_store) == 1

    object_store.fail_erase = False
    retried = await client.delete(f"/documents/{document['id']}", headers=alice.headers)
    assert retried.status_code == 204
    assert object_store.versions == {}


async def test_an_unsupported_file_type_is_refused(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    response = await client.post(
        "/documents/",
        data={"title": "Archive", "tags": "[]"},
        files={"file": ("backup.zip", b"PK\x03\x04", "application/zip")},
        headers=alice.headers,
    )

    assert response.status_code == 422
    assert object_store == {}


@pytest.mark.parametrize(
    "tags",
    [
        "not json",
        "[",
        '{"a": 1}',
        '"abc"',
        "5",
        "null",
        "[1]",
        "[null]",
        '[["a"]]',
        "[" * 100_000,
    ],
    ids=[
        "not-json",
        "unclosed",
        "object",
        "string",
        "number",
        "null",
        "number-element",
        "null-element",
        "array-element",
        "deeply-nested",
    ],
)
async def test_malformed_tags_are_refused_before_anything_is_stored(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes], tags: str
) -> None:
    response = await client.post(
        "/documents/",
        data={"title": "Contract", "tags": tags},
        files={"file": ("notes.txt", b"hello", "text/plain")},
        headers=alice.headers,
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Malformed tags: expected a JSON array of strings"}
    assert object_store == {}

    listing = await client.get("/documents/", headers=alice.headers)
    assert listing.status_code == 200
    assert listing.json()["total"] == 0


@pytest.mark.parametrize("fields", [{"tags": ""}, {}], ids=["empty", "missing"])
async def test_an_upload_without_tags_has_none(
    client: AsyncClient,
    alice: Account,
    object_store: dict[str, bytes],
    fields: dict[str, str],
) -> None:
    response = await client.post(
        "/documents/",
        data={"title": "Contract", **fields},
        files={"file": ("notes.txt", b"hello", "text/plain")},
        headers=alice.headers,
    )

    assert response.status_code == 201
    assert response.json()["tags"] == []


async def test_a_missing_preview_is_a_404(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    document = await _upload(client, alice)

    response = await client.get(f"/documents/{document['id']}/preview", headers=alice.headers)

    assert response.status_code == 404


def _huge_page_pdf() -> bytes:
    with pymupdf.open() as doc:
        doc.new_page(width=9000, height=9000)
        pdf: bytes = doc.tobytes()
        return pdf


async def _replace_with_pdf(
    client: AsyncClient, account: Account, document: dict[str, object], content: bytes
) -> dict[str, object]:
    response = await client.put(
        f"/documents/{document['id']}/content",
        files={"file": ("plan.pdf", content, "application/pdf")},
        headers=account.headers,
    )
    assert response.status_code == 200, response.text
    replaced: dict[str, object] = response.json()
    return replaced


async def test_a_pdf_with_a_huge_page_gets_a_small_preview(
    client: AsyncClient, alice: Account, object_store: FakeStore
) -> None:
    uploaded = await _upload(
        client, alice, filename="plan.pdf", content=_huge_page_pdf(), content_type="application/pdf"
    )
    replaced = await _replace_with_pdf(client, alice, uploaded, _huge_page_pdf())

    assert uploaded["has_preview"] is True
    assert replaced["has_preview"] is True
    preview = await client.get(f"/documents/{uploaded['id']}/preview", headers=alice.headers)
    assert preview.status_code == 200
    pix = pymupdf.Pixmap(preview.content)
    assert max(pix.width, pix.height) <= 1501


async def test_a_pdf_that_cannot_be_rendered_is_stored_without_a_preview(
    client: AsyncClient, alice: Account, object_store: FakeStore
) -> None:
    content = b"%PDF- and nothing else"
    document = await _upload(
        client, alice, filename="broken.pdf", content=content, content_type="application/pdf"
    )

    assert document["has_preview"] is False
    assert object_store == {str(document["storage_key"]): content}


async def test_replacing_with_a_pdf_that_cannot_be_rendered_drops_the_preview(
    client: AsyncClient, alice: Account, object_store: FakeStore
) -> None:
    document = await _upload(
        client, alice, filename="plan.pdf", content=_huge_page_pdf(), content_type="application/pdf"
    )
    assert document["has_preview"] is True

    replaced = await _replace_with_pdf(client, alice, document, b"%PDF- and nothing else")

    assert replaced["has_preview"] is False


async def test_the_tag_filter_keeps_documents_carrying_every_given_tag(
    client: AsyncClient, alice: Account, object_store: dict[str, bytes]
) -> None:
    await _upload(client, alice, title="A", tags=["contract", "acme"])
    await _upload(client, alice, title="B", tags=["contract"])
    await _upload(client, alice, title="C")

    one = await client.get("/documents/?tag=contract", headers=alice.headers)
    both = await client.get("/documents/?tag=contract&tag=acme", headers=alice.headers)
    unknown = await client.get("/documents/?tag=nope", headers=alice.headers)

    assert sorted(d["title"] for d in one.json()["items"]) == ["A", "B"]
    assert one.json()["total"] == 2
    assert [d["title"] for d in both.json()["items"]] == ["A"]
    assert both.json()["total"] == 1
    assert unknown.status_code == 200
    assert unknown.json()["total"] == 0


async def transactions_left_open(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        count = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND state LIKE 'idle in transaction%'"
            )
        )
    return count or 0


async def test_no_transaction_stays_open_while_a_preview_renders(
    client: AsyncClient,
    alice: Account,
    object_store: FakeStore,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_during_render: list[int] = []

    async def render(source: object) -> bytes:
        open_during_render.append(await transactions_left_open(session_factory))
        return b"jpeg bytes"

    monkeypatch.setattr(documents, "render_preview", render)
    document = await _upload(
        client, alice, filename="plan.pdf", content=b"%PDF-", content_type="application/pdf"
    )
    await _replace_with_pdf(client, alice, document, b"%PDF-")

    assert open_during_render == [0, 0]
