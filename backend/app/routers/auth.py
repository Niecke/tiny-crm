import logging
from urllib.parse import urlsplit

from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    Header,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.security import OAuth2PasswordRequestForm
from fastapi_users.router.common import ErrorCode, ErrorModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import mfa
from app.auth.sessions import (
    IssuedTokens,
    close_session,
    close_sessions,
    is_genuine_refresh_token,
    open_session,
    rotate_session,
)
from app.auth.throttle import claim_login_attempt, clear_login
from app.auth.users import UserManager, get_user_manager
from app.config import settings
from app.db import get_session
from app.ratelimit import enforce_login_rate_limit, locked_out
from app.schemas.auth import AccessToken, MfaChallenge, MfaVerifyBody, RefreshTokenBody

# Sign-in, token renewal and sign-out (app/auth/sessions.py has the design).
# Replaces fastapi-users' auth router, whose login hands out one token and whose
# logout cannot revoke anything. Same paths, same login form and errors, so the
# login throttle and the OAuth2 flow in /docs keep working.


# SameSite=Strict keeps the cookie off other sites' requests, but not their
# requests off these routes: a foreign page could post the login form with its
# own credentials and plant its cookie, and the victim's next renewal would
# silently switch accounts. Browsers say where a request comes from, in
# `Sec-Fetch-Site`. Those too old for that (Safari before 16.4) still name the
# other page in `Origin` or `Referer`, whose host must then be the one the
# request was sent to; the scheme is not compared, TLS ends at the ingress. A
# client that sends none of the three (curl) is no browser to be steered.
def refuse_other_origins(
    sec_fetch_site: str | None = Header(default=None, include_in_schema=False),
    origin: str | None = Header(default=None, include_in_schema=False),
    referer: str | None = Header(default=None, include_in_schema=False),
    host: str | None = Header(default=None, include_in_schema=False),
) -> None:
    if sec_fetch_site is not None:
        refused = sec_fetch_site not in ("same-origin", "none")
    else:
        source = origin if origin is not None else referer
        # `Origin: null` (a sandboxed frame) has no host and is refused too.
        refused = source is not None and urlsplit(source).netloc != host
    if refused:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CROSS_ORIGIN_REQUEST")


router = APIRouter(prefix="/auth/jwt", tags=["auth"], dependencies=[Depends(refuse_other_origins)])

logger = logging.getLogger(__name__)

_REFRESH_REJECTED = "REFRESH_TOKEN_INVALID"
_MFA_TOKEN_REJECTED = "MFA_TOKEN_INVALID"
_MFA_CODE_REJECTED = "MFA_CODE_INVALID"

# `__Host-` makes the browser require Secure, Path=/ and no Domain, so a sibling
# subdomain cannot plant one. Path=/ also because the browser calls these routes
# under /api in production and the backend never sees that prefix.
REFRESH_COOKIE = "__Host-tinycrm_refresh"


def _hand_out(response: Response, tokens: IssuedTokens) -> AccessToken:
    """The refresh token into its cookie, the access token into the body."""
    response.set_cookie(
        REFRESH_COOKIE,
        tokens.refresh_token,
        max_age=settings.refresh_token_lifetime_seconds,
        path="/",
        httponly=True,
        secure=True,
        samesite="strict",
    )
    return AccessToken(
        access_token=tokens.access_token, expires_in=settings.access_token_lifetime_seconds
    )


@router.post(
    "/login",
    response_model=AccessToken | MfaChallenge,
    responses={status.HTTP_400_BAD_REQUEST: {"model": ErrorModel}},
    dependencies=[Depends(enforce_login_rate_limit)],
)
async def login(
    request: Request,
    response: Response,
    credentials: OAuth2PasswordRequestForm = Depends(),
    user_manager: UserManager = Depends(get_user_manager),
    db: AsyncSession = Depends(get_session),
) -> AccessToken | MfaChallenge:
    # Refused before the password is looked at: while locked, even the right
    # one gets no answer about itself. Otherwise the attempt is counted as a
    # failure here, up front, so requests arriving together cannot all slip
    # past the lock; a successful login takes it back below.
    retry_after = await claim_login_attempt(credentials.username)
    if retry_after is not None:
        raise locked_out(request, retry_after)

    user = await user_manager.authenticate(credentials)
    # One answer for a wrong password and a deactivated account, as in
    # fastapi-users: the difference would tell a guesser the password was right.
    # The same for a password replaced while this one was being verified; the
    # lock this takes lasts until `open_session` commits.
    if user is None or not await user_manager.lock_verified_password(user):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=ErrorCode.LOGIN_BAD_CREDENTIALS
        )
    # MFA may have been turned on while the password was being verified, and the
    # clean-up that ends the other sessions then ran before this one existed.
    # Read it again under the lock.
    await db.refresh(user, ["mfa_enabled_at", "mfa_secret", "password_changed_at"])
    # With MFA on, the password is only half of it: no session yet, and the
    # attempt stays counted until the code is right too, so a known password
    # does not reset the backoff on code guesses.
    if mfa.is_enabled(user):
        return MfaChallenge(
            mfa_token=mfa.issue_mfa_token(user),
            expires_in=int(mfa.MFA_TOKEN_LIFETIME.total_seconds()),
        )
    tokens = await open_session(db, user.id)
    await clear_login(credentials.username)
    await user_manager.on_after_login(user, request)
    return _hand_out(response, tokens)


# The second step of a login with MFA on (app/auth/mfa.py). Same throttles as
# the password step: a wrong code is a 400 the per-address limit counts, and
# each attempt is charged to the account's backoff before the code is checked.
@router.post(
    "/mfa",
    response_model=AccessToken,
    responses={
        status.HTTP_400_BAD_REQUEST: {"model": ErrorModel},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorModel},
    },
    dependencies=[Depends(enforce_login_rate_limit)],
)
async def verify_mfa(
    request: Request,
    response: Response,
    body: MfaVerifyBody,
    user_manager: UserManager = Depends(get_user_manager),
    db: AsyncSession = Depends(get_session),
) -> AccessToken:
    claims = mfa.read_mfa_token(body.mfa_token)
    user = await user_manager.user_db.get(claims.user_id) if claims else None
    # Expired, forged, or for an MFA setup that has since been replaced or
    # turned off: start over from the password.
    if (
        claims is None
        or user is None
        or not user.is_active
        or not mfa.challenge_matches(user, claims)
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_MFA_TOKEN_REJECTED)

    retry_after = await claim_login_attempt(user.email)
    if retry_after is not None:
        raise locked_out(request, retry_after)
    if not await mfa.claim_code(db, user, body.code):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_MFA_CODE_REJECTED)

    await clear_login(user.email)
    tokens = await open_session(db, user.id)
    await user_manager.on_after_login(user, request)
    return _hand_out(response, tokens)


# Not behind the login throttle: a refresh token cannot be guessed, and a
# neighbour on the same address mistyping a password should not sign the
# operator out.
#
# A refusal leaves the cookie alone: another tab may just have stored a newer one.
@router.post(
    "/refresh",
    response_model=AccessToken,
    responses={status.HTTP_401_UNAUTHORIZED: {"model": ErrorModel}},
)
async def refresh(
    response: Response,
    body: RefreshTokenBody | None = None,
    cookie: str | None = Cookie(default=None, alias=REFRESH_COOKIE, include_in_schema=False),
    user_manager: UserManager = Depends(get_user_manager),
    db: AsyncSession = Depends(get_session),
) -> AccessToken:
    # A token in the body wins, being the only one a session from before the
    # cookie has. But only a genuine one: a tab still running the old frontend
    # stores the missing field as "undefined" and sends that, next to the cookie.
    token = body.refresh_token if body else None
    if token is None or not is_genuine_refresh_token(token):
        token = cookie
    rotated = await rotate_session(db, token) if token else None
    if rotated is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_REFRESH_REJECTED)
    # The sessions table cascades from the user, so the account exists; it may
    # have been deactivated since the login, though.
    user = await user_manager.get(rotated.user_id)
    if not user.is_active:
        await close_sessions(db, user.id)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_REFRESH_REJECTED)
    return _hand_out(response, rotated.tokens)


# Takes the refresh token rather than the access token, so a tab whose access
# token has already expired can still sign out properly. Always 204: signing
# out of a session that is already gone has nothing to report.
@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(enforce_login_rate_limit)],
)
async def logout(
    response: Response,
    body: RefreshTokenBody | None = None,
    cookie: str | None = Cookie(default=None, alias=REFRESH_COOKIE, include_in_schema=False),
    db: AsyncSession = Depends(get_session),
) -> None:
    for token in (body.refresh_token if body else None, cookie):
        if token:
            await close_session(db, token)
    response.delete_cookie(REFRESH_COOKIE, path="/", httponly=True, secure=True, samesite="strict")
