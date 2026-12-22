from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi_users import schemas as fu_schemas
from pydantic import BaseModel, Field, field_validator

# One rule for every way a password gets set: the change endpoint enforces it in
# its schema, UserManager.validate_password for password reset and the CLI.
MIN_PASSWORD_LENGTH = 8

# The client's look (#462): today's design, or the new one with its dark variant.
UiTheme = Literal["classic", "new"]

# Where the weekday briefing goes (#550). The Monday digest is mail only.
BriefingChannel = Literal["email", "slack", "both"]


class UserRead(fu_schemas.BaseUser[UUID]):
    name: str | None = None
    password_changed_at: datetime | None = None
    # When two-factor sign-in was turned on; None while it is off.
    mfa_enabled_at: datetime | None = None
    ui_theme: UiTheme = "classic"
    briefing_channel: BriefingChannel = "email"
    briefing_enabled: bool = True
    weekly_digest_enabled: bool = True


class UserCreate(fu_schemas.BaseUserCreate):
    """Only the CLI creates accounts (app/cli.py); there is no register route."""

    name: str | None = None


class PasswordChange(BaseModel):
    old_password: str = Field(min_length=1)
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH)


class UserPreferences(BaseModel):
    """What PUT /users/me/preferences may change: display settings, no credentials."""

    # Every field is optional: send what changes, leave out what does not.
    ui_theme: UiTheme | None = None
    briefing_channel: BriefingChannel | None = None
    briefing_enabled: bool | None = None
    weekly_digest_enabled: bool | None = None

    @field_validator("ui_theme", "briefing_channel", "briefing_enabled", "weekly_digest_enabled")
    @classmethod
    def _not_null(cls, v: object) -> object:
        # The columns are NOT NULL: leave a field out to keep it, but an
        # explicit null would only fail at commit as a 500.
        if v is None:
            raise ValueError("cannot be null.")
        return v


class SendNowRead(BaseModel):
    """What POST /users/me/briefing/send and /digest/send queued."""

    # The names of the jobs on the System page, one per channel.
    queued: list[str]


class MfaSetup(BaseModel):
    """A pending secret: shown as a QR code, confirmed with its first code."""

    secret: str
    otpauth_uri: str


class MfaCode(BaseModel):
    """The body that turns MFA on."""

    password: str = Field(min_length=1)
    code: str = Field(min_length=1, max_length=64)


class MfaPassword(BaseModel):
    password: str = Field(min_length=1)


class MfaDisable(BaseModel):
    password: str = Field(min_length=1)
    # A code from the authenticator, or a recovery code.
    code: str = Field(min_length=1, max_length=64)


class MfaRecoveryCodes(BaseModel):
    """Shown once. Only their hashes are kept."""

    recovery_codes: list[str]
