from datetime import UTC, datetime, timedelta

import bcrypt
import jwt

from app.core.config import get_settings

# bcrypt only uses the first 72 bytes of a password.
_BCRYPT_MAX_BYTES = 72


def hash_password(password: str) -> str:
    pw = password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
    return bcrypt.hashpw(pw, bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, hashed: str) -> bool:
    try:
        pw = password.encode("utf-8")[:_BCRYPT_MAX_BYTES]
        return bcrypt.checkpw(pw, hashed.encode("ascii"))
    except ValueError:
        return False


# Constant hash used to keep login timing similar when the user doesn't exist.
_DUMMY_HASH = hash_password("dummy-password-for-timing")


def dummy_verify() -> None:
    verify_password("not-the-password", _DUMMY_HASH)


def create_access_token(subject: str, role: str, sid: str | None = None, expires_minutes: int | None = None) -> str:
    """Session token. `sid` names the UserSession row; tokens without one are refused (Phase 17)."""
    settings = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": subject,
        "role": role,
        "iat": now,
        "exp": now + timedelta(minutes=expires_minutes or settings.access_token_expire_minutes),
        "typ": "session",
    }
    if sid:
        payload["sid"] = sid
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_purpose_token(subject: str, purpose: str, minutes: int, **extra) -> str:
    """Short-lived token for one step of a flow (e.g. the 2FA step after a correct password). Never a session."""
    settings = get_settings()
    now = datetime.now(UTC)
    payload = {"sub": subject, "typ": purpose, "iat": now, "exp": now + timedelta(minutes=minutes), **extra}
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_purpose_token(token: str, purpose: str) -> dict | None:
    payload = decode_access_token(token)
    if not payload or payload.get("typ") != purpose:
        return None
    return payload


def decode_access_token(token: str) -> dict | None:
    settings = get_settings()
    try:
        return jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError:
        return None
