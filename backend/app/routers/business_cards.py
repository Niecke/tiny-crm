"""Business card scanning (#262): photos of a card in, a contact and its company out.

Nothing is filed that the operator has not seen:

1. POST /business-cards/scan stores the photos on a scan and queues the read
   (app/jobs/business_cards.py, #287).
2. GET /business-cards/scans and /scans/{id} show the open scans and, once one
   is read, its draft plus the company already on file that the card most likely
   belongs to. DELETE /scans/{id} discards one.
3. POST /business-cards/import files the corrected draft — the company, if it
   is new, the contact under it, and the card's photos as one PDF document on
   that contact — and closes the scan, in one transaction, so a failure never
   leaves a company with nobody at it.
"""

import logging
import re
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from procrastinate.exceptions import ProcrastinateException
from pydantic import Json
from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.archive import live
from app.auth import current_active_user
from app.auth.users import User
from app.body_limit import DEFAULT_MAX_BODY_BYTES, max_body
from app.business_cards import (
    MAX_IMAGE_BYTES,
    MAX_PHOTO_SCANS,
    MAX_PHOTO_SIDE,
    CardImage,
    CardReading,
    CardReadUsage,
    card_pdf,
    jpeg_scans,
    jpeg_size,
    sniff_image_type,
    usable_box,
)
from app.card_limits import card_limits
from app.config import settings
from app.db import get_session, one_at_a_time
from app.jobs.business_cards import read_business_card
from app.models.business_card import BusinessCardScanRow
from app.models.contact import Contact
from app.models.organization import Organization
from app.pdf_preview import render_preview
from app.ratelimit import charge_user
from app.routers.contacts import (
    _check_organization,
    _reject_orphan_rate,
    with_default_interval,
)
from app.routers.documents import store_pdf
from app.schemas.business_card import (
    BusinessCardImport,
    BusinessCardScan,
    CardContactDraft,
    CardOrganizationDraft,
    CardScanListItem,
    CardScanRead,
    OrganizationMatch,
)
from app.schemas.contact import ContactRead

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/business-cards", tags=["business-cards"])

# Mailbox providers: an address there says nothing about the company.
_FREEMAIL = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "yahoo.com",
        "icloud.com",
        "me.com",
        "proton.me",
        "protonmail.com",
        "gmx.at",
        "gmx.de",
        "gmx.net",
        "web.de",
        "t-online.de",
        "aon.at",
        "a1.net",
        "mail.com",
    }
)


# Two photos of MAX_IMAGE_BYTES, and the default for the rest of the form.
MAX_PHOTOS_BODY_BYTES = 2 * MAX_IMAGE_BYTES + DEFAULT_MAX_BODY_BYTES
_PHOTOS_TOO_LARGE = "The card's photos are too large"


async def _read_photo(file: UploadFile, side: str) -> bytes:
    """The upload's bytes, refused if it is over MAX_IMAGE_BYTES."""
    size = file.size
    if size is not None and size > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail=f"The {side} photo is larger than 5 MB")
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail=f"The {side} photo is larger than 5 MB")
    return data


async def _read_image(file: UploadFile, side: str) -> CardImage:
    data = await _read_photo(file, side)
    media_type = sniff_image_type(data)
    if media_type is None:
        raise HTTPException(
            status_code=415, detail=f"The {side} photo must be a JPEG, PNG, GIF or WebP image"
        )
    return CardImage(data, media_type)


def _card_document(photos: list[tuple[str, bytes]]) -> bytes | None:
    """The photos of an import as one PDF, or None when none were sent.

    Refuses a bad photo before anything is written.
    """
    if not photos:
        return None
    for side, data in photos:
        if sniff_image_type(data) != "image/jpeg":
            raise HTTPException(status_code=415, detail=f"The {side} photo must be a JPEG image")
        if jpeg_scans(data) > MAX_PHOTO_SCANS:
            raise HTTPException(status_code=422, detail=f"The {side} photo has too many scans")
        size = jpeg_size(data)
        if size is None:
            raise HTTPException(status_code=422, detail="A card photo could not be read")
        if max(size) > MAX_PHOTO_SIDE:
            raise HTTPException(
                status_code=413,
                detail=f"The {side} photo is larger than {MAX_PHOTO_SIDE} pixels a side",
            )
    try:
        return card_pdf([data for _, data in photos])
    except ValueError:
        raise HTTPException(status_code=422, detail="A card photo could not be read") from None


def _clean(value: str | None) -> str | None:
    """Trimmed, and None rather than an empty string."""
    if value is None:
        return None
    value = value.strip()
    return value or None


def normalise_domain(value: str | None) -> str | None:
    """`https://www.Acme.example/team` → `acme.example`. None for anything that
    is not a host name."""
    value = _clean(value)
    if value is None:
        return None
    host = urlsplit(value if "://" in value else f"//{value}").hostname
    if not host or "." not in host:
        return None
    host = host.lower().removeprefix("www.")
    return host


def company_domain(reading: CardReading) -> str | None:
    """The company's domain: printed as such, else the website's, else the
    email's — unless that is a mailbox provider's."""
    for candidate in (reading.organization_domain, reading.website):
        domain = normalise_domain(candidate)
        if domain:
            return domain
    for address in (reading.email, reading.organization_email):
        address = _clean(address)
        if address and "@" in address:
            domain = normalise_domain(address.rsplit("@", 1)[1])
            if domain and domain not in _FREEMAIL:
                return domain
    return None


def _country(value: str | None) -> str | None:
    value = _clean(value)
    return value.upper() if value and re.fullmatch(r"[A-Za-z]{2}", value) else None


def to_drafts(reading: CardReading) -> tuple[CardContactDraft, CardOrganizationDraft | None]:
    contact = CardContactDraft(
        name=_clean(reading.name),
        job_title=_clean(reading.job_title),
        email=_clean(reading.email),
        email_secondary=_clean(reading.email_secondary),
        phone=_clean(reading.phone),
        phone_secondary=_clean(reading.phone_secondary),
        website=_clean(reading.website),
        street=_clean(reading.street),
        postal_code=_clean(reading.postal_code),
        city=_clean(reading.city),
        country=_country(reading.country),
        notes=_clean(reading.notes),
    )
    name = _clean(reading.organization_name)
    if name is None:
        return contact, None
    # A card prints one address, and it is the office's: the company keeps it
    # as one line, the contact in parts.
    place = " ".join(p for p in (contact.postal_code, contact.city) if p)
    address = ", ".join(p for p in (contact.street, place, contact.country) if p) or None
    organization = CardOrganizationDraft(
        name=name,
        domain=company_domain(reading),
        email=_clean(reading.organization_email),
        phone=_clean(reading.organization_phone),
        address=address,
    )
    return contact, organization


# The host part of a domain stored as typed — "acme.example",
# "www.acme.example", "https://www.Acme.example/team?ref=card" — in SQL, the
# same reduction normalise_domain() makes on the card's side.
_HOST_PATTERN = r"^([a-z][a-z0-9+.-]*://)?(www\.)?([^/?#:]*).*$"


def _stored_host() -> ColumnElement[str]:
    return func.regexp_replace(func.lower(func.trim(Organization.domain)), _HOST_PATTERN, r"\3")


async def find_organization(
    session: AsyncSession, user: User, draft: CardOrganizationDraft
) -> OrganizationMatch | None:
    """The live company on file this card belongs to: same domain first, then
    the same name ignoring case."""
    owned = select(Organization).where(Organization.user_id == user.id, live(Organization))
    if draft.domain:
        found = await session.scalar(
            owned.where(_stored_host() == draft.domain)
            .order_by(Organization.created_at.asc())
            .limit(1)
        )
        if found is not None:
            return OrganizationMatch(id=found.id, name=found.name, matched_on="domain")
    found = await session.scalar(
        owned.where(func.lower(func.trim(Organization.name)) == draft.name.lower())
        .order_by(Organization.created_at.asc())
        .limit(1)
    )
    if found is not None:
        return OrganizationMatch(id=found.id, name=found.name, matched_on="name")
    return None


# Two budgets (#630): every card takes one scan and one import.
async def _charge_scan(
    session: AsyncSession = Depends(get_session), user: User = Depends(current_active_user)
) -> None:
    await charge_user("card-scans", user.id, (await card_limits(session)).scans_per_window)


async def _charge_import(
    session: AsyncSession = Depends(get_session), user: User = Depends(current_active_user)
) -> None:
    await charge_user("card-imports", user.id, (await card_limits(session)).imports_per_window)


async def _check_waiting_scans(session: AsyncSession, user: User) -> None:
    """429 when the user has as many scans waiting to be read as allowed.

    Holds a lock until the transaction ends, so the count still stands when the
    caller's new scan is committed: uploads arriving together cannot all pass.
    """
    await one_at_a_time(session, f"card-scans:{user.id}")
    limit = (await card_limits(session)).max_waiting_scans
    waiting = await session.scalar(
        select(func.count())
        .select_from(BusinessCardScanRow)
        .where(
            BusinessCardScanRow.user_id == user.id,
            BusinessCardScanRow.status.in_(("pending", "reading")),
        )
    )
    if (waiting or 0) >= limit:
        cards = "1 card is" if waiting == 1 else f"{waiting} cards are"
        when = "it is done" if waiting == 1 else "some of them are done"
        # No Retry-After: when there is room again depends on the worker.
        raise HTTPException(
            status_code=429,
            detail=f"{cards} still waiting to be read. Try again when {when}.",
        )


@router.post(
    "/scan",
    response_model=CardScanRead,
    status_code=202,
    dependencies=[Depends(_charge_scan)],
)
@max_body(MAX_PHOTOS_BODY_BYTES, _PHOTOS_TOO_LARGE)
async def scan_business_card(
    front: Annotated[UploadFile, File(description="Photo of the card's front")],
    back: Annotated[UploadFile | None, File(description="Photo of the card's back")] = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> CardScanRead:
    """Take photos of a card's front and, if it has one, its back, to be read.

    Answers at once; the worker reads the card and GET /scans/{id} shows the
    draft. The scan keeps the photos only until then: `import` is sent them
    again to file them.
    """
    if not settings.anthropic_api_key:
        raise HTTPException(
            status_code=503,
            detail="Business card scanning is not set up: ANTHROPIC_API_KEY is not configured",
        )
    front_image = await _read_image(front, "front")
    back_image = await _read_image(back, "back") if back is not None else None
    await _check_waiting_scans(session, user)
    scan = BusinessCardScanRow(
        user_id=user.id,
        front=front_image.data,
        back=back_image.data if back_image else None,
    )
    session.add(scan)
    # Committed before the job is deferred: the worker may take it at once.
    await session.commit()
    await session.refresh(scan)
    try:
        await read_business_card.defer_async(scan_id=str(scan.id))
    except ProcrastinateException:
        await session.delete(scan)
        await session.commit()
        raise HTTPException(status_code=503, detail="QUEUE_UNAVAILABLE") from None
    return CardScanRead(id=scan.id, status="pending", created_at=scan.created_at)


def _owned_scan(scan_id: UUID, user: User) -> tuple[ColumnElement[bool], ...]:
    return (BusinessCardScanRow.id == scan_id, BusinessCardScanRow.user_id == user.id)


@router.get("/scans", response_model=list[CardScanListItem])
async def list_card_scans(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> list[CardScanListItem]:
    """The scans not yet imported or discarded, newest first."""
    rows = await session.scalars(
        select(BusinessCardScanRow)
        .where(BusinessCardScanRow.user_id == user.id)
        .order_by(BusinessCardScanRow.created_at.desc(), BusinessCardScanRow.id)
    )
    items = []
    for row in rows:
        reading = CardReading.model_validate(row.reading or {})
        items.append(
            CardScanListItem.model_validate(
                {
                    "id": row.id,
                    "status": row.status,
                    "error": row.error,
                    "created_at": row.created_at,
                    "contact_name": _clean(reading.name),
                    "organization_name": _clean(reading.organization_name),
                }
            )
        )
    return items


@router.get("/scans/{scan_id}", response_model=CardScanRead)
async def get_card_scan(
    scan_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> CardScanRead:
    """One scan and, when it is ready, the draft with the company on file the
    card most likely belongs to — matched now, not when the card was read."""
    row = await session.scalar(select(BusinessCardScanRow).where(*_owned_scan(scan_id, user)))
    if row is None:
        raise HTTPException(status_code=404, detail="Scan not found")
    draft = None
    if row.status == "ready":
        reading = CardReading.model_validate(row.reading)
        contact, organization = to_drafts(reading)
        match = await find_organization(session, user, organization) if organization else None
        draft = BusinessCardScan(
            contact=contact,
            organization=organization,
            match=match,
            usage=CardReadUsage.model_validate(row.usage),
            front_box=usable_box(reading.front_box),
            back_box=usable_box(reading.back_box),
        )
    return CardScanRead.model_validate(
        {
            "id": row.id,
            "status": row.status,
            "error": row.error,
            "created_at": row.created_at,
            "scan": draft,
        }
    )


@router.delete("/scans/{scan_id}", status_code=204)
async def discard_card_scan(
    scan_id: UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> None:
    """Throw a scan away, photos and draft, whatever state it is in."""
    result = await session.execute(
        delete(BusinessCardScanRow)
        .where(*_owned_scan(scan_id, user))
        .returning(BusinessCardScanRow.id)
    )
    if result.first() is None:
        raise HTTPException(status_code=404, detail="Scan not found")
    await session.commit()


@router.post(
    "/import",
    response_model=ContactRead,
    status_code=201,
    dependencies=[Depends(_charge_import)],
)
@max_body(MAX_PHOTOS_BODY_BYTES, _PHOTOS_TOO_LARGE)
async def import_business_card(
    card: Annotated[Json[BusinessCardImport], Form(description="The corrected card, as JSON")],
    front: Annotated[UploadFile | None, File(description="The card's front, a JPEG")] = None,
    back: Annotated[UploadFile | None, File(description="The card's back, a JPEG")] = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> Contact:
    """File a checked card: a new company if one is given, the contact under it,
    and the photos, if sent, as a PDF document on the contact.

    If the object store refuses the file, the answer is 502 and nothing is filed.
    """
    if card.organization is not None and card.contact.organization_id is not None:
        raise HTTPException(
            status_code=422,
            detail="Send either a new organization or contact.organization_id, not both",
        )
    _reject_orphan_rate(card.contact.known_day_rate, card.contact.rate_currency)
    photos = [
        (side, await _read_photo(file, side))
        for side, file in (("front", front), ("back", back))
        if file is not None
    ]
    pdf = _card_document(photos)
    preview_image = None
    if pdf is not None:
        # A render can take long: no database connection is held meanwhile.
        await session.commit()
        preview_image = await render_preview(pdf)
    await _check_organization(session, card.contact.organization_id, user)

    values = card.contact.model_dump()
    if card.organization is not None:
        organization = Organization(**card.organization.model_dump(), user_id=user.id)
        session.add(organization)
        await session.flush()
        values["organization_id"] = organization.id
    values = with_default_interval(
        values, sent="keep_in_touch_days" in card.contact.model_fields_set
    )
    contact = Contact(**values, user_id=user.id)
    session.add(contact)
    if pdf is not None:
        await session.flush()
        try:
            title = f"Business card – {contact.name}"
            document = await store_pdf(user.id, title, pdf, preview_image, [contact])
        except (BotoCoreError, ClientError):
            logger.exception("Could not store a business card's photos")
            raise HTTPException(
                status_code=502,
                detail="The card's photos could not be stored, so nothing was saved — try again",
            ) from None
        session.add(document)
    if card.scan_id is not None:
        # An id that matches nothing is ignored: the corrected card must not be
        # lost because its draft expired meanwhile.
        await session.execute(delete(BusinessCardScanRow).where(*_owned_scan(card.scan_id, user)))
    await session.commit()
    await session.refresh(contact)
    return contact
