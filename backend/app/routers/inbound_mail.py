"""The webhook Brevo's inbound parsing posts received mail to (#463).

Its only credential is the bearer token `INBOUND_MAIL_SECRET`; Brevo does not
sign its payloads. What a mail may file is decided in app/inbound_mail.py.
Hidden from the OpenAPI schema: no client of ours calls it.
"""

import contextlib
import hmac
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.body_limit import max_body
from app.config import settings
from app.db import get_session
from app.inbound_mail import BrevoItem, file_mail
from app.integrations import record_failure, record_ok

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/inbound-mail", include_in_schema=False)

# More than the app's default: Brevo discards an event on any 4xx but 429
# (https://developers.brevo.com/docs/retry-mechanism), so a 413 loses the mail.
# A payload carries the body as HTML, text and Markdown; attachments are only
# listed, with a token to download them
# (https://developers.brevo.com/docs/inbound-parse-webhooks).
MAX_WEBHOOK_BODY_BYTES = 10 * 1024 * 1024


def _check_bearer(request: Request) -> None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    secret = settings.inbound_mail_secret or ""
    # Bytes: compare_digest refuses non-ASCII strings.
    matches = hmac.compare_digest(token.encode(), secret.encode())
    if scheme.lower() != "bearer" or not matches:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)


@router.post("/brevo", status_code=status.HTTP_204_NO_CONTENT)
# Its bearer is the webhook secret, not an access token, and `_check_bearer`
# runs before the body is read.
@max_body(MAX_WEBHOOK_BODY_BYTES, needs_token=False)
async def receive_brevo_mail(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Response:
    if settings.missing_inbound_mail_settings():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inbound mail is not configured.",
        )
    # Before the body is parsed: a stranger's JSON is never looked at.
    _check_bearer(request)
    try:
        payload = await request.json()
    except ValueError:
        payload = None
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        logger.warning("Inbound mail request refused: no list of items")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST)

    failed: str | None = None
    handled = False
    for index, item in enumerate(items):
        try:
            mail = BrevoItem.model_validate(item)
        except ValidationError as exc:
            # Field names only: the values are somebody's mail.
            fields = sorted({str(error["loc"][0]) for error in exc.errors() if error["loc"]})
            logger.warning("Inbound mail item %d skipped: malformed %s", index, fields)
            continue
        try:
            await file_mail(session, mail)
            await session.commit()
            handled = True
        except Exception as exc:
            # Only the type: a database error's message quotes its parameters.
            logger.error("Inbound mail item %d not filed: %s", index, type(exc).__name__)
            with contextlib.suppress(Exception):
                await session.rollback()
            failed = type(exc).__name__
    # Only past the token check: anyone on the internet can reach a 401.
    if failed:
        await record_failure("inbound_mail", f"A mail could not be filed ({failed})")
        # 429, not 500: Brevo retries it, but discards the event on any 5xx and
        # on any other 4xx, so a 500 would lose the mail
        # (https://developers.brevo.com/docs/retry-mechanism). Items already
        # filed are recognised on the retry and not filed twice.
        return Response(status_code=status.HTTP_429_TOO_MANY_REQUESTS)
    if handled:
        await record_ok("inbound_mail")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
