"""Google Workspace sign-in (Phase 17, docs/decisions.md D31): OpenID Connect authorization code flow with PKCE.

Only users an admin already created can sign in (matched by email); the Google account must be a verified account of
an allowed Workspace domain (SSO_ALLOWED_DOMAINS). Google sign-in replaces the password step only: users with
two-factor sign-in still enter their code afterwards.
"""

import base64
import hashlib
import secrets
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlencode

import httpx
import jwt

from app.core.config import get_settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
CALLBACK_PATH = "/api/auth/sso/google/callback"


class SSOError(Exception):
    """Sign-in refused. The message is safe to show to the user."""


@dataclass
class GoogleIdentity:
    email: str
    name: str | None
    domain: str | None
    subject: str


def redirect_uri() -> str:
    base = get_settings().launchpad_public_url.rstrip("/")
    if not base:
        raise SSOError("Google sign-in needs LAUNCHPAD_PUBLIC_URL to be set")
    return base + CALLBACK_PATH


def new_flow() -> dict:
    """Random state, nonce and PKCE verifier for one sign-in attempt (kept in a short-lived signed cookie)."""
    return {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24),
            "verifier": secrets.token_urlsafe(48)}


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")


def authorization_url(flow: dict) -> str:
    settings = get_settings()
    params = {
        "client_id": settings.google_oauth_client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": "openid email profile",
        "state": flow["state"],
        "nonce": flow["nonce"],
        "code_challenge": _challenge(flow["verifier"]),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    domains = settings.sso_allowed_domain_list
    if len(domains) == 1:
        params["hd"] = domains[0]  # a hint for Google's account chooser; the domain is checked again below
    return f"{AUTH_URL}?{urlencode(params)}"


def exchange_code(code: str, verifier: str) -> str:
    """Swap the authorization code for an ID token (server to server, with the client secret)."""
    settings = get_settings()
    try:
        resp = httpx.post(TOKEN_URL, timeout=15, data={
            "code": code, "client_id": settings.google_oauth_client_id,
            "client_secret": settings.google_oauth_client_secret, "redirect_uri": redirect_uri(),
            "grant_type": "authorization_code", "code_verifier": verifier,
        })
    except httpx.HTTPError:
        raise SSOError("Couldn't reach Google to finish signing in. Try again.") from None
    if resp.status_code != 200:
        raise SSOError("Google didn't accept the sign-in. Try again.")
    token = resp.json().get("id_token")
    if not token:
        raise SSOError("Google didn't return an identity. Try again.")
    return token


@lru_cache
def _jwks_client() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(JWKS_URL, cache_keys=True)


def verify_id_token(id_token: str, nonce: str) -> GoogleIdentity:
    settings = get_settings()
    try:
        key = _jwks_client().get_signing_key_from_jwt(id_token).key
        claims = jwt.decode(id_token, key, algorithms=["RS256"], audience=settings.google_oauth_client_id,
                            options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    except jwt.PyJWTError:
        raise SSOError("Google's sign-in response couldn't be verified. Try again.") from None
    if claims.get("iss") not in ISSUERS:
        raise SSOError("Google's sign-in response couldn't be verified. Try again.")
    if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
        raise SSOError("This sign-in link has expired. Start again.")
    email = str(claims.get("email", "")).lower()
    if not email or claims.get("email_verified") is not True:
        raise SSOError("That Google account has no verified email address.")
    domain = claims.get("hd")
    allowed = settings.sso_allowed_domain_list
    if allowed and (domain not in allowed or email.rsplit("@", 1)[-1] not in allowed):
        raise SSOError(f"Sign in with your company Google account ({', '.join(allowed)}).")
    return GoogleIdentity(email=email, name=claims.get("name"), domain=domain, subject=str(claims["sub"]))
