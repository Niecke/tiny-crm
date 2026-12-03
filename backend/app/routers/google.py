"""Google Contacts sync (#232): connect, disconnect, status and the sync itself.

The sync is app/google_sync.py; these routes are its account-page controls.
Without the Google settings every route but /status answers 503 and names
what is missing, as business-card scanning does without its API key.

Connecting is the usual OAuth dance, with one turn: the API is called with a
bearer token, which a browser navigation cannot carry. So GET /google/connect
answers with the consent URL for the page to go to, and the callback — which
Google reaches by redirecting the browser, without any token — learns whose
account it is from the signed `state` it carries. The state also carries a
nonce that must match a cookie /google/connect set, so only the browser that
asked can finish the dance.
"""

import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_active_user
from app.auth.users import User
from app.config import settings
from app.db import get_session
from app.google_client import GoogleError, PeopleClient, get_people_client
from app.google_sync import (
    STATE_LIFETIME,
    NotConfirmed,
    NotConnected,
    SyncBusy,
    confirm_matching,
    connect,
    disconnect,
    issue_state,
    new_nonce,
    read_state,
    sync_user,
)
from app.models.google import GoogleAccount
from app.schemas.google import GoogleConnect, GoogleStatus, SyncReport

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/google", tags=["google"])

NONCE_COOKIE = "tinycrm_google_connect"


def _configured(client: PeopleClient | None) -> PeopleClient:
    if client is None:
        missing = ", ".join(settings.missing_google_settings())
        raise HTTPException(
            status_code=503,
            detail=f"Google Contacts sync is not set up: {missing} not configured",
        )
    return client


def _status(account: GoogleAccount | None) -> GoogleStatus:
    configured = not settings.missing_google_settings()
    if account is None:
        return GoogleStatus(
            configured=configured, connected=False, label=settings.google_sync_label
        )
    return GoogleStatus(
        configured=configured,
        connected=True,
        email=account.email,
        label=settings.google_sync_label,
        last_synced_at=account.last_synced_at,
        last_error=account.last_error,
        conflict_count=account.conflict_count,
        matching_confirmed=account.matching_confirmed_at is not None,
    )


async def _account(session: AsyncSession, user: User) -> GoogleAccount | None:
    account: GoogleAccount | None = await session.scalar(
        select(GoogleAccount).where(GoogleAccount.user_id == user.id)
    )
    return account


@router.get("/status", response_model=GoogleStatus)
async def google_status(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> GoogleStatus:
    """The connected account and how its last sync went."""
    return _status(await _account(session, user))


@router.get("/connect", response_model=GoogleConnect)
async def google_connect(
    response: Response,
    user: User = Depends(current_active_user),
    client: PeopleClient | None = Depends(get_people_client),
) -> GoogleConnect:
    """The Google consent URL to send the browser to.

    Asks for contacts access offline (a refresh token, for the CronJob), with
    the consent screen every time so a reconnect gets a fresh token too. Sets
    a short-lived cookie the callback checks the state against.
    """
    client = _configured(client)
    nonce = new_nonce()
    response.set_cookie(
        NONCE_COOKIE,
        nonce,
        max_age=int(STATE_LIFETIME.total_seconds()),
        httponly=True,
        secure=True,
        # Lax: Google's redirect back is a top-level GET, which carries it.
        samesite="lax",
    )
    return GoogleConnect(authorization_url=client.authorization_url(issue_state(user, nonce)))


def _back_to_account(outcome: str) -> RedirectResponse:
    assert settings.app_url is not None, "missing_google_settings() checks APP_URL"
    query = urlencode({"google": outcome})
    return RedirectResponse(f"{settings.app_url.rstrip('/')}/account?{query}", status_code=303)


@router.get("/callback", include_in_schema=False)
async def google_callback(
    state: str = Query(default=""),
    code: str | None = Query(default=None),
    error: str | None = Query(default=None),
    nonce: str | None = Cookie(default=None, alias=NONCE_COOKIE),
    session: AsyncSession = Depends(get_session),
    client: PeopleClient | None = Depends(get_people_client),
) -> RedirectResponse:
    """Where Google sends the browser after the consent screen.

    Unauthenticated by nature; the `state` says whose account this is, and a
    missing, expired or forged one stores nothing. Always ends on the account
    page, with ?google=connected or ?google=error.
    """
    client = _configured(client)
    user_id = read_state(state, nonce)
    if user_id is None:
        logger.warning("Google callback with an invalid state or nonce; nothing stored")
        return _done("error")
    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        return _done("error")
    if error or not code:
        # Most often "access_denied": the person said no on the consent screen.
        logger.info("Google consent for user %s ended without a grant: %s", user_id, error)
        return _done("error")
    try:
        await connect(session, user_id, client, code)
    except GoogleError as exc:
        logger.warning("Connecting Google for user %s failed: %s", user_id, exc)
        return _done("error")
    return _done("connected")


def _done(outcome: str) -> RedirectResponse:
    """Back to the account page; the nonce is single-use either way."""
    response = _back_to_account(outcome)
    response.delete_cookie(NONCE_COOKIE, httponly=True, secure=True, samesite="lax")
    return response


@router.delete("/connection", status_code=204)
async def google_disconnect(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
    client: PeopleClient | None = Depends(get_people_client),
) -> Response:
    """Revoke the grant and forget the account. The links between contacts stay,
    so reconnecting the same account does not duplicate anything."""
    if not await disconnect(session, user.id, client):
        raise HTTPException(status_code=404, detail="Google is not connected")
    return Response(status_code=204)


@router.post("/sync", response_model=SyncReport)
async def google_sync(
    dry_run: bool = Query(default=False, description="Report what would happen; write nothing."),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
    client: PeopleClient | None = Depends(get_people_client),
) -> SyncReport:
    """Sync now, or with ?dry_run=true report what a sync would do.

    A real sync is refused (409) until a dry run has been confirmed with
    POST /google/sync/confirm, and while another sync of the same account is
    running.
    """
    client = _configured(client)
    try:
        return await sync_user(session, user.id, client, dry_run=dry_run)
    except NotConnected:
        raise HTTPException(status_code=404, detail="Google is not connected") from None
    except NotConfirmed:
        raise HTTPException(
            status_code=409,
            detail="Run a dry run and confirm it before the first sync",
        ) from None
    except SyncBusy:
        raise HTTPException(
            status_code=409, detail="A sync of these contacts is already running"
        ) from None
    except GoogleError as exc:
        # Recorded as last_error already. 502: the request was fine, Google
        # (or the grant it holds) was not.
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.post("/sync/confirm", response_model=GoogleStatus)
async def google_sync_confirm(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> GoogleStatus:
    """Accept the dry run's matches: from now on syncs write to both sides."""
    account = await confirm_matching(session, user.id)
    if account is None:
        raise HTTPException(status_code=404, detail="Google is not connected")
    return _status(account)
