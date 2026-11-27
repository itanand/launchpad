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
from app.services import geoip

# last_seen_at is written at most this often, so ordinary requests don't all write to the database.
_TOUCH_EVERY = timedelta(minutes=1)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def client_ip(request: Request | None) -> str | None:
    # uvicorn resolves X-Forwarded-For from trusted proxies (FORWARDED_ALLOW_IPS), so this is the real client.
    return request.client.host if request and request.client else None


def _network(ip: str | None) -> str | None:
    """The /24 (IPv4) or /48 (IPv6) an address is in: a home or office line keeps it while the last digits change."""
    try:
        addr = ipaddress.ip_address(ip or "")
    except ValueError:
        return None
    return str(ipaddress.ip_network(f"{addr}/{24 if addr.version == 4 else 48}", strict=False))


def is_new_location(db: Session, user_id, ip: str | None, geo: dict | None) -> bool:
    """Phase 20A: a sign-in from a country the user hasn't signed in from before (or, while the GeoIP files are
    missing, from a network they haven't used). The first sign-in, and private addresses, are never new."""
    if not geoip.is_public(ip):
        return False
    prior = db.execute(select(UserSession.ip_address, UserSession.geo).where(UserSession.user_id == user_id)
                       .order_by(UserSession.created_at.desc()).limit(500)).all()
    if not prior:
        return False
    country = (geo or {}).get("country_code")
    known = {(g or {}).get("country_code") for _, g in prior} - {None}
    if country and known:
        return country not in known
    return _network(ip) not in {_network(p) for p, _ in prior}


def start(db: Session, user: User, request: Request | None, *, method: str, mfa: bool) -> tuple[UserSession, str]:
    settings = get_settings()
    now = utcnow()
    ip = client_ip(request)
    geo = geoip.lookup(ip)
    new_place = is_new_location(db, user.id, ip, geo)
    sess = UserSession(
        id=uuid.uuid4(), user_id=user.id, created_at=now, last_seen_at=now,
        expires_at=now + timedelta(minutes=settings.access_token_expire_minutes),
        auth_method=method, mfa=mfa, ip_address=ip,
        user_agent=(request.headers.get("user-agent") or "")[:512] if request else None,
        geo=geo, new_location=new_place,
    )
    db.add(sess)
    if new_place:
        _flag_new_location(db, user, sess, request)
    token = create_access_token(str(user.id), user.role.value, sid=str(sess.id))
    return sess, token


def _flag_new_location(db: Session, user: User, sess: UserSession, request: Request | None) -> None:
    """Audit the new place and email the user (and every admin, for an admin account). Never fails the sign-in."""
    from app.services import audit  # noqa: PLC0415
    from app.services.audit import AuditAction  # noqa: PLC0415

    where = geoip.place(sess.geo) or "an unknown place"
    audit.record(db, AuditAction.LOGIN_NEW_LOCATION, actor=user, target_type="session", target_id=str(sess.id),
                 details={"place": where, "geo": sess.geo or {}, "method": sess.auth_method}, request=request)
    to = [user.email]
    if user.role.value == "admin":
        to += [e for e in db.scalars(select(User.email).where(User.role == user.role, User.is_active.is_(True)))
               if e != user.email]
    try:
        from app.workers import tasks  # noqa: PLC0415

        tasks.enqueue_new_location_email(to, user.email, where, sess.ip_address or "", sess.created_at.isoformat(),
                                         sess.user_agent or "")
    except Exception:  # noqa: BLE001 - no queue means no email, never a failed sign-in
        pass


def sign_ins(db: Session, user_id, limit: int = 20) -> list[UserSession]:
    """The user's most recent sign-ins (active or not), newest first."""
    return list(db.scalars(select(UserSession).where(UserSession.user_id == user_id)
                           .order_by(UserSession.created_at.desc()).limit(limit)))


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
