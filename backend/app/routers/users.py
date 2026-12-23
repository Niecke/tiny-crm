from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from procrastinate.exceptions import ProcrastinateException
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_active_user, mfa
from app.auth.hashing import hash_password, verify_password
from app.auth.sessions import close_sessions
from app.auth.throttle import claim_login_attempt, claim_send_now, clear_login, release_send_now
from app.auth.users import User, UserManager, current_session_id, get_user_manager
from app.config import settings
from app.db import get_session
from app.export import build_export, iter_file
from app.jobs.briefing import enqueue_now
from app.mail import MailSender, get_mail_sender
from app.ratelimit import enforce_login_rate_limit, locked_out
from app.schemas.user import (
    MfaCode,
    MfaDisable,
    MfaPassword,
    MfaRecoveryCodes,
    MfaSetup,
    PasswordChange,
    SendNowRead,
    UserPreferences,
    UserRead,
)

# The account's own endpoints. Deliberately no PATCH /users/me: nothing about an
# account is editable except the password, and that needs the old one — and
# two-factor sign-in, which needs the password or a code to change. Display
# preferences (#462) have their own PUT /users/me/preferences with a schema
# that holds nothing else, so they cannot reopen that door.
router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserRead)
async def read_me(user: User = Depends(current_active_user)) -> User:
    return user


@router.put("/me/preferences", response_model=UserRead)
async def update_preferences(
    body: UserPreferences,
    user: User = Depends(current_active_user),
    user_manager: UserManager = Depends(get_user_manager),
) -> User:
    """Store the account's display preferences; every device signed in gets them.

    Not a credential: no password, no rate limit, and every session stays open.
    """
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return user
    return await user_manager.user_db.update(user, changes)


async def _send_now(
    kind: str,
    digest: bool,
    user: User,
    user_manager: UserManager,
    mail_sender: MailSender | None,
) -> SendNowRead:
    needs_mail = digest or user.briefing_channel in ("email", "both")
    if needs_mail and mail_sender is None:
        raise _conflict("MAIL_NOT_CONFIGURED: " + ", ".join(settings.missing_mail_settings()))
    # Slack's webhook lives in the worker's environment, not the API's: the
    # worker job reports a missing one, and it shows on the System page.
    # Charged before queueing, so a double click cannot reach Brevo or Slack twice.
    wait = await claim_send_now(kind, user.id)
    if wait is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="SEND_NOW_TOO_SOON",
            headers={"Retry-After": str(wait)},
        )
    try:
        return SendNowRead(queued=await enqueue_now(user, digest=digest))
    except ProcrastinateException:
        # Nothing was queued, so the click does not count.
        await release_send_now(kind, user.id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="QUEUE_UNAVAILABLE"
        ) from None


@router.post("/me/briefing/send", response_model=SendNowRead, status_code=status.HTTP_202_ACCEPTED)
async def send_briefing_now(
    user: User = Depends(current_active_user),
    user_manager: UserManager = Depends(get_user_manager),
    mail_sender: MailSender | None = Depends(get_mail_sender),
) -> SendNowRead:
    """Queue today's briefing for the account's own channel(s) now (#550).

    The worker sends it, as it sends the scheduled one, so a failure is a
    failed job on the System page. Works whether or not the schedule or the
    briefing is switched on. At most one a minute.
    """
    return await _send_now("send-briefing", False, user, user_manager, mail_sender)


@router.post("/me/digest/send", response_model=SendNowRead, status_code=status.HTTP_202_ACCEPTED)
async def send_digest_now(
    user: User = Depends(current_active_user),
    user_manager: UserManager = Depends(get_user_manager),
    mail_sender: MailSender | None = Depends(get_mail_sender),
) -> SendNowRead:
    """Queue the weekly outreach digest for the account's own mailbox now. As
    `send_briefing_now`."""
    return await _send_now("send-digest", True, user, user_manager, mail_sender)


@router.get(
    "/me/export",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
            "description": "Everything the account has stored, as a ZIP.",
        }
    },
)
async def export_my_data(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_active_user),
) -> StreamingResponse:
    """Download all of your data: every record, archived ones included, its
    change history, and the current file of every document (#143).

    No credentials or sessions are included; app/export.py lists what is left
    out and why.
    """
    archive = await build_export(session, user)
    filename = f"tinycrm-export-{datetime.now(UTC).date().isoformat()}.zip"
    return StreamingResponse(
        iter_file(archive),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/me/password",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(enforce_login_rate_limit)],
)
async def change_password(
    request: Request,
    body: PasswordChange,
    user: User = Depends(current_active_user),
    session_id: UUID = Depends(current_session_id),
    user_manager: UserManager = Depends(get_user_manager),
) -> None:
    """Change the password and sign out every other session.

    This one stays signed in: the caller just proved they know the password.
    Every other device has to sign in again with the new one — which is the
    point when the reason for the change is a lost laptop.
    """
    await _claim_guess(request, user_manager, user)
    await user_manager.release_connection()
    verified, _ = await verify_password(
        user_manager.password_helper, body.old_password, user.hashed_password
    )
    if not verified:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="INVALID_OLD_PASSWORD")
    await clear_login(user.email)

    await user_manager.validate_password(body.new_password, user)
    new_hash = await hash_password(user_manager.password_helper, body.new_password)
    # A reset while this waited must not be overwritten.
    if not await user_manager.lock_verified_password(user):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="INVALID_OLD_PASSWORD")
    await user_manager.user_db.update(
        user,
        {"hashed_password": new_hash, "password_changed_at": datetime.now(UTC)},
    )
    await close_sessions(user_manager.db, user.id, keep=session_id)


async def _check_password(user_manager: UserManager, user: User, password: str) -> None:
    await user_manager.release_connection()
    verified, _ = await verify_password(
        user_manager.password_helper, password, user.hashed_password
    )
    # The lock holds for the caller's write: a reset cannot slip in before it.
    if not verified or not await user_manager.lock_verified_password(user):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="PASSWORD_INCORRECT")


async def _claim_guess(request: Request, user_manager: UserManager, user: User) -> None:
    """Charge a password or code check to the account's login backoff.

    The same budget as signing in (app/auth/throttle.py): a stolen session
    cannot guess here faster than at the login form. A success clears it.
    """
    retry_after = await claim_login_attempt(user.email)
    if retry_after is not None:
        raise locked_out(request, retry_after)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


# Two-factor sign-in (app/auth/mfa.py has the design). Setup needs no password:
# a pending secret changes nothing. Confirm needs it, so a stolen session cannot
# turn MFA on with its own authenticator and lock the owner out. Turning it on
# or off ends every other session, as a password change does.


@router.post("/me/mfa/setup", response_model=MfaSetup)
async def start_mfa_setup(
    user: User = Depends(current_active_user),
    user_manager: UserManager = Depends(get_user_manager),
) -> MfaSetup:
    """Store a new pending secret, replacing any earlier unconfirmed one."""
    if mfa.is_enabled(user):
        raise _conflict("MFA_ALREADY_ENABLED")
    secret = mfa.new_secret()
    if not await mfa.begin_setup(user_manager.db, user.id, mfa.seal(secret)):
        raise _conflict("MFA_ALREADY_ENABLED")
    return MfaSetup(secret=secret, otpauth_uri=mfa.provisioning_uri(user.email, secret))


@router.post(
    "/me/mfa/confirm",
    response_model=MfaRecoveryCodes,
    dependencies=[Depends(enforce_login_rate_limit)],
)
async def confirm_mfa_setup(
    request: Request,
    body: MfaCode,
    user: User = Depends(current_active_user),
    session_id: UUID = Depends(current_session_id),
    user_manager: UserManager = Depends(get_user_manager),
) -> MfaRecoveryCodes:
    """Turn MFA on with the password and the first code from the authenticator."""
    if mfa.is_enabled(user):
        raise _conflict("MFA_ALREADY_ENABLED")
    secret = mfa.unseal(user.mfa_secret) if user.mfa_secret else None
    if secret is None:
        raise _conflict("MFA_SETUP_NOT_STARTED")
    await _claim_guess(request, user_manager, user)
    await _check_password(user_manager, user, body.password)
    step = mfa.matching_step(secret, body.code)
    if step is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="MFA_CODE_INVALID")
    await clear_login(user.email)
    codes = await mfa.enable(user_manager.db, user, step)
    if codes is None:
        # Another setup replaced the secret this code was checked against.
        raise _conflict("MFA_SETUP_CHANGED")
    await close_sessions(user_manager.db, user.id, keep=session_id)
    return MfaRecoveryCodes(recovery_codes=codes)


@router.post(
    "/me/mfa/recovery-codes",
    response_model=MfaRecoveryCodes,
    dependencies=[Depends(enforce_login_rate_limit)],
)
async def replace_recovery_codes(
    request: Request,
    body: MfaPassword,
    user: User = Depends(current_active_user),
    user_manager: UserManager = Depends(get_user_manager),
) -> MfaRecoveryCodes:
    """A fresh set of recovery codes; the old set stops working."""
    if not mfa.is_enabled(user):
        raise _conflict("MFA_NOT_ENABLED")
    await _claim_guess(request, user_manager, user)
    await _check_password(user_manager, user, body.password)
    await clear_login(user.email)
    codes = await mfa.replace_recovery_codes(user_manager.db, user.id)
    return MfaRecoveryCodes(recovery_codes=codes)


@router.post(
    "/me/mfa/disable",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(enforce_login_rate_limit)],
)
async def disable_mfa(
    request: Request,
    body: MfaDisable,
    user: User = Depends(current_active_user),
    session_id: UUID = Depends(current_session_id),
    user_manager: UserManager = Depends(get_user_manager),
) -> None:
    """Turn MFA off. Needs both factors: a stolen session alone cannot."""
    if not mfa.is_enabled(user):
        raise _conflict("MFA_NOT_ENABLED")
    await _claim_guess(request, user_manager, user)
    await _check_password(user_manager, user, body.password)
    if not await mfa.claim_code(user_manager.db, user, body.code):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="MFA_CODE_INVALID")
    await clear_login(user.email)
    await mfa.disable(user_manager.db, user.id)
    await close_sessions(user_manager.db, user.id, keep=session_id)
