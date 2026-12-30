"""Reading a business card: photos of its sides in, the fields printed on it out.

The reading is done by Claude's vision model through the Anthropic API. OCR
alone would hand back a column of text and leave the hard part — which line is
the person, which the company, which number the switchboard — to a pile of
heuristics; the model answers that directly, into a fixed schema.

Nothing here writes to the database or the object store. A reading is a draft the operator checks
and corrects before anything is filed (app/routers/business_cards.py), because
a misread digit in a phone number is not something to find out about later.

A scan sends the photos to Anthropic. They wait in the scan row only until the
worker has read them (app/jobs/business_cards.py), and are cleared on success and
on final failure. Only filing the checked card keeps them: the client sends them
again, and they become one PDF on the contact (card_pdf). Neither the photos nor
the reading ever appear in a log line.
"""

from __future__ import annotations

import base64
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol

import anthropic
import httpx2
from anthropic.types.beta import (
    BetaFallbackMessageIterationUsage,
    BetaMessageIterationUsage,
    BetaUsage,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.ai_usage import AiCall, cost_of
from app.config import settings

logger = logging.getLogger(__name__)

ImageType = Literal["image/jpeg", "image/png", "image/gif", "image/webp"]

# The API's own ceiling for one image. The client scales photos down before
# sending them, so a real card never comes near it.
MAX_IMAGE_BYTES = 5 * 1024 * 1024

# The longest side, in pixels, of a photo that is kept. A small file can hold a
# huge picture, and decoding it costs memory by the pixel. The client sends at
# most 1600.
MAX_PHOTO_SIDE = 3000

# Every scan of a progressive JPEG is another pass over the whole picture, and a
# scan takes only a few bytes, so a small file can keep a decode busy for
# minutes. An ordinary one has about 10.
MAX_PHOTO_SCANS = 100

# Long enough for a slow vision request, short enough that the scan screen
# gives up rather than spins.
READ_TIMEOUT_SECONDS = 60

# Routes a declined request to another model instead of failing it outright.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass(frozen=True)
class CardImage:
    data: bytes
    media_type: ImageType


def sniff_image_type(data: bytes) -> ImageType | None:
    """The image format from its first bytes, or None for anything else.

    The upload's declared content type is whatever the browser guessed; the
    model is only sent what it can actually decode.
    """
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def jpeg_scans(data: bytes) -> int:
    """How many scans a JPEG has, at most.

    Counts the start-of-scan marker, which compressed picture data cannot
    contain. A thumbnail in the metadata adds its own, so the count can be too
    high, never too low.
    """
    return data.count(b"\xff\xda")


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) from a JPEG's header, without decoding the picture.
    None if MuPDF cannot read one.

    MuPDF reads it with the libjpeg that decodes the photo later, so the two
    cannot disagree. A marker parser of our own could be led to another size.
    """
    from pymupdf import mupdf

    try:
        image = mupdf.fz_new_image_from_buffer(mupdf.fz_new_buffer_from_copied_data(data))
    except Exception:
        # pymupdf's errors derive from Exception only.
        return None
    return image.w(), image.h()


def _every_field_required(schema: dict[str, Any]) -> None:
    schema["required"] = list(schema.get("properties", {}))


class CardReading(BaseModel):
    """What the model reads off the card. Every field may be empty: a card
    without a street address is normal, and a guess would be worse than a gap.

    The descriptions are the model's instructions for each field.

    Empty means null, not left out: the schema the model answers to lists
    every field as required. With all of them optional the API refuses the
    schema as too complex — and on the beta endpoint, rather than saying so,
    it never answered, and every scan timed out (#262). The defaults stay, so
    the code can still build a reading from a few fields.
    """

    model_config = ConfigDict(json_schema_extra=_every_field_required)

    name: str | None = Field(None, description="The person's full name, as printed.")
    job_title: str | None = Field(None, description="The person's role or title.")
    email: str | None = Field(None, description="The person's own email address.")
    email_secondary: str | None = Field(None, description="A second personal email, if any.")
    phone: str | None = Field(
        None, description="The person's direct or mobile number, in international format."
    )
    phone_secondary: str | None = Field(
        None, description="A second personal number, in international format."
    )
    website: str | None = Field(None, description="The website printed on the card, as a URL.")
    street: str | None = Field(None, description="Street and house number.")
    postal_code: str | None = None
    city: str | None = None
    country: str | None = Field(
        None,
        description="ISO 3166-1 alpha-2 code, e.g. AT. Infer it from the address or the "
        "phone prefix only when unambiguous.",
    )
    organization_name: str | None = Field(
        None,
        description="The company, firm or brand the person works for, as printed — often "
        "the logo or the most prominent name on the card, and often without a legal form "
        "such as GmbH, e.U. or Ltd. It belongs here even then, not in notes.",
    )
    organization_domain: str | None = Field(
        None, description="The company's domain without scheme or www, e.g. acme.example."
    )
    organization_email: str | None = Field(
        None, description="A shared company address such as office@ or info@."
    )
    organization_phone: str | None = Field(
        None, description="The company's switchboard number, in international format."
    )
    notes: str | None = Field(
        None,
        description="Anything else printed on the card worth keeping: VAT or registration "
        "numbers, social profiles, a second office. Not slogans, and not the company's "
        "name — that is organization_name.",
    )
    # Plain lists, empty for "none": the fields above already use all 16
    # union-typed parameters the API allows, so these must not be nullable. It
    # takes no length or range constraints either; usable_box() checks.
    front_box: list[int] = Field(
        default_factory=list,
        description="The card's outer edges in the front photo as [x1, y1, x2, y2] "
        "(top-left and bottom-right corners) in pixel coordinates; an empty list if "
        "the edges cannot be told.",
    )
    back_box: list[int] = Field(
        default_factory=list,
        description="The same for the back photo; an empty list if there is no back "
        "photo or the edges cannot be told.",
    )

    @property
    def names_someone(self) -> bool:
        """Whether there is a person or a company to file at all."""
        return any((value or "").strip() for value in (self.name, self.organization_name))


def usable_box(box: list[int]) -> list[int] | None:
    """[left, top, right, bottom] if it describes an area, otherwise None."""
    if len(box) != 4:
        return None
    left, top, right, bottom = box
    left, top = max(left, 0), max(top, 0)
    if right <= left or bottom <= top:
        return None
    return [left, top, right, bottom]


# The card's long edge on paper, in points (85.6 mm).
_PAGE_SIDE = 243


def card_pdf(photos: list[bytes]) -> bytes:
    """One page per JPEG, in the order given, each in its photo's proportions.
    The longer side of a page is fixed, so rendering one stays cheap however
    narrow the photo is.

    The JPEGs are embedded as they are. JPEG only: pymupdf stores other formats
    uncompressed. Raises ValueError for bytes it cannot decode.
    """
    import pymupdf

    with pymupdf.open() as doc:
        for data in photos:
            try:
                pix = pymupdf.Pixmap(data)
                scale = _PAGE_SIDE / max(pix.width, pix.height)
                # MuPDF takes a side under 1 pt for no page size at all.
                page = doc.new_page(
                    width=max(1, pix.width * scale), height=max(1, pix.height * scale)
                )
                page.insert_image(page.rect, stream=data)
            except Exception as exc:
                # pymupdf's errors derive from Exception only.
                raise ValueError("Not a readable image") from exc
        # pymupdf is unannotated, so this would otherwise be an implicit Any.
        pdf: bytes = doc.tobytes(garbage=3, deflate=True)
    return pdf


SYSTEM_PROMPT = """\
You read business cards for a small CRM. You are given photos of the sides of \
one card and return what is printed on it, field by field.

Copy names, titles and addresses exactly as printed, keeping their language and \
accents. Write phone numbers in international format (+43 1 234 5678) when the \
country is clear. Keep a person's own email and number apart from the company's \
shared ones (office@, info@, a switchboard). The company is often printed only \
as a logo or brand name, without GmbH, e.U. or a similar legal form; it is still \
the company. Leave a field empty when the card does not show it; never invent \
or complete a value. If the photos do not show a business card, leave every \
field empty.

Also give the outer edges of the card in each photo as front_box and back_box, \
in absolute pixel coordinates of that photo, not normalized or relative ones."""


class CardReadError(RuntimeError):
    """The card could not be read. The text is safe to show the operator."""


class TransientCardReadError(CardReadError):
    """A failure that waiting can cure: the same photos are worth another try."""


class CardServiceError(CardReadError):
    """Anthropic refused the request: a bad key or model, no credit. Unlike a
    photo that cannot be read, it says something about the setup."""

    def __init__(self, message: str, *, summary: str) -> None:
        super().__init__(message)
        # For the System page: the status and a fixed reason, no reply text.
        self.summary = summary


class CardReadUsage(BaseModel):
    """What one read cost: the model that answered and the tokens it billed.

    Shown on the review screen so the cost of a scan can be checked against
    the price list without opening the Anthropic console.
    """

    # The model that actually answered — after a refusal fallback, not the one
    # asked for.
    model: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class CardRead:
    reading: CardReading
    usage: CardReadUsage


class CardReader(Protocol):
    async def read(self, images: list[CardImage], call: AiCall) -> CardRead:
        """Read one card from the photos of its sides, or raise CardReadError.
        What the request used is put on `call`, also for an unusable answer."""


class ClaudeCardReader:
    def __init__(
        self,
        api_key: str,
        model: str,
        # Injected by the tests; production talks to the network.
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key,
            timeout=READ_TIMEOUT_SECONDS,
            # The job retries (app/jobs/business_cards.py). A retry in here
            # would let one read outlast the worker's shutdown grace.
            max_retries=0,
            http_client=http_client,
        )
        self._model = model

    async def aclose(self) -> None:
        """Close the client's connection pool."""
        await self._client.close()

    async def read(self, images: list[CardImage], call: AiCall) -> CardRead:
        # The boxes are in the pixels the model sees. They match the uploaded
        # photo (1600 px at most) on a high-resolution model such as the
        # default; a standard-tier BUSINESS_CARD_MODEL downscales past 1568 px,
        # and the crops would be off.
        content: list[anthropic.types.beta.BetaContentBlockParam] = []
        for side, image in zip(("Front", "Back"), images, strict=False):
            content.append({"type": "text", "text": f"{side} of the card:"})
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": image.media_type,
                        "data": base64.standard_b64encode(image.data).decode("ascii"),
                    },
                }
            )
        content.append({"type": "text", "text": "Read this business card."})

        call.started()
        try:
            # Not `parse()`: it raises on an answer that does not fit the schema
            # before handing over what that answer cost.
            response = await self._client.beta.messages.create(
                model=self._model,
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": content}],
                # Transcription, not reasoning: the low end is plenty, and the
                # operator is waiting on the answer.
                output_config={
                    "effort": "low",
                    "format": {
                        "type": "json_schema",
                        "schema": anthropic.transform_schema(CardReading),
                    },
                },
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        # Every failure is logged before it is raised. Only the error is
        # logged, never the request — that holds the photos.
        except anthropic.APITimeoutError:
            call.timed_out()
            logger.error("Business card read timed out after %ss", READ_TIMEOUT_SECONDS)
            raise TransientCardReadError("The card reader took too long — try again.") from None
        except anthropic.APIConnectionError as exc:
            logger.error("Business card read could not connect: %r", exc.__cause__ or exc)
            raise TransientCardReadError("Could not reach the card reader — try again.") from None
        except anthropic.APIStatusError as exc:
            logger.error(
                "Business card read failed: HTTP %s %s, request %s",
                exc.status_code,
                _api_error(exc),
                exc.request_id,
            )
            if isinstance(exc, anthropic.RateLimitError):
                raise TransientCardReadError(
                    "The card reader is busy — try again in a minute."
                ) from None
            if exc.status_code >= 500:
                raise TransientCardReadError(
                    "The card reader is temporarily unavailable — try again later."
                ) from None
            refused = "The card reader refused the request."
            if _about_the_setup(exc):
                raise CardServiceError(refused, summary=_setup_summary(exc)) from None
            raise CardReadError(refused) from None

        _report_usage(call, response, self._model)
        if response.stop_reason == "refusal":
            logger.error("Business card read declined by %s", response.model)
            raise CardReadError("The card reader declined to read these photos.")
        try:
            readings = [
                CardReading.model_validate_json(block.text)
                for block in response.content
                if block.type == "text"
            ]
        except ValidationError:
            # A cut-off answer is not the JSON the schema asks for.
            logger.error("Business card read returned no usable answer")
            raise CardReadError("The card reader gave no usable answer — try again.") from None
        reading = readings[0] if readings else None
        if reading is None:
            logger.error("Business card read stopped with %s", response.stop_reason)
            raise CardReadError("The card reader gave no usable answer — try again.")
        usage = CardReadUsage(
            model=response.model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )
        logger.info(
            "Business card read by %s: %d input, %d output tokens",
            usage.model,
            usage.input_tokens,
            usage.output_tokens,
        )
        return CardRead(reading, usage)


def _priced_as(model: str, asked: str) -> str:
    """The name in AI_PRICES_EUR for `model`. An answer to an alias such as
    "claude-haiku-4-5" names the dated model, and the price is set for the model
    as configured. Another model, such as a fallback, keeps its own name."""
    dated = re.fullmatch(rf"{re.escape(asked)}-\d{{8}}", model)
    return asked if dated and model not in settings.ai_prices_eur else model


def _report_usage(call: AiCall, response: anthropic.types.beta.BetaMessage, asked: str) -> None:
    """Put on `call` what the request used. With `fallbacks`, one request can
    run on several models: `usage` covers the one that answered, and
    `usage.iterations` every attempt, each billed at its own model's price."""
    usage = response.usage
    # Only model attempts: compaction and advisor entries cannot come of this
    # request, which asks for neither.
    attempts: list[
        tuple[str, BetaUsage | BetaMessageIterationUsage | BetaFallbackMessageIterationUsage]
    ] = [
        (str(a.model or asked), a)
        for a in usage.iterations or []
        if isinstance(a, BetaMessageIterationUsage | BetaFallbackMessageIterationUsage)
    ] or [(response.model, usage)]
    total_input = total_cached = total_output = 0
    costs = []
    for model, attempt in attempts:
        # Anthropic's `input_tokens` leaves out what was read from or written to
        # the cache.
        cached = attempt.cache_read_input_tokens or 0
        input_tokens = attempt.input_tokens + cached + (attempt.cache_creation_input_tokens or 0)
        costs.append(cost_of(_priced_as(model, asked), input_tokens, attempt.output_tokens, cached))
        total_input += input_tokens
        total_cached += cached
        total_output += attempt.output_tokens
    details = usage.output_tokens_details
    call.report(
        total_input,
        total_output,
        total_cached,
        details.thinking_tokens if details else None,
        model=response.model,
        cost=None if None in costs else sum((c for c in costs if c is not None), Decimal(0)),
    )


def _about_the_setup(exc: anthropic.APIStatusError) -> bool:
    """Whether a refusal is about the key, the account, the model or what we ask
    of it. Anything else, such as a 400 or 413 over one photo, is about that
    request only."""
    if exc.status_code in (401, 402, 403, 404):
        return True
    if exc.status_code != 400:
        return False
    reason = _api_error(exc).lower()
    if "billing" in reason or "credit balance" in reason:
        return True
    # A fault in a photo is reported against the message that carries it.
    return "messages." not in reason and any(word in reason for word in _SETUP_WORDS)


def _setup_summary(exc: anthropic.APIStatusError) -> str:
    """Why the setup was refused, in words of our own."""
    reason = {
        401: "the API key was refused",
        402: "the account cannot be billed",
        403: "the API key has no permission for this",
        404: "no such model as BUSINESS_CARD_MODEL",
    }.get(exc.status_code)
    if reason is None:
        text = _api_error(exc).lower()
        reason = (
            "the account cannot be billed"
            if "billing" in text or "credit balance" in text
            else "BUSINESS_CARD_MODEL does not take the request"
        )
    return f"The card reader refused the request (HTTP {exc.status_code}): {reason}"


# What a 400 names when BUSINESS_CARD_MODEL does not take the request.
_SETUP_WORDS = ("model", "output_config", "effort", "beta", "fallback")


def _api_error(exc: anthropic.APIStatusError) -> str:
    """Anthropic's own error type and message — "invalid_request_error: Your
    credit balance is too low…". It describes the problem, not the request."""
    body = exc.body
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            return f"{error.get('type')}: {str(error.get('message'))[:300]}"
    return ""


@asynccontextmanager
async def get_card_reader() -> AsyncIterator[CardReader | None]:
    """The configured reader, or None when no API key is set.

    One client per scan: scans are rare, and closing it after the read leaves no
    connections waiting on the garbage collector.
    """
    if not settings.anthropic_api_key:
        yield None
        return
    reader = ClaudeCardReader(settings.anthropic_api_key, settings.business_card_model)
    try:
        yield reader
    finally:
        await reader.aclose()
