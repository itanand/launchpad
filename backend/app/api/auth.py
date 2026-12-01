"""Sign-in, sessions, password change, two-factor sign-in and Google Workspace sign-in (Phase 17, D31)."""

import uuid
from datetime import UTC, timedelta
from urllib.parse import quote

import segno
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select

from app.core import scope
from app.core.config import get_settings
from app.core.deps import CurrentUser, DbSession, OptionalUser, pending_setup, two_factor_required
from app.core.security import (
    create_purpose_token,
    decode_purpose_token,
    dummy_verify,
    hash_password,
    verify_password,
)
from app.models import User, UserRole
from app.models.base import utcnow
from app.schemas.user import (
    LoginRequest,
    LoginResponse,
    MeOut,
    PasswordChange,
    RecoveryCodesOut,
    RevokeAll,
    SecondFactorRequest,
    SessionOut,
    TotpCode,
    TotpDisable,
    TotpSetupOut,
    UserOut,
)
from app.services import audit, geoip, sessions, sso, totp
from app.services.audit import AuditAction

router = APIRouter(prefix="/auth", tags=["auth"])

MFA_PURPOSE = "mfa"
MFA_MINUTES = 5
MFA_COOKIE = "launchpad_mfa"
SSO_PURPOSE = "sso"
SSO_COOKIE = "launchpad_sso"


def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


def _find_user(db, email: str) -> User | None:
    return db.scalar(select(User).where(func.lower(User.email) == email.lower()))


def _network_ok(db, user: User, request: Request, method: str) -> bool:
    if user.role != UserRole.admin:
        return True
    if sessions.ip_allowed(sessions.client_ip(request), get_settings().admin_allowed_cidr_list):
        return True
    audit.record(db, AuditAction.LOGIN_BLOCKED_NETWORK, actor=user, details={"method": method}, request=request)
    db.commit()
    return False


def _finish(db, user: User, request: Request, response: Response, method: str, mfa: bool) -> LoginResponse:
    user.last_login_at = utcnow()
    sess, token = sessions.start(db, user, request, method=method, mfa=mfa)
    audit.record(db, AuditAction.LOGIN_SUCCESS, actor=user, request=request,
                 details={"method": method, "mfa": mfa, "place": geoip.place(sess.geo), "new_location": sess.new_location})
    db.commit()
    sessions.set_cookie(response, token)
    response.delete_cookie(MFA_COOKIE, path="/api/auth")
    return LoginResponse(user=UserOut.model_validate(user), access_token=token)


def _mfa_token(user: User, method: str) -> str:
    return create_purpose_token(str(user.id), MFA_PURPOSE, MFA_MINUTES, method=method)


@router.get("/providers")
def providers():
    """Which sign-in options the login page shows."""
    settings = get_settings()
    return {"google": settings.google_sso_enabled and bool(settings.launchpad_public_url),
            "password": True}


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest, request: Request, response: Response, db: DbSession):
    email = body.email.lower()
    user = _find_user(db, email)

    if user is None:
        dummy_verify()
        ok = False
    else:
        ok = verify_password(body.password, user.hashed_password) and user.is_active

    if not ok:
        audit.record(
            db,
            AuditAction.LOGIN_FAILED,
            actor=user,
            actor_email=email,
            details={"reason": "inactive" if user and not user.is_active else "bad_credentials"},
            request=request,
        )
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    if not _network_ok(db, user, request, "password"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Admin accounts can't sign in from this network")

    if user.totp_enabled:
        return LoginResponse(mfa_required=True, mfa_token=_mfa_token(user, "password"))
    return _finish(db, user, request, response, "password", mfa=False)


def check_second_factor(db, user: User, code: str, request: Request) -> bool:
    """Check a TOTP or recovery code, with lockout after too many wrong codes. Commits."""
    settings = get_settings()
    now = utcnow()
    if user.mfa_locked_until and _aware(user.mfa_locked_until) > now:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="Too many wrong codes. Try again in a few minutes.")
    if not user.totp_enabled or not user.totp_secret_enc:
        return False

    ok = False
    if totp.looks_like_recovery_code(code):
        hashed = totp.hash_recovery_code(code)
        remaining = list(user.recovery_code_hashes or [])
        if hashed in remaining:
            remaining.remove(hashed)
            user.recovery_code_hashes = remaining
            audit.record(db, AuditAction.RECOVERY_CODE_USED, actor=user, details={"remaining": len(remaining)},
                         request=request)
            ok = True
    else:
        step = totp.match_step(totp.decrypt_secret(user.totp_secret_enc), code, last_step=user.totp_last_step)
        if step is not None:
            user.totp_last_step = step
            ok = True

    if ok:
        user.mfa_failed_count, user.mfa_locked_until = 0, None
    else:
        user.mfa_failed_count = (user.mfa_failed_count or 0) + 1
        audit.record(db, AuditAction.LOGIN_2FA_FAILED, actor=user, details={"attempt": user.mfa_failed_count},
                     request=request)
        if user.mfa_failed_count >= settings.mfa_max_attempts:
            user.mfa_failed_count = 0
            user.mfa_locked_until = now + timedelta(minutes=settings.mfa_lockout_minutes)
            audit.record(db, AuditAction.LOGIN_2FA_LOCKED, actor=user,
                         details={"minutes": settings.mfa_lockout_minutes}, request=request)
    db.commit()
    return ok


@router.post("/login/2fa", response_model=LoginResponse)
def login_second_factor(body: SecondFactorRequest, request: Request, response: Response, db: DbSession):
    token = body.mfa_token or request.cookies.get(MFA_COOKIE)
    payload = decode_purpose_token(token, MFA_PURPOSE) if token else None
    if not payload:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="This sign-in has expired. Sign in again.")
    try:
        user = db.get(User, uuid.UUID(payload["sub"]))
    except (ValueError, KeyError):
        user = None
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="This sign-in has expired. Sign in again.")
    if not check_second_factor(db, user, body.code, request):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="That code isn't right. Try the current code.")
    if not _network_ok(db, user, request, payload.get("method", "password")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Admin accounts can't sign in from this network")
    return _finish(db, user, request, response, payload.get("method", "password"), mfa=True)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(user: OptionalUser, request: Request, response: Response, db: DbSession):
    if user is not None:
        sess = getattr(request.state, "session", None)
        if sess is not None:
            sessions.revoke(db, sess, "logout")
        audit.record(db, AuditAction.LOGOUT, actor=user, request=request)
        db.commit()
    response.delete_cookie(get_settings().session_cookie_name, path="/")


@router.get("/me", response_model=MeOut)
def me(user: CurrentUser, request: Request, db: DbSession):
    out = MeOut.model_validate(user)
    out.setup_required = pending_setup(user)
    out.two_factor_required = two_factor_required(user)
    out.client_ids = (None if user.role == UserRole.admin else [user.client_id] if user.is_client_user
                      else scope.assigned_client_ids(db, user.id))
    if user.client_id:
        from app.models import Client  # noqa: PLC0415

        c = db.get(Client, user.client_id, execution_options={"skip_client_scope": True})
        out.client_name = c.name if c else None
    sess = getattr(request.state, "session", None)
    out.session_ip = sess.ip_address if sess is not None else sessions.client_ip(request)
    geo = sess.geo if sess is not None else geoip.lookup(out.session_ip)
    out.session_geo, out.session_place = geo, geoip.place(geo)
    prev = next((s for s in sessions.sign_ins(db, user.id, 5) if sess is None or s.id != sess.id), None)
    if prev is not None:
        out.previous_sign_in = {"at": prev.created_at.isoformat(), "ip": prev.ip_address, "place": geoip.place(prev.geo),
                                "method": prev.auth_method}
    return out


@router.get("/sign-ins")
def my_sign_ins(user: CurrentUser, request: Request, db: DbSession, limit: int = Query(20, ge=1, le=100)):
    """Phase 20A: the user's recent sign-ins with where they came from (for the corner badge)."""
    current = getattr(request.state, "session", None)
    return {"attribution": geoip.ATTRIBUTION,
            "sign_ins": [sign_in_out(s, current.id if current else None) for s in sessions.sign_ins(db, user.id, limit)]}


def sign_in_out(s, current_id=None) -> dict:
    now = utcnow()
    exp = s.expires_at if s.expires_at.tzinfo else s.expires_at.replace(tzinfo=UTC)
    return {"id": str(s.id), "at": s.created_at.isoformat(), "last_seen_at": s.last_seen_at.isoformat(), "ip": s.ip_address,
            "place": geoip.place(s.geo), "geo": s.geo, "method": s.auth_method, "mfa": s.mfa, "new_location": s.new_location,
            "active": s.revoked_at is None and exp > now, "current": s.id == current_id, "user_agent": s.user_agent}


# --- password ---------------------------------------------------------------------------------------------------

@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(body: PasswordChange, user: CurrentUser, request: Request, db: DbSession):
    if not verify_password(body.current_password, user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Your current password isn't right")
    if verify_password(body.new_password, user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Choose a password different from the current one")
    if body.new_password.strip().lower() == user.email.lower():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Don't use your email address as the password")
    user.hashed_password = hash_password(body.new_password)
    user.must_change_password = False
    user.password_changed_at = utcnow()
    sess = getattr(request.state, "session", None)
    signed_out = sessions.revoke_all(db, user.id, "password_changed", keep=sess.id if sess else None)
    audit.record(db, AuditAction.PASSWORD_CHANGED, actor=user, target_type="user", target_id=str(user.id),
                 details={"other_sessions_signed_out": signed_out}, request=request)
    db.commit()


# --- two-factor sign-in -----------------------------------------------------------------------------------------

def _qr_svg(uri: str) -> str:
    return segno.make(uri, error="m").svg_inline(scale=5, border=2, dark="#0f172a", light="#ffffff")


@router.post("/2fa/setup", response_model=TotpSetupOut)
def totp_setup(user: CurrentUser, db: DbSession):
    """Start (or restart) setup: a new pending secret, shown once as a QR code. Active only after /2fa/enable."""
    if user.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Two-factor sign-in is already on")
    secret = totp.new_secret()
    user.totp_secret_enc = totp.encrypt_secret(secret)
    user.totp_last_step = None
    db.commit()
    uri = totp.provisioning_uri(secret, user.email)
    return TotpSetupOut(secret=secret, otpauth_uri=uri, qr_svg=_qr_svg(uri))


def _new_recovery_codes(user: User) -> list[str]:
    codes = totp.new_recovery_codes()
    user.recovery_code_hashes = [totp.hash_recovery_code(c) for c in codes]
    return codes


@router.post("/2fa/enable", response_model=RecoveryCodesOut)
def totp_enable(body: TotpCode, user: CurrentUser, request: Request, db: DbSession):
    if user.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Two-factor sign-in is already on")
    if not user.totp_secret_enc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Start the setup first")
    step = totp.match_step(totp.decrypt_secret(user.totp_secret_enc), body.code)
    if step is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail="That code isn't right. Check the phone's clock and try the current code.")
    user.totp_enabled_at, user.totp_last_step = utcnow(), step
    user.mfa_failed_count, user.mfa_locked_until = 0, None
    codes = _new_recovery_codes(user)
    sess = getattr(request.state, "session", None)
    if sess is not None:
        sess.mfa = True
    audit.record(db, AuditAction.TWO_FACTOR_ENABLED, actor=user, target_type="user", target_id=str(user.id),
                 request=request)
    db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


@router.post("/2fa/disable", status_code=status.HTTP_204_NO_CONTENT)
def totp_disable(body: TotpDisable, user: CurrentUser, request: Request, db: DbSession):
    if not user.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Two-factor sign-in is off")
    if two_factor_required(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Your account must keep two-factor sign-in on")
    if not verify_password(body.password, user.hashed_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Your password isn't right")
    if not check_second_factor(db, user, body.code, request):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="That code isn't right")
    user.totp_secret_enc = user.totp_enabled_at = user.totp_last_step = user.recovery_code_hashes = None
    audit.record(db, AuditAction.TWO_FACTOR_DISABLED, actor=user, target_type="user", target_id=str(user.id),
                 request=request)
    db.commit()


@router.post("/2fa/recovery-codes", response_model=RecoveryCodesOut)
def regenerate_recovery_codes(body: TotpCode, user: CurrentUser, request: Request, db: DbSession):
    """New recovery codes (the old ones stop working). Needs a current authenticator code."""
    if not user.totp_enabled:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Two-factor sign-in is off")
    if totp.looks_like_recovery_code(body.code) or not check_second_factor(db, user, body.code, request):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Enter the current code from your authenticator app")
    codes = _new_recovery_codes(user)
    audit.record(db, AuditAction.RECOVERY_CODES_REGENERATED, actor=user, target_type="user", target_id=str(user.id),
                 request=request)
    db.commit()
    return RecoveryCodesOut(recovery_codes=codes)


# --- sessions ---------------------------------------------------------------------------------------------------

def session_rows(db, user_id, current_id=None) -> list[SessionOut]:
    rows = []
    for s in sessions.list_for(db, user_id):
        out = SessionOut.model_validate(s)
        out.current = s.id == current_id
        rows.append(out)
    return rows


@router.get("/sessions", response_model=list[SessionOut])
def my_sessions(user: CurrentUser, request: Request, db: DbSession):
    sess = getattr(request.state, "session", None)
    return session_rows(db, user.id, sess.id if sess else None)


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_my_session(session_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    target = next((s for s in sessions.list_for(db, user.id) if s.id == session_id), None)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session not found")
    sessions.revoke(db, target, "signed_out_by_user")
    audit.record(db, AuditAction.SESSION_REVOKED, actor=user, target_type="session", target_id=str(target.id),
                 details={"ip": target.ip_address}, request=request)
    db.commit()


@router.post("/sessions/revoke-all")
def revoke_my_sessions(body: RevokeAll, user: CurrentUser, request: Request, response: Response, db: DbSession):
    """Sign out everywhere else, or everywhere including here (include_current)."""
    sess = getattr(request.state, "session", None)
    keep = None if body.include_current or sess is None else sess.id
    count = sessions.revoke_all(db, user.id, "signed_out_everywhere", keep=keep)
    audit.record(db, AuditAction.SESSIONS_REVOKED_ALL, actor=user, target_type="user", target_id=str(user.id),
                 details={"count": count, "include_current": body.include_current}, request=request)
    db.commit()
    if body.include_current:
        response.delete_cookie(get_settings().session_cookie_name, path="/")
    return {"signed_out": count}


# --- Google Workspace sign-in -----------------------------------------------------------------------------------

def _safe_next(next_path: str | None) -> str:
    return next_path if next_path and next_path.startswith("/") and not next_path.startswith("//") else "/dashboard"


def _login_redirect(error: str) -> RedirectResponse:
    resp = RedirectResponse(f"/login?error={quote(error)}", status_code=status.HTTP_303_SEE_OTHER)
    resp.delete_cookie(SSO_COOKIE, path="/api/auth/sso")
    return resp


@router.get("/sso/google/start")
def google_start(next: str | None = Query(default=None, max_length=512)):  # noqa: A002 — query name
    settings = get_settings()
    if not settings.google_sso_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Google sign-in isn't set up")
    try:
        flow = sso.new_flow()
        url = sso.authorization_url(flow)
    except sso.SSOError as exc:
        return _login_redirect(str(exc))
    cookie = create_purpose_token("sso", SSO_PURPOSE, 10, next=_safe_next(next), **flow)
    resp = RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)
    resp.set_cookie(SSO_COOKIE, cookie, max_age=600, httponly=True, secure=settings.cookie_secure, samesite="lax",
                    path="/api/auth/sso")
    return resp


@router.get("/sso/google/callback")
def google_callback(request: Request, db: DbSession, code: str | None = None, state: str | None = None,
                    error: str | None = None):
    settings = get_settings()
    if not settings.google_sso_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Google sign-in isn't set up")
    flow = decode_purpose_token(request.cookies.get(SSO_COOKIE, ""), SSO_PURPOSE)
    if error:
        return _login_redirect("Google sign-in was cancelled")
    if not flow or not state or not code or state != flow.get("state"):
        return _login_redirect("This sign-in link has expired. Start again.")
    try:
        identity = sso.verify_id_token(sso.exchange_code(code, flow["verifier"]), flow["nonce"])
    except sso.SSOError as exc:
        audit.record(db, AuditAction.LOGIN_SSO_FAILED, details={"reason": str(exc)}, request=request)
        db.commit()
        return _login_redirect(str(exc))

    user = _find_user(db, identity.email)
    if user is None or not user.is_active:
        audit.record(db, AuditAction.LOGIN_SSO_FAILED, actor=user, actor_email=identity.email,
                     details={"reason": "no_account" if user is None else "inactive", "method": "google"},
                     request=request)
        db.commit()
        return _login_redirect("There's no active Launchpad account for that Google account. Ask an admin.")
    if not _network_ok(db, user, request, "google"):
        return _login_redirect("Admin accounts can't sign in from this network")

    if user.totp_enabled:
        resp = RedirectResponse(f"/login?step=2fa&next={quote(flow['next'])}", status_code=status.HTTP_303_SEE_OTHER)
        resp.set_cookie(MFA_COOKIE, _mfa_token(user, "google"), max_age=MFA_MINUTES * 60, httponly=True,
                        secure=settings.cookie_secure, samesite="lax", path="/api/auth")
        resp.delete_cookie(SSO_COOKIE, path="/api/auth/sso")
        return resp

    resp = RedirectResponse(flow["next"], status_code=status.HTTP_303_SEE_OTHER)
    _finish(db, user, request, resp, "google", mfa=False)
    resp.delete_cookie(SSO_COOKIE, path="/api/auth/sso")
    return resp
