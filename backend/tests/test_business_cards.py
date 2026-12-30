"""Business card scanning (#262): photos in, a draft out, the corrected draft filed.

The model is replaced by a fake reader — what is under test is everything around
it: the upload guards, turning a reading into drafts, finding the company that
is already on file, and filing the card without leaving half of it behind.
"""

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

import httpx2
import pymupdf
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from httpx2 import AsyncClient
from procrastinate.exceptions import ConnectorException
from procrastinate.testing import InMemoryConnector
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai_usage import AiCall
from app.business_cards import (
    MAX_PHOTO_SCANS,
    MAX_PHOTO_SIDE,
    CardImage,
    CardRead,
    CardReadError,
    CardReading,
    CardReadUsage,
    CardServiceError,
    ClaudeCardReader,
    TransientCardReadError,
    card_pdf,
    get_card_reader,
    jpeg_scans,
    jpeg_size,
    sniff_image_type,
    usable_box,
)
from app.config import ModelPrice, settings
from app.jobs import business_cards as card_jobs
from app.models.business_card import BusinessCardScanRow
from app.models.card_limits import CardLimits
from app.routers import business_cards, documents
from app.routers.business_cards import (
    MAX_PHOTOS_BODY_BYTES,
    company_domain,
    normalise_domain,
    to_drafts,
)
from tests import test_documents
from tests.conftest import Account, create_resource

# The in-memory bucket the document tests use: import files through documents.
FakeStore = test_documents.FakeStore
object_store = test_documents.object_store

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

READING = CardReading(
    name="Ada Lovelace",
    job_title="Head of Engineering",
    email="ada@acme.example",
    phone="+43 660 1234567",
    website="https://www.acme.example/",
    street="Hauptstraße 1",
    postal_code="1010",
    city="Wien",
    country="at",
    organization_name="ACME GmbH",
    organization_email="office@acme.example",
    organization_phone="+43 1 234 5678",
)


USAGE = CardReadUsage(model="claude-opus-5-5", input_tokens=1234, output_tokens=210)


RunJobs = Callable[[], Awaitable[None]]


class FakeReader:
    def __init__(self, reading: CardReading = READING) -> None:
        self.reading = reading
        self.calls: list[list[CardImage]] = []
        self.fail: str | None = None
        # Run while the card is "being read".
        self.meanwhile: Callable[[], Awaitable[None]] | None = None

    async def read(self, images: list[CardImage], call: AiCall) -> CardRead:
        call.started()
        call.report(USAGE.input_tokens, USAGE.output_tokens)
        self.calls.append(images)
        if self.meanwhile:
            await self.meanwhile()
        if self.fail:
            raise CardReadError(self.fail)
        return CardRead(self.reading, USAGE)


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> FakeReader:
    """Scanning switched on, with a fake in the worker instead of Claude."""
    fake = FakeReader()

    @asynccontextmanager
    async def get_fake() -> AsyncIterator[FakeReader]:
        yield fake

    monkeypatch.setattr(card_jobs, "get_card_reader", get_fake)
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-test")
    return fake


async def _upload(client: AsyncClient, account: Account, **files: bytes) -> Any:
    return await client.post(
        "/business-cards/scan",
        files={side: (f"{side}.jpg", data, "image/jpeg") for side, data in files.items()},
        headers=account.headers,
    )


async def _scan_id(client: AsyncClient, account: Account) -> str:
    response = await _upload(client, account, front=JPEG)
    assert response.status_code == 202, response.text
    scan_id: str = response.json()["id"]
    return scan_id


async def _get(client: AsyncClient, account: Account, scan_id: str) -> Any:
    response = await client.get(f"/business-cards/scans/{scan_id}", headers=account.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _listed(client: AsyncClient, account: Account) -> Any:
    response = await client.get("/business-cards/scans", headers=account.headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def scan_card(client: AsyncClient, run_jobs: RunJobs) -> Callable[..., Awaitable[Any]]:
    """Upload, let the worker read, fetch: the scan as the screen then sees it."""

    async def scan(account: Account, **files: bytes) -> Any:
        response = await _upload(client, account, **(files or {"front": JPEG}))
        assert response.status_code == 202, response.text
        await run_jobs()
        return await _get(client, account, response.json()["id"])

    return scan


ScanCard = Callable[..., Awaitable[Any]]


# --- Scanning ----------------------------------------------------------------


async def test_an_upload_is_accepted_before_anything_is_read(
    client: AsyncClient, alice: Account, reader: FakeReader, job_queue: InMemoryConnector
) -> None:
    response = await _upload(client, alice, front=JPEG, back=PNG)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "pending"
    assert body["scan"] is None
    assert reader.calls == []
    # The photos stay in the database row: job arguments end up in the backup.
    [job] = job_queue.jobs.values()
    assert job["task_name"] == "read_business_card"
    assert job["queue_name"] == "cards"
    assert job["args"] == {"scan_id": body["id"]}


async def test_a_read_scan_is_a_draft_of_the_person_and_the_company(
    alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    result = await scan_card(alice, front=JPEG, back=PNG)
    assert result["status"] == "ready", result
    body = result["scan"]

    assert body["contact"]["name"] == "Ada Lovelace"
    assert body["contact"]["country"] == "AT"
    assert body["organization"] == {
        "name": "ACME GmbH",
        "domain": "acme.example",
        "email": "office@acme.example",
        "phone": "+43 1 234 5678",
        "address": "Hauptstraße 1, 1010 Wien, AT",
    }
    assert body["match"] is None
    # What the read cost, for checking against the price list.
    assert body["usage"] == {
        "model": "claude-opus-5-5",
        "input_tokens": 1234,
        "output_tokens": 210,
    }
    # Both sides went to the reader, front first, each as what it really is.
    assert [image.media_type for image in reader.calls[0]] == ["image/jpeg", "image/png"]


async def test_the_back_is_optional(
    alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    result = await scan_card(alice, front=JPEG)
    assert result["status"] == "ready"
    assert len(reader.calls[0]) == 1


async def test_a_scan_files_nothing(
    client: AsyncClient, alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    await scan_card(alice)
    contacts = await client.get("/contacts/", headers=alice.headers)
    organizations = await client.get("/organizations/", headers=alice.headers)
    assert contacts.json()["total"] == 0
    assert organizations.json()["total"] == 0


async def test_the_list_holds_the_open_scans_newest_first(
    client: AsyncClient, alice: Account, reader: FakeReader, run_jobs: RunJobs
) -> None:
    first = await _scan_id(client, alice)
    await run_jobs()
    second = await _scan_id(client, alice)

    listed = await _listed(client, alice)
    assert [item["id"] for item in listed] == [second, first]
    assert [item["status"] for item in listed] == ["pending", "ready"]
    assert listed[1]["contact_name"] == "Ada Lovelace"
    assert listed[1]["organization_name"] == "ACME GmbH"
    assert "front" not in listed[0]


async def test_a_discarded_scan_is_gone(
    client: AsyncClient, alice: Account, reader: FakeReader, run_jobs: RunJobs
) -> None:
    scan_id = await _scan_id(client, alice)
    response = await client.delete(f"/business-cards/scans/{scan_id}", headers=alice.headers)
    assert response.status_code == 204
    await run_jobs()
    assert reader.calls == []
    assert await _listed(client, alice) == []


async def test_a_read_finishing_after_a_discard_does_not_bring_it_back(
    client: AsyncClient, alice: Account, reader: FakeReader, run_jobs: RunJobs
) -> None:
    scan_id = await _scan_id(client, alice)

    async def discard() -> None:
        response = await client.delete(f"/business-cards/scans/{scan_id}", headers=alice.headers)
        assert response.status_code == 204

    reader.meanwhile = discard
    await run_jobs()
    assert len(reader.calls) == 1
    assert await _listed(client, alice) == []


async def test_a_job_delivered_twice_reads_once(
    client: AsyncClient, alice: Account, reader: FakeReader, run_jobs: RunJobs
) -> None:
    scan_id = await _scan_id(client, alice)
    await run_jobs()
    before = await _get(client, alice, scan_id)
    await card_jobs.read_business_card.defer_async(scan_id=scan_id)
    await run_jobs()
    assert len(reader.calls) == 1
    assert await _get(client, alice, scan_id) == before


async def test_an_upload_that_cannot_be_queued_leaves_nothing(
    client: AsyncClient, alice: Account, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unavailable(**kwargs: str) -> int:
        raise ConnectorException("no database")

    monkeypatch.setattr(card_jobs.read_business_card, "defer_async", unavailable)
    response = await _upload(client, alice, front=JPEG)
    assert response.status_code == 503
    assert response.json()["detail"] == "QUEUE_UNAVAILABLE"
    assert await _listed(client, alice) == []


@pytest.mark.parametrize(
    "stored",
    [
        "acme.example",
        "www.acme.example",
        "https://www.ACME.example",
        "https://acme.example/team",
        "https://acme.example?ref=card",
        "acme.example#contact",
        "http://acme.example:8080/",
        " Acme.Example ",
    ],
)
async def test_the_company_on_file_is_found_by_its_domain(
    client: AsyncClient, alice: Account, reader: FakeReader, scan_card: ScanCard, stored: str
) -> None:
    # Stored however it was typed and under a different name: the domain still
    # says it is the same company.
    org = await create_resource(
        client, alice, "/organizations/", {"name": "Acme", "domain": stored}
    )
    body = (await scan_card(alice))["scan"]
    assert body["match"] == {"id": org["id"], "name": "Acme", "matched_on": "domain"}


@pytest.mark.parametrize("stored", ["notacme.example", "acme.example.org", "shop.acme.example"])
async def test_a_different_domain_is_not_a_match(
    client: AsyncClient, alice: Account, reader: FakeReader, scan_card: ScanCard, stored: str
) -> None:
    await create_resource(client, alice, "/organizations/", {"name": "Other", "domain": stored})
    body = (await scan_card(alice))["scan"]
    assert body["match"] is None


async def test_the_company_on_file_is_found_by_its_name(
    client: AsyncClient,
    alice: Account,
    reader: FakeReader,
    scan_card: ScanCard,
) -> None:
    org = await create_resource(client, alice, "/organizations/", {"name": "acme gmbh"})
    body = (await scan_card(alice))["scan"]
    assert body["match"] == {"id": org["id"], "name": "acme gmbh", "matched_on": "name"}


async def test_another_users_company_is_never_a_match(
    client: AsyncClient, alice: Account, bob: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    await create_resource(
        client, bob, "/organizations/", {"name": "ACME GmbH", "domain": "acme.example"}
    )
    body = (await scan_card(alice))["scan"]
    assert body["match"] is None


async def test_an_archived_company_is_not_a_match(
    client: AsyncClient,
    alice: Account,
    reader: FakeReader,
    scan_card: ScanCard,
) -> None:
    org = await create_resource(
        client, alice, "/organizations/", {"name": "ACME GmbH", "domain": "acme.example"}
    )
    await client.post(f"/organizations/{org['id']}/archive", headers=alice.headers)
    body = (await scan_card(alice))["scan"]
    assert body["match"] is None


async def test_a_card_with_no_company_has_no_organization_draft(
    client: AsyncClient,
    alice: Account,
    reader: FakeReader,
    scan_card: ScanCard,
) -> None:
    reader.reading = CardReading(name="Ada Lovelace", email="ada@gmail.com")
    body = (await scan_card(alice))["scan"]
    assert body["organization"] is None
    assert body["match"] is None


async def test_the_company_is_matched_when_the_draft_is_fetched(
    client: AsyncClient, alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    result = await scan_card(alice)
    assert result["scan"]["match"] is None
    org = await create_resource(client, alice, "/organizations/", {"name": "ACME GmbH"})
    again = await _get(client, alice, result["id"])
    assert again["scan"]["match"]["id"] == org["id"]


async def test_photos_with_nothing_readable_fail_the_scan(
    alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    reader.reading = CardReading(name="  ")
    result = await scan_card(alice)
    assert result["status"] == "failed"
    assert result["error"].startswith("No name or company could be read")
    assert result["scan"] is None


async def test_a_failed_read_keeps_the_readers_message(
    alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    reader.fail = "The card reader declined to read these photos."
    result = await scan_card(alice)
    assert result["status"] == "failed"
    assert result["error"] == reader.fail


async def test_a_file_that_is_not_an_image_is_refused(
    client: AsyncClient, alice: Account, reader: FakeReader
) -> None:
    response = await _upload(client, alice, front=b"%PDF-1.7 not a photo")
    assert response.status_code == 415
    assert reader.calls == []


async def test_a_photo_over_5_mb_is_refused(
    client: AsyncClient, alice: Account, reader: FakeReader
) -> None:
    response = await _upload(client, alice, front=JPEG, back=JPEG + b"\x00" * (5 * 1024 * 1024))
    assert response.status_code == 413
    assert "back" in response.json()["detail"]
    assert reader.calls == []


async def test_without_an_api_key_scanning_is_unavailable(
    client: AsyncClient, alice: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    response = await _upload(client, alice, front=JPEG)
    assert response.status_code == 503
    assert "ANTHROPIC_API_KEY" in response.json()["detail"]


async def test_scanning_needs_a_login(client: AsyncClient, reader: FakeReader) -> None:
    response = await client.post(
        "/business-cards/scan", files={"front": ("front.jpg", JPEG, "image/jpeg")}
    )
    assert response.status_code == 401
    assert reader.calls == []


# --- Importing ---------------------------------------------------------------


async def _post_import(
    client: AsyncClient,
    card: dict[str, Any],
    headers: dict[str, str],
    front: bytes | None = None,
    back: bytes | None = None,
) -> Any:
    """The import as the screen sends it: multipart, also without photos."""
    parts: dict[str, Any] = {"card": (None, json.dumps(card))}
    for side, data in (("front", front), ("back", back)):
        if data is not None:
            parts[side] = (f"{side}.jpg", data, "image/jpeg")
    return await client.post("/business-cards/import", files=parts, headers=headers)


async def test_import_files_a_new_company_and_the_contact_under_it(
    client: AsyncClient, alice: Account
) -> None:
    response = await _post_import(
        client,
        {
            "contact": {"name": "Ada Lovelace", "email": "ada@acme.example", "country": "at"},
            "organization": {"name": "ACME GmbH", "domain": "acme.example"},
        },
        alice.headers,
    )
    assert response.status_code == 201, response.text
    contact = response.json()
    assert contact["organization_name"] == "ACME GmbH"
    assert contact["country"] == "AT"

    org = await client.get(f"/organizations/{contact['organization_id']}", headers=alice.headers)
    assert org.json()["contact_count"] == 1


async def test_import_files_the_contact_under_a_company_on_file(
    client: AsyncClient, alice: Account
) -> None:
    org = await create_resource(client, alice, "/organizations/", {"name": "ACME GmbH"})
    response = await _post_import(
        client, {"contact": {"name": "Ada Lovelace", "organization_id": org["id"]}}, alice.headers
    )
    assert response.status_code == 201, response.text
    assert response.json()["organization_id"] == org["id"]
    organizations = await client.get("/organizations/", headers=alice.headers)
    assert organizations.json()["total"] == 1


async def test_import_refuses_two_answers_to_which_company(
    client: AsyncClient, alice: Account
) -> None:
    org = await create_resource(client, alice, "/organizations/", {"name": "ACME GmbH"})
    response = await _post_import(
        client,
        {
            "contact": {"name": "Ada Lovelace", "organization_id": org["id"]},
            "organization": {"name": "Another GmbH"},
        },
        alice.headers,
    )
    assert response.status_code == 422


async def test_import_cannot_file_under_another_users_company(
    client: AsyncClient, alice: Account, bob: Account
) -> None:
    org = await create_resource(client, bob, "/organizations/", {"name": "Bob's GmbH"})
    response = await _post_import(
        client, {"contact": {"name": "Ada Lovelace", "organization_id": org["id"]}}, alice.headers
    )
    assert response.status_code == 404


async def test_a_refused_import_leaves_no_company_behind(
    client: AsyncClient, alice: Account
) -> None:
    # Half a rate is refused — and the new company must not be filed without
    # the person it was created for.
    response = await _post_import(
        client,
        {
            "contact": {"name": "Ada Lovelace", "known_day_rate": "800"},
            "organization": {"name": "ACME GmbH"},
        },
        alice.headers,
    )
    assert response.status_code == 422
    organizations = await client.get("/organizations/", headers=alice.headers)
    assert organizations.json()["total"] == 0


async def test_import_needs_a_login(client: AsyncClient) -> None:
    response = await _post_import(client, {"contact": {"name": "Ada Lovelace"}}, {})
    assert response.status_code == 401


# --- The card's photos -------------------------------------------------------


def _jpeg(width: int, height: int) -> bytes:
    """A real JPEG: JPEG above is only a header and cannot be decoded."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height))
    pix.clear_with(200)
    data: bytes = pix.tobytes("jpeg")
    return data


FRONT = _jpeg(170, 110)
BACK = _jpeg(110, 170)


@pytest.mark.parametrize(
    ("box", "expected"),
    [
        ([10, 20, 300, 200], [10, 20, 300, 200]),
        ([-5, -1, 300, 200], [0, 0, 300, 200]),
        ([], None),
        ([10, 20, 300], None),
        ([10, 20, 300, 200, 1], None),
        ([300, 20, 10, 200], None),
        ([10, 200, 300, 20], None),
        ([10, 20, 10, 200], None),
    ],
)
def test_only_a_box_with_an_area_is_usable(box: list[int], expected: list[int] | None) -> None:
    assert usable_box(box) == expected


def test_a_jpegs_size_is_read_from_its_header() -> None:
    assert jpeg_size(FRONT) == (170, 110)
    assert jpeg_size(JPEG) is None
    assert jpeg_size(FRONT[:20]) is None


def _disguised_jpeg(marker: int) -> bytes:
    """A JPEG over the pixel bound that shows a 16x16 frame header to a parser
    which reads a length after `marker`. libjpeg knows it has none, reads on and
    finds the real one.
    """
    real = _jpeg(MAX_PHOTO_SIDE + 1, 8)
    app0 = real[2:20]
    start = b"\xff\xd8\xff" + bytes([marker]) + app0
    # Such a parser takes APP0's marker, FF E0, for the length.
    fake_at = 4 + int.from_bytes(app0[:2])
    fake = b"\xff\xc0\x00\x11\x08\x00\x10\x00\x10\x03" + b"\x01\x11\x00" * 3
    comment = bytes(fake_at - len(start) - 4) + fake
    return start + b"\xff\xfe" + (len(comment) + 2).to_bytes(2) + comment + real[20:]


DISGUISED = {"ff01": _disguised_jpeg(0x01), "ff00": _disguised_jpeg(0x00)}
DISGUISED["ffd0"] = _disguised_jpeg(0xD0)


@pytest.mark.parametrize("data", DISGUISED.values(), ids=DISGUISED.keys())
def test_a_fake_frame_header_does_not_hide_the_real_size(data: bytes) -> None:
    assert jpeg_size(data) == (MAX_PHOTO_SIDE + 1, 8)


# A real 16x16 progressive JPEG, which PyMuPDF cannot write.
PROGRESSIVE = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERX"
    "RTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2Nj"
    "Y2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wgARCAAQABADASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAA"
    "AAX/xAAUAQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIQAxAAAAGkD//EABQQAQAAAAAAAAAAAAAAAAAAACD/2gAI"
    "AQEAAQUCH//EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQMBAT8Bf//EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAI"
    "AQIBAT8Bf//EABQQAQAAAAAAAAAAAAAAAAAAACD/2gAIAQEABj8CH//EABQQAQAAAAAAAAAAAAAAAAAAACD/2gAI"
    "AQEAAT8hH//aAAwDAQACAAMAAAAQA//EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQMBAT8Qf//EABQRAQAAAAAA"
    "AAAAAAAAAAAAAAD/2gAIAQIBAT8Qf//EABQQAQAAAAAAAAAAAAAAAAAAACD/2gAIAQEAAT8QH//Z"
)
# The same with its last scan repeated, past the bound on scans.
_LAST_SCAN = PROGRESSIVE[PROGRESSIVE.rindex(b"\xff\xda") : -2]
TOO_MANY_SCANS = PROGRESSIVE[:-2] + _LAST_SCAN * MAX_PHOTO_SCANS + PROGRESSIVE[-2:]


async def test_an_ordinary_progressive_jpeg_is_kept(
    client: AsyncClient, alice: Account, object_store: FakeStore
) -> None:
    assert 1 < jpeg_scans(PROGRESSIVE) <= MAX_PHOTO_SCANS
    response = await _import(client, alice, PROGRESSIVE)
    assert response.status_code == 201, response.text
    assert await _total(client, alice, "/documents/") == 1


def test_a_very_narrow_photo_makes_no_huge_page() -> None:
    with pymupdf.open(stream=card_pdf([_jpeg(8, MAX_PHOTO_SIDE)]), filetype="pdf") as pdf:
        assert pdf[0].rect.height == pytest.approx(243)
        assert pdf[0].rect.width == pytest.approx(1)


def test_the_card_pdf_refuses_bytes_it_cannot_decode() -> None:
    with pytest.raises(ValueError, match="readable"):
        card_pdf([JPEG])


async def test_a_draft_says_where_the_card_is_in_each_photo(
    alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    reader.reading = READING.model_copy(
        update={"front_box": [10, 20, 300, 200], "back_box": [-3, 0, 280, 190]}
    )
    body = (await scan_card(alice, front=JPEG, back=PNG))["scan"]
    assert body["front_box"] == [10, 20, 300, 200]
    assert body["back_box"] == [0, 0, 280, 190]


@pytest.mark.parametrize("box", [[], [1, 2, 3], [300, 20, 10, 200]])
async def test_a_box_that_makes_no_sense_is_dropped_not_refused(
    alice: Account, reader: FakeReader, scan_card: ScanCard, box: list[int]
) -> None:
    reader.reading = READING.model_copy(update={"front_box": box, "back_box": box})
    result = await scan_card(alice, front=JPEG, back=PNG)
    assert result["status"] == "ready", result
    assert result["scan"]["front_box"] is None
    assert result["scan"]["back_box"] is None


async def test_without_a_back_there_is_no_back_box(
    alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    reader.reading = READING.model_copy(update={"back_box": [1, 2, 30, 40]})
    body = (await scan_card(alice, front=JPEG))["scan"]
    assert body["back_box"] is None


async def _import(
    client: AsyncClient, account: Account, front: bytes | None = None, back: bytes | None = None
) -> Any:
    card = {"contact": {"name": "Ada Lovelace"}, "organization": {"name": "ACME GmbH"}}
    return await _post_import(client, card, account.headers, front, back)


async def _total(client: AsyncClient, account: Account, path: str) -> int:
    total: int = (await client.get(path, headers=account.headers)).json()["total"]
    return total


async def _assert_nothing_filed(client: AsyncClient, account: Account) -> None:
    for path in ("/contacts/", "/organizations/", "/documents/"):
        assert await _total(client, account, path) == 0, path


@pytest.mark.parametrize("photos", [[FRONT], [FRONT, BACK]], ids=["front", "front-and-back"])
async def test_import_keeps_the_photos_as_one_pdf_on_the_contact(
    client: AsyncClient, alice: Account, object_store: FakeStore, photos: list[bytes]
) -> None:
    response = await _import(client, alice, *photos)
    assert response.status_code == 201, response.text
    contact = response.json()

    listed = await client.get(f"/documents/?contact_id={contact['id']}", headers=alice.headers)
    assert listed.json()["total"] == 1
    document = listed.json()["items"][0]
    assert document["title"] == "Business card – Ada Lovelace"
    assert document["format"] == "pdf"
    assert document["has_preview"] is True

    content = await client.get(f"/documents/{document['id']}/content", headers=alice.headers)
    assert document["size"] == len(content.content)
    with pymupdf.open(stream=content.content, filetype="pdf") as pdf:
        # One page per side, front first: the front is landscape, the back not.
        assert [page.rect.width > page.rect.height for page in pdf] == [True, False][: len(photos)]
        embedded = [pdf.extract_image(page.get_images()[0][0])["image"] for page in pdf]
    assert embedded == photos
    assert len(object_store) == 2


async def test_import_holds_no_transaction_while_the_preview_renders(
    client: AsyncClient,
    alice: Account,
    object_store: FakeStore,
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_during_render: list[int] = []

    async def render(source: object) -> bytes:
        open_during_render.append(await test_documents.transactions_left_open(session_factory))
        return b"jpeg bytes"

    monkeypatch.setattr(business_cards, "render_preview", render)
    response = await _import(client, alice, FRONT)

    assert response.status_code == 201, response.text
    assert open_during_render == [0]


async def test_import_without_photos_makes_no_document(
    client: AsyncClient, alice: Account, object_store: FakeStore
) -> None:
    response = await _import(client, alice)
    assert response.status_code == 201, response.text
    assert await _total(client, alice, "/documents/") == 0
    assert object_store == {}


async def test_another_user_cannot_see_the_cards_document(
    client: AsyncClient, alice: Account, bob: Account, object_store: FakeStore
) -> None:
    await _import(client, alice, FRONT)
    document = (await client.get("/documents/", headers=alice.headers)).json()["items"][0]
    assert await _total(client, bob, "/documents/") == 0
    response = await client.get(f"/documents/{document['id']}/content", headers=bob.headers)
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("photos", "status"),
    [
        ([PNG], 415),
        ([FRONT, b"%PDF-1.7"], 415),
        ([FRONT + b"\x00" * (5 * 1024 * 1024)], 413),
        ([_jpeg(MAX_PHOTO_SIDE + 1, 8)], 413),
        ([FRONT, _jpeg(8, MAX_PHOTO_SIDE + 1)], 413),
        ([JPEG], 422),
        ([TOO_MANY_SCANS], 422),
        ([FRONT, TOO_MANY_SCANS], 422),
        *(([data], 413) for data in DISGUISED.values()),
    ],
    ids=[
        "png",
        "pdf-as-back",
        "too-large",
        "too-wide",
        "too-tall",
        "undecodable",
        "too-many-scans",
        "too-many-scans-at-the-back",
        *DISGUISED,
    ],
)
async def test_a_bad_photo_files_and_stores_nothing(
    client: AsyncClient,
    alice: Account,
    object_store: FakeStore,
    photos: list[bytes],
    status: int,
) -> None:
    response = await _import(client, alice, *photos)
    assert response.status_code == status, response.text
    await _assert_nothing_filed(client, alice)
    assert object_store.versions == {}


async def test_a_back_alone_is_a_document_of_one_page(
    client: AsyncClient, alice: Account, object_store: FakeStore
) -> None:
    response = await _import(client, alice, back=BACK)
    assert response.status_code == 201, response.text
    [document] = (await client.get("/documents/", headers=alice.headers)).json()["items"]
    content = await client.get(f"/documents/{document['id']}/content", headers=alice.headers)
    with pymupdf.open(stream=content.content, filetype="pdf") as pdf:
        assert pdf.page_count == 1


async def test_a_bad_back_alone_is_named_as_the_back(
    client: AsyncClient, alice: Account, object_store: FakeStore
) -> None:
    response = await _import(client, alice, back=PNG)
    assert response.status_code == 415, response.text
    assert "back" in response.json()["detail"]
    await _assert_nothing_filed(client, alice)


async def test_a_json_import_is_refused(client: AsyncClient, alice: Account) -> None:
    response = await client.post(
        "/business-cards/import",
        json={"contact": {"name": "Ada Lovelace"}},
        headers=alice.headers,
    )
    assert response.status_code == 422, response.text
    await _assert_nothing_filed(client, alice)


async def test_a_card_that_is_not_json_is_refused(client: AsyncClient, alice: Account) -> None:
    response = await client.post(
        "/business-cards/import", files={"card": (None, "{not json")}, headers=alice.headers
    )
    assert response.status_code == 422, response.text
    await _assert_nothing_filed(client, alice)


async def test_a_card_over_1_mb_is_refused(client: AsyncClient, alice: Account) -> None:
    card = {"contact": {"name": "Ada", "notes": "x" * (1024 * 1024)}}
    response = await _post_import(client, card, alice.headers)
    assert response.status_code == 400, response.text
    await _assert_nothing_filed(client, alice)


@pytest.mark.parametrize("chunked", [False, True], ids=["declared", "chunked"])
async def test_an_oversized_import_body_is_refused_before_it_is_parsed(
    client: AsyncClient, alice: Account, object_store: FakeStore, chunked: bool
) -> None:
    # No card at all: parsing it would answer 422.
    body = (
        b'--b\r\nContent-Disposition: form-data; name="front"; filename="f"\r\n\r\n'
        + b"x" * MAX_PHOTOS_BODY_BYTES
        + b"\r\n--b--\r\n"
    )

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(body), 1024 * 1024):
            yield body[start : start + 1024 * 1024]

    response = await client.post(
        "/business-cards/import",
        content=chunks() if chunked else body,
        headers={**alice.headers, "Content-Type": "multipart/form-data; boundary=b"},
    )
    assert response.status_code == 413, response.text
    await _assert_nothing_filed(client, alice)


@pytest.mark.parametrize(
    "error",
    [
        ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject"),
        EndpointConnectionError(endpoint_url="http://s3.invalid"),
    ],
    ids=["refused", "unreachable"],
)
@pytest.mark.parametrize("failing", ["file", "preview"])
async def test_a_store_that_refuses_the_photos_files_nothing(
    client: AsyncClient,
    alice: Account,
    object_store: FakeStore,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    failing: str,
) -> None:
    async def put_object(key: str, data: bytes, content_type: str) -> None:
        if key.endswith("_preview") == (failing == "preview"):
            raise error
        object_store.put(key, data)

    monkeypatch.setattr(documents, "put_object", put_object)
    response = await _import(client, alice, FRONT)
    assert response.status_code == 502, response.text
    assert "nothing was saved" in response.json()["detail"]
    await _assert_nothing_filed(client, alice)
    # What did arrive before the failure is removed again.
    assert object_store.versions == {}


async def test_a_store_failure_keeps_the_scan_for_another_try(
    client: AsyncClient,
    alice: Account,
    reader: FakeReader,
    scan_card: ScanCard,
    object_store: FakeStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def put_object(key: str, data: bytes, content_type: str) -> None:
        raise EndpointConnectionError(endpoint_url="http://s3.invalid")

    monkeypatch.setattr(documents, "put_object", put_object)
    scan_id = (await scan_card(alice))["id"]
    response = await _post_import(
        client, {"contact": {"name": "Ada Lovelace"}, "scan_id": scan_id}, alice.headers, FRONT
    )
    assert response.status_code == 502, response.text
    assert [item["id"] for item in await _listed(client, alice)] == [scan_id]


async def test_import_closes_the_scan_it_came_from(
    client: AsyncClient, alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    scan_id = (await scan_card(alice))["id"]
    response = await _post_import(
        client, {"contact": {"name": "Ada Lovelace"}, "scan_id": scan_id}, alice.headers
    )
    assert response.status_code == 201, response.text
    assert await _listed(client, alice) == []


async def test_a_refused_import_keeps_the_scan(
    client: AsyncClient, alice: Account, reader: FakeReader, scan_card: ScanCard
) -> None:
    scan_id = (await scan_card(alice))["id"]
    response = await _post_import(
        client,
        {"contact": {"name": "Ada", "known_day_rate": "800"}, "scan_id": scan_id},
        alice.headers,
    )
    assert response.status_code == 422
    assert [item["id"] for item in await _listed(client, alice)] == [scan_id]


async def test_import_still_files_a_card_whose_scan_has_expired(
    client: AsyncClient, alice: Account
) -> None:
    response = await _post_import(
        client,
        {"contact": {"name": "Ada"}, "scan_id": "00000000-0000-0000-0000-000000000001"},
        alice.headers,
    )
    assert response.status_code == 201, response.text


# --- Pure helpers ------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (JPEG, "image/jpeg"),
        (PNG, "image/png"),
        (b"GIF89a" + b"\x00" * 8, "image/gif"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"%PDF-1.7", None),
        (b"", None),
    ],
)
def test_image_types_are_recognised_by_their_bytes(data: bytes, expected: str | None) -> None:
    assert sniff_image_type(data) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("acme.example", "acme.example"),
        ("https://www.Acme.example/team", "acme.example"),
        ("www.acme.example", "acme.example"),
        ("not a domain", None),
        ("", None),
        (None, None),
    ],
)
def test_domains_are_normalised(value: str | None, expected: str | None) -> None:
    assert normalise_domain(value) == expected


def test_the_company_domain_falls_back_to_the_email() -> None:
    assert company_domain(CardReading(email="ada@acme.example")) == "acme.example"


def test_a_mailbox_providers_domain_is_not_the_companys() -> None:
    assert company_domain(CardReading(email="ada@gmail.com")) is None


def test_a_country_that_is_not_a_code_is_dropped() -> None:
    contact, _ = to_drafts(CardReading(name="Ada", country="Austria"))
    assert contact.country is None


# --- The Claude reader -------------------------------------------------------


def _claude(handler: Any) -> ClaudeCardReader:
    return ClaudeCardReader(
        "sk-test",
        "claude-opus-5-5",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )


def _message(text: str, stop_reason: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1500, "output_tokens": 180},
    }


async def test_the_claude_reader_sends_both_sides_and_parses_the_answer() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        assert request.headers["x-api-key"] == "sk-test"
        return httpx2.Response(200, json=_message(READING.model_dump_json()))

    read = await _claude(handler).read(
        [CardImage(JPEG, "image/jpeg"), CardImage(PNG, "image/png")], AiCall("m")
    )
    assert read.reading == READING
    assert read.usage == CardReadUsage(
        model="claude-opus-5-5", input_tokens=1500, output_tokens=180
    )

    content = sent[0]["messages"][0]["content"]
    images = [block for block in content if block["type"] == "image"]
    assert [image["source"]["media_type"] for image in images] == ["image/jpeg", "image/png"]
    assert sent[0]["model"] == "claude-opus-5-5"
    # Every field required, empty as null: with them optional the API refuses
    # the schema as too complex, or on the beta endpoint never answers (#262).
    schema = sent[0]["output_config"]["format"]["schema"]
    assert sorted(schema["required"]) == sorted(CardReading.model_fields)
    assert {"type": "null"} in schema["properties"]["street"]["anyOf"]
    # The boxes are plain arrays: the API allows 16 union-typed parameters, and
    # the other fields use them all.
    for field in ("front_box", "back_box"):
        assert schema["properties"][field]["type"] == "array"
    assert sum("anyOf" in prop for prop in schema["properties"].values()) <= 16


@pytest.mark.parametrize(
    ("text", "stop_reason"),
    [
        # A refusal carries no JSON, so the SDK's parser fails before returning.
        ("", "refusal"),
        ('{"name": "Ada', "max_tokens"),
        (READING.model_dump_json(), "refusal"),
    ],
)
async def test_the_claude_reader_reports_an_answer_it_cannot_use(
    text: str, stop_reason: str
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=_message(text, stop_reason=stop_reason))

    with pytest.raises(CardReadError):
        await _claude(handler).read([CardImage(JPEG, "image/jpeg")], AiCall("m"))


@pytest.mark.parametrize(
    ("text", "stop_reason"),
    [("", "refusal"), ("not JSON", "end_turn"), ('{"name": "Ada', "max_tokens")],
)
async def test_the_claude_reader_keeps_what_an_unusable_answer_cost(
    text: str, stop_reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ai_prices_eur", {"claude-opus-5-5": _price("4", "20")})

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=_message(text, stop_reason=stop_reason))

    call = AiCall("claude-opus-5-5")
    with pytest.raises(CardReadError):
        await _claude(handler).read([CardImage(JPEG, "image/jpeg")], call)

    assert call.sent and not call.timeout
    assert (call.input_tokens, call.output_tokens) == (1500, 180)
    assert call.cost_eur == Decimal("0.009600")


def _price(input: str, output: str, cached: str | None = None) -> ModelPrice:
    return ModelPrice(
        input=Decimal(input),
        output=Decimal(output),
        cached_input=None if cached is None else Decimal(cached),
    )


def _attempt(type: str, model: str, tokens: int, **cache: int) -> dict[str, Any]:
    return {
        "type": type,
        "model": model,
        "input_tokens": tokens,
        "output_tokens": tokens // 10,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        **cache,
    }


@pytest.mark.parametrize("both_priced", [True, False])
async def test_every_attempt_of_a_fallback_is_counted_at_its_own_price(
    both_priced: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    prices = {"claude-opus-5-5": _price("4", "20", "0.4")}
    if both_priced:
        prices["claude-haiku-5-5"] = _price("1", "5")
    monkeypatch.setattr(settings, "ai_prices_eur", prices)
    message = _message(READING.model_dump_json())
    message["model"] = "claude-haiku-5-5"
    message["usage"] = {
        "input_tokens": 2000,
        "output_tokens": 200,
        "output_tokens_details": {"thinking_tokens": 40},
        "iterations": [
            _attempt(
                "message",
                "claude-opus-5-5",
                1000,
                cache_read_input_tokens=500,
                cache_creation_input_tokens=100,
            ),
            _attempt("fallback_message", "claude-haiku-5-5", 2000),
        ],
    }

    call = AiCall("claude-opus-5-5")
    read = await _claude(lambda _: httpx2.Response(200, json=message)).read(
        [CardImage(JPEG, "image/jpeg")], call
    )

    assert call.model == "claude-haiku-5-5"
    assert (call.input_tokens, call.cached_input_tokens) == (3600, 500)
    assert (call.output_tokens, call.reasoning_tokens) == (300, 40)
    # (1100 * 4 + 500 * 0.4 + 100 * 20) + (2000 * 1 + 200 * 5), per million.
    assert call.cost_eur == (Decimal("0.009600") if both_priced else None)
    # What the review screen shows stays the answering model's own.
    assert (read.usage.input_tokens, read.usage.output_tokens) == (2000, 200)


@pytest.mark.parametrize(
    ("answered", "cost"),
    [
        # The dated form of the configured alias has the alias's price.
        ("claude-haiku-4-5-20251001", Decimal("0.002400")),
        # Another model does not.
        ("claude-haiku-4-6-20260101", None),
    ],
)
async def test_an_alias_is_priced_when_the_answer_names_the_dated_model(
    answered: str, cost: Decimal | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ai_prices_eur", {"claude-haiku-4-5": _price("1", "5")})
    message = _message(READING.model_dump_json())
    message["model"] = answered
    reader = ClaudeCardReader(
        "sk-test",
        "claude-haiku-4-5",
        http_client=httpx2.AsyncClient(
            transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=message))
        ),
    )
    call = AiCall("claude-haiku-4-5")

    await reader.read([CardImage(JPEG, "image/jpeg")], call)

    assert (call.model, call.cost_eur) == (answered, cost)


async def test_a_read_that_times_out_is_marked_so() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow")

    call = AiCall("m")
    with pytest.raises(TransientCardReadError):
        await _claude(handler).read([CardImage(JPEG, "image/jpeg")], call)

    assert call.sent and call.timeout and call.input_tokens is None


async def test_the_claude_reader_reports_an_api_error_without_its_body() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "x"}}
        )

    with pytest.raises(CardReadError, match="refused"):
        await _claude(handler).read([CardImage(JPEG, "image/jpeg")], AiCall("m"))


async def test_the_readers_client_is_closed_after_the_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-test")
    async with get_card_reader() as reader:
        assert isinstance(reader, ClaudeCardReader)
        assert not reader._client.is_closed()
    assert reader._client.is_closed()


async def test_without_a_key_there_is_no_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", None)
    async with get_card_reader() as reader:
        assert reader is None


@pytest.mark.parametrize(
    ("status", "transient"),
    [
        (None, True),  # timeout
        (0, True),  # no connection
        (429, True),
        (500, True),
        (529, True),
        (400, False),
        (200, False),  # a refusal
    ],
)
async def test_only_what_waiting_can_cure_is_transient_and_asked_once(
    status: int | None, transient: bool
) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if status is None:
            raise httpx2.ReadTimeout("slow")
        if status == 0:
            raise httpx2.ConnectError("refused")
        if status == 200:
            return httpx2.Response(200, json=_message("", stop_reason="refusal"))
        return httpx2.Response(
            status, json={"type": "error", "error": {"type": "api_error", "message": "x"}}
        )

    with pytest.raises(CardReadError) as raised:
        await _claude(handler).read([CardImage(JPEG, "image/jpeg")], AiCall("m"))
    assert isinstance(raised.value, TransientCardReadError) is transient
    # The job does the retrying, not the client.
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("response", "shown", "logged"),
    [
        (httpx2.ReadTimeout("slow"), "took too long", "timed out"),
        (httpx2.ConnectError("refused"), "Could not reach", "could not connect"),
        (
            httpx2.Response(
                429,
                json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}},
            ),
            "busy",
            "HTTP 429 rate_limit_error: slow",
        ),
        (
            httpx2.Response(
                400,
                json={
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "message": "Your credit balance is too low",
                    },
                },
            ),
            "refused",
            "HTTP 400 invalid_request_error: Your credit balance is too low",
        ),
    ],
)
async def test_every_failed_read_is_logged(
    caplog: pytest.LogCaptureFixture,
    response: httpx2.Response | Exception,
    shown: str,
    logged: str,
) -> None:
    # The SDK's own retry line used to be the only trace of a timeout, a
    # connection error or a rate limit.
    def handler(request: httpx2.Request) -> httpx2.Response:
        if isinstance(response, Exception):
            raise response
        return response

    with pytest.raises(CardReadError, match=shown):
        await _claude(handler).read([CardImage(JPEG, "image/jpeg")], AiCall("m"))
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert any(logged in message for message in errors), errors


async def test_import_gives_a_customer_ninety_days_unless_the_card_says_otherwise(
    client: AsyncClient, alice: Account
) -> None:
    customer = await _post_import(
        client, {"contact": {"name": "Ada Lovelace", "relation_type": "customer"}}, alice.headers
    )
    off = await _post_import(
        client,
        {
            "contact": {
                "name": "Grace Hopper",
                "relation_type": "customer",
                "keep_in_touch_days": None,
            }
        },
        alice.headers,
    )
    plain = await _post_import(client, {"contact": {"name": "Alan"}}, alice.headers)

    assert customer.json()["keep_in_touch_days"] == 90
    assert off.json()["keep_in_touch_days"] is None
    assert plain.json()["keep_in_touch_days"] is None


async def test_an_outage_is_not_worded_as_a_rejection() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            529, json={"type": "error", "error": {"type": "overloaded_error", "message": "x"}}
        )

    with pytest.raises(TransientCardReadError, match="temporarily unavailable"):
        await _claude(handler).read([CardImage(JPEG, "image/jpeg")], AiCall("m"))


# --- The cap on waiting scans (#630) -----------------------------------------

Sessions = async_sessionmaker[AsyncSession]

_TWO_WAITING = "2 cards are still waiting to be read. Try again when some of them are done."


@pytest.fixture
async def two_may_wait(session_factory: Sessions) -> None:
    async with session_factory() as session:
        session.add(
            CardLimits(id=1, scans_per_window=30, imports_per_window=30, max_waiting_scans=2)
        )
        await session.commit()


async def _add_scan(sessions: Sessions, account: Account, status: str) -> None:
    async with sessions() as session:
        session.add(BusinessCardScanRow(user_id=account.id, status=status))
        await session.commit()


@pytest.mark.usefixtures("two_may_wait")
async def test_only_so_many_scans_may_wait(
    client: AsyncClient,
    alice: Account,
    bob: Account,
    reader: FakeReader,
    job_queue: InMemoryConnector,
    run_jobs: RunJobs,
) -> None:
    for _ in range(2):
        await _scan_id(client, alice)

    refused = await _upload(client, alice, front=JPEG)
    assert refused.status_code == 429, refused.text
    assert refused.json() == {"detail": _TWO_WAITING}
    assert "Retry-After" not in refused.headers
    assert len(await _listed(client, alice)) == 2
    assert len(job_queue.jobs) == 2
    await _scan_id(client, bob)

    # Read, they wait no longer.
    await run_jobs()
    assert {s["status"] for s in await _listed(client, alice)} == {"ready"}
    await _scan_id(client, alice)


@pytest.mark.usefixtures("two_may_wait")
async def test_a_scan_being_read_counts_and_a_failed_one_does_not(
    client: AsyncClient, alice: Account, reader: FakeReader, session_factory: Sessions
) -> None:
    await _add_scan(session_factory, alice, "failed")
    await _add_scan(session_factory, alice, "reading")
    await _scan_id(client, alice)

    assert (await _upload(client, alice, front=JPEG)).status_code == 429


@pytest.mark.usefixtures("two_may_wait")
async def test_discarding_a_waiting_scan_makes_room(
    client: AsyncClient, alice: Account, reader: FakeReader
) -> None:
    first = await _scan_id(client, alice)
    await _scan_id(client, alice)
    assert (await _upload(client, alice, front=JPEG)).status_code == 429

    discarded = await client.delete(f"/business-cards/scans/{first}", headers=alice.headers)
    assert discarded.status_code == 204

    await _scan_id(client, alice)


@pytest.mark.usefixtures("two_may_wait")
async def test_uploads_arriving_together_cannot_pass_the_cap(
    client: AsyncClient, alice: Account, reader: FakeReader
) -> None:
    responses = await asyncio.gather(*(_upload(client, alice, front=JPEG) for _ in range(5)))

    assert sorted(r.status_code for r in responses) == [202, 202, 429, 429, 429]
    assert len(await _listed(client, alice)) == 2


async def test_one_waiting_card_is_named_in_the_singular(
    client: AsyncClient, alice: Account, reader: FakeReader, session_factory: Sessions
) -> None:
    async with session_factory() as session:
        session.add(
            CardLimits(id=1, scans_per_window=30, imports_per_window=30, max_waiting_scans=1)
        )
        await session.commit()
    await _scan_id(client, alice)

    refused = await _upload(client, alice, front=JPEG)

    assert refused.json() == {
        "detail": "1 card is still waiting to be read. Try again when it is done."
    }


@pytest.mark.parametrize(
    ("status", "kind", "message", "about_the_setup"),
    [
        (400, "invalid_request_error", "Could not process image", False),
        (413, "request_too_large", "Request exceeds the maximum size", False),
        (400, "invalid_request_error", "messages.0.content.1: too large for this model", False),
        (400, "invalid_request_error", "This model does not support the effort parameter.", True),
        (
            400,
            "invalid_request_error",
            "output_config.format: Extra inputs are not permitted",
            True,
        ),
        (400, "invalid_request_error", "Unexpected value for the anthropic-beta header", True),
        (400, "invalid_request_error", "fallbacks: not available", True),
        (400, "invalid_request_error", "Your credit balance is too low", True),
        (401, "authentication_error", "invalid x-api-key", True),
        (403, "permission_error", "not allowed", True),
        (404, "not_found_error", "model", True),
    ],
)
async def test_the_claude_reader_tells_a_bad_photo_from_a_bad_setup(
    status: int, kind: str, message: str, about_the_setup: bool
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status, json={"type": "error", "error": {"type": kind, "message": message}}
        )

    with pytest.raises(CardReadError) as caught:
        await _claude(handler).read([CardImage(JPEG, "image/jpeg")], AiCall("m"))

    assert isinstance(caught.value, CardServiceError) is about_the_setup
    if isinstance(caught.value, CardServiceError):
        assert f"(HTTP {status}): " in caught.value.summary
        assert message not in caught.value.summary or message == "model"
