"""Signed-in sessions (Phase 17): one row per browser or API client, so users and admins can see where an account is
signed in and sign it out everywhere."""

import ipaddress
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import Request, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import create_access_token
from app.models import User, UserSession
from app.models.base import utcnow

# last_seen_at is written at most this often, so ordinary requests don't all write to the database.
_TOUCH_EVERY = timedelta(minutes=1)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def client_ip(request: Request | None) -> str | None:
    # uvicorn resolves X-Forwarded-For from trusted proxies (FORWARDED_ALLOW_IPS), so this is the real client.
    return request.client.host if request and request.client else None


def start(db: Session, user: User, request: Request | None, *, method: str, mfa: bool) -> tuple[UserSession, str]:
    settings = get_settings()
    now = utcnow()
    sess = UserSession(
        id=uuid.uuid4(), user_id=user.id, created_at=now, last_seen_at=now,
        expires_at=now + timedelta(minutes=settings.access_token_expire_minutes),
        auth_method=method, mfa=mfa, ip_address=client_ip(request),
        user_agent=(request.headers.get("user-agent") or "")[:512] if request else None,
    )
    db.add(sess)
    token = create_access_token(str(user.id), user.role.value, sid=str(sess.id))
    return sess, token


def set_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        settings.session_cookie_name, token, max_age=settings.access_token_expire_minutes * 60,
        httponly=True, secure=settings.cookie_secure, samesite="lax", path="/",
    )


def active(db: Session, sid: str, user_id) -> UserSession | None:
    try:
        sess = db.get(UserSession, uuid.UUID(sid))
    except (ValueError, TypeError):
        return None
    if sess is None or sess.user_id != user_id or sess.revoked_at is not None:
        return None
    if _aware(sess.expires_at) <= utcnow():
        return None
    return sess


def touch(db: Session, sess: UserSession) -> None:
    now = utcnow()
    if now - _aware(sess.last_seen_at) >= _TOUCH_EVERY:
        sess.last_seen_at = now
        db.commit()


def revoke(db: Session, sess: UserSession, reason: str) -> None:
    if sess.revoked_at is None:
        sess.revoked_at, sess.revoked_reason = utcnow(), reason


def revoke_all(db: Session, user_id, reason: str, keep: uuid.UUID | None = None) -> int:
    """Sign a user out everywhere (except `keep`, usually the current session). Returns how many were signed out."""
    q = update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
    if keep is not None:
        q = q.where(UserSession.id != keep)
    result = db.execute(q.values(revoked_at=utcnow(), revoked_reason=reason).execution_options(synchronize_session=False))
    return result.rowcount or 0


def list_for(db: Session, user_id) -> list[UserSession]:
    now = utcnow()
    rows = db.scalars(select(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
                      .order_by(UserSession.last_seen_at.desc())).all()
    return [s for s in rows if _aware(s.expires_at) > now]


def ip_allowed(ip: str | None, cidrs: list[str]) -> bool:
    """Whether an admin may use Launchpad from this IP (ADMIN_ALLOWED_CIDRS). No list = anywhere."""
    if not cidrs:
        return True
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for c in cidrs:
        try:
            if addr in ipaddress.ip_network(c, strict=False):
                return True
        except ValueError:
            continue
    return False
