import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.enums import UserRole


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str
    role: UserRole
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime
    must_change_password: bool = False
    totp_enabled: bool = False
    client_id: uuid.UUID | None = None  # Phase 21: client portal users belong to one client


class MeOut(UserOut):
    # What the user must do before using Launchpad: "password", "2fa" or None.
    setup_required: str | None = None
    two_factor_required: bool = False
    client_ids: list[uuid.UUID] | None = None  # assigned clients (engineers); None = all (admins)
    # Phase 21: the client of a client portal user.
    client_name: str | None = None
    session_ip: str | None = None
    # Phase 20A: the corner badge.
    session_place: str | None = None
    session_geo: dict | None = None
    previous_sign_in: dict | None = None  # {at, ip, place, method}


class LoginResponse(BaseModel):
    user: UserOut | None = None
    # Returned for API/CLI clients; the browser uses the httpOnly cookie instead.
    access_token: str | None = None
    token_type: str = "bearer"
    # Two-factor step: the password was right, now send a code with this token to /auth/login/2fa.
    mfa_required: bool = False
    mfa_token: str | None = None


class SecondFactorRequest(BaseModel):
    mfa_token: str | None = Field(default=None, max_length=2048)  # or the httpOnly cookie after Google sign-in
    code: str = Field(min_length=6, max_length=32)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class TotpSetupOut(BaseModel):
    secret: str
    otpauth_uri: str
    qr_svg: str


class TotpCode(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class TotpDisable(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    code: str = Field(min_length=6, max_length=32)


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    auth_method: str
    mfa: bool
    ip_address: str | None
    user_agent: str | None
    current: bool = False


class RevokeAll(BaseModel):
    include_current: bool = False


class ClientAccessIn(BaseModel):
    client_ids: list[uuid.UUID] = Field(default_factory=list, max_length=2000)


class ClientAccessOut(BaseModel):
    user_id: uuid.UUID
    all_clients: bool  # admins see every client
    client_ids: list[uuid.UUID]


class UserCreate(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=12, max_length=256)
    role: UserRole = UserRole.engineer
    # Phase 21: required for client_admin / client_viewer, not allowed for staff.
    client_id: uuid.UUID | None = None


class UserUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=255)
    role: UserRole | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=12, max_length=256)
    # Ask the user to choose a new password at their next sign-in (always set when an admin sets a password).
    must_change_password: bool | None = None
