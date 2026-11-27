"""Two-factor sign-in with time-based one-time codes (RFC 6238, SHA-1, 6 digits, 30 s): the format every
authenticator app (Google Authenticator, Microsoft Authenticator, 1Password, Authy) understands.

The secret is encrypted at rest with the same key as other secrets and is never returned after setup.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from app.services import crypto

DIGITS = 6
PERIOD = 30
# Accept the previous and next 30 s step as well, for phone clock drift.
DRIFT_STEPS = 1
ISSUER = "Launchpad (8848 Digital)"
RECOVERY_CODE_COUNT = 10


def new_secret() -> str:
    """160 random bits, base32 without padding (what authenticator apps expect)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _key(secret_b32: str) -> bytes:
    padded = secret_b32.upper() + "=" * (-len(secret_b32) % 8)
    return base64.b32decode(padded)


def code_at(secret_b32: str, step: int) -> str:
    digest = hmac.new(_key(secret_b32), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // PERIOD)


def match_step(secret_b32: str, code: str, now: float | None = None, last_step: int | None = None) -> int | None:
    """The time step the code belongs to, or None. A step at or before `last_step` (already used) never matches."""
    code = "".join(ch for ch in code if ch.isdigit())
    if len(code) != DIGITS:
        return None
    step = current_step(now)
    for s in range(step - DRIFT_STEPS, step + DRIFT_STEPS + 1):
        if last_step is not None and s <= last_step:
            continue
        if hmac.compare_digest(code_at(secret_b32, s), code):
            return s
    return None


def provisioning_uri(secret_b32: str, account: str) -> str:
    label = quote(f"{ISSUER}:{account}")
    query = urlencode({"secret": secret_b32, "issuer": ISSUER, "algorithm": "SHA1", "digits": DIGITS,
                       "period": PERIOD})
    return f"otpauth://totp/{label}?{query}"


def encrypt_secret(secret_b32: str) -> bytes:
    return crypto.encrypt(secret_b32)


def decrypt_secret(blob: bytes) -> str:
    return crypto.decrypt(blob)


# --- recovery codes -------------------------------------------------------------------------------------------

_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i


def new_recovery_codes() -> list[str]:
    """Ten one-time codes like `k7pq-x3mz-a9tw` (60 bits each). Shown once; only hashes are stored."""
    out = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
        out.append(f"{raw[:4]}-{raw[4:8]}-{raw[8:]}")
    return out


def _normalise(code: str) -> str:
    return "".join(ch for ch in code.lower() if ch.isalnum())


def hash_recovery_code(code: str) -> str:
    # The codes are long and random, so a fast hash is fine (no dictionary to attack).
    return hashlib.sha256(_normalise(code).encode("ascii")).hexdigest()


def looks_like_recovery_code(code: str) -> bool:
    return len(_normalise(code)) == 12
