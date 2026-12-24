"""Per-account login backoff and the cooldowns (#134).

The per-address throttle in app/ratelimit.py counts per source address. This one
follows the *account*, so rotating addresses buys an attacker nothing. Its
counters live in app/ratelimit_store.py: in Redis they are shared by every pod
and survive a redeploy. While Redis is unreachable each process counts in its
own memory, and a lock held only in Redis does not apply.

**Keys.** One key per account and purpose, `<kind>:<HMAC of the address>`. A
login for an address that has no account is throttled exactly like one that
does, so a 429 never tells a guesser which accounts exist. Only the HMAC is
stored, never the address — nor the password someone typed into the address
field by mistake.

**Login backoff.** The first LOGIN_BACKOFF_FREE_FAILURES failures cost
nothing. Each one after that locks the account for 2, 4, 8, … seconds, capped
at LOGIN_BACKOFF_MAX_SECONDS. Attempts while locked are refused before the
password is looked at and do not count, so the lock never grows past one step
per expiry. An attempt is counted, and its lock set, *before* its password is
checked (claim_login_attempt), in one atomic step: of any number of requests
arriving together, only as many reach the password check as arriving one
after another would. It is deliberately not a hard lock: that would hand an
attacker a way to keep the operator out for good. Signed-in devices are
unaffected — /auth/jwt/refresh never consults this. A failure more than
LOGIN_BACKOFF_DECAY_SECONDS after the previous one starts counting afresh; a
successful login, a completed password reset and `python -m app.cli unlock`
clear the key.

**Reset-mail cooldown.** One reset mail per account per
PASSWORD_RESET_COOLDOWN_SECONDS. The cooldown is claimed before sending, so a
failed delivery costs one too — a broken mail setup is not retried in a loop.
The caller still answers 202 either way. Only existing accounts reach the
claim, so unknown addresses add no keys.

**Limits.** Logins for invented addresses each add a key, which expires after a
decay window.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.config import settings
from app.db import Base
from app.ratelimit_store import get_store

_LOGIN = "login"
_RESET_MAIL = "reset-mail"


# Unused since #245. Kept for one release, because the previous one still reads
# and writes the table during a rolling update and after a rollback; the next
# release drops the table and this model.
class AuthThrottle(Base):
    __tablename__ = "auth_throttle"

    key: Mapped[str] = mapped_column(String(96), primary_key=True)
    # Failed logins in the current run; unused for the reset-mail cooldown.
    count: Mapped[int] = mapped_column(default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_event_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


def _key(kind: str, email: str) -> str:
    # Case-insensitive like fastapi-users' own lookup, so "Alice@" and "alice@"
    # share one budget. The kind is inside the MAC as well as in front of it,
    # so the two rows of one address are unrelated values.
    address = email.strip().lower()
    message = f"throttle:{kind}:{address}".encode()
    digest = hmac.new(settings.jwt_secret.encode(), message, hashlib.sha256).hexdigest()
    return f"{kind}:{digest}"


async def claim_login_attempt(email: str) -> int | None:
    """Count a login attempt for `email` before its password is checked.

    None: the attempt may go ahead, and has been counted as a failure — a
    successful login takes that back through clear_login(). Otherwise the
    account is locked, nothing was counted, and the result is how many seconds
    remain.
    """
    return await get_store().claim_backoff(_key(_LOGIN, email))


async def clear_login(email: str) -> bool:
    """Forget the failed logins of `email`. True if there were any."""
    return await get_store().clear(_key(_LOGIN, email))


async def claim_reset_mail(email: str) -> bool:
    """Start the reset-mail cooldown of `email`; False if it is still running."""
    wait = await get_store().claim_cooldown(
        _key(_RESET_MAIL, email), settings.password_reset_cooldown_seconds
    )
    return wait is None


async def clear_reset_mail(email: str) -> bool:
    """End the reset-mail cooldown of `email`. True if one was running."""
    return await get_store().clear(_key(_RESET_MAIL, email))


async def release_send_now(kind: str, user_id: UUID) -> None:
    """Give the cooldown back, when nothing was queued after all."""
    await get_store().clear(_key(kind, str(user_id)))


async def claim_send_now(kind: str, user_id: UUID) -> int | None:
    """Start the "Send now" cooldown of `user_id` for `kind`; None when claimed.

    When it is still running, the seconds left.
    """
    return await get_store().claim_cooldown(
        _key(kind, str(user_id)), settings.send_now_cooldown_seconds
    )
