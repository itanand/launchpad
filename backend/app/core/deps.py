import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core import scope
from app.core.security import decode_access_token
from app.db import get_db
from app.models import User, UserRole
from app.services import sessions

DbSession = Annotated[Session, Depends(get_db)]

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


def _token_from_request(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(get_settings().session_cookie_name)


def get_optional_user(request: Request, db: DbSession) -> User | None:
    token = _token_from_request(request)
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload or "sub" not in payload or payload.get("typ") != "session" or not payload.get("sid"):
        return None
    try:
        user_id = uuid.UUID(payload["sub"])
    except ValueError:
        return None
    user = db.get(User, user_id)
    if not user or not user.is_active:
        return None
    sess = sessions.active(db, payload["sid"], user.id)
    if sess is None:
        return None
    sessions.touch(db, sess)
    request.state.session = sess
    return user


# Paths a signed-in user can reach while they still have to change their password or set up 2FA.
_SETUP_PATHS = ("/api/auth/me", "/api/auth/logout", "/api/auth/password", "/api/auth/2fa", "/api/auth/sessions",
                "/api/auth/sign-ins")


def pending_setup(user: User) -> str | None:
    """What the user must do before using Launchpad: 'password', '2fa' or nothing."""
    if user.must_change_password:
        return "password"
    if user.role == UserRole.admin and get_settings().require_admin_2fa and not user.totp_enabled:
        return "2fa"
    return None


def get_current_user(
    request: Request, db: DbSession, user: Annotated[User | None, Depends(get_optional_user)]
) -> User:
    if user is None:
        raise _UNAUTHORIZED
    settings = get_settings()
    if user.role == UserRole.admin and not sessions.ip_allowed(sessions.client_ip(request),
                                                               settings.admin_allowed_cidr_list):
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            detail="Admin accounts can't be used from this network (ADMIN_ALLOWED_CIDRS)")
    step = pending_setup(user)
    if step and not request.url.path.startswith(_SETUP_PATHS):
        detail = ("Change your password before continuing" if step == "password"
                  else "Set up two-factor sign-in before continuing (required for admins)")
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=detail, headers={"X-Account-Setup": step})
    if user.role != UserRole.admin:
        scope.set_scope(db, scope.assigned_client_ids(db, user.id))
    return user


OptionalUser = Annotated[User | None, Depends(get_optional_user)]
CurrentUser = Annotated[User, Depends(get_current_user)]


def require_admin(user: CurrentUser) -> User:
    if user.role != UserRole.admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin role required")
    return user


AdminUser = Annotated[User, Depends(require_admin)]
