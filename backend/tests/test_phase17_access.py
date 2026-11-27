"""Phase 17: forced password change, two-factor sign-in, Google sign-in, per-client access, sessions."""

import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Run, RunKind, RunStatus, User, UserRole
from app.services import sso, totp
from tests.conftest import PASSWORD, auth_headers, login
from tests.test_clients_deployments import make_client
from tests.test_inventory import inv

NEW_PASSWORD = "a-brand-new-password-42"


def _actions(db) -> list[str]:
    db.expire_all()
    return list(db.scalars(select(AuditLog.action).order_by(AuditLog.created_at)))


@pytest.fixture
def settings(monkeypatch):
    s = get_settings()

    def set_(**kw):
        for k, v in kw.items():
            monkeypatch.setattr(s, k, v)
        return s

    return set_


def _enable_totp(client, headers) -> tuple[str, list[str]]:
    setup = client.post("/api/auth/2fa/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    body = setup.json()
    assert body["otpauth_uri"].startswith("otpauth://totp/") and "<svg" in body["qr_svg"]
    secret = body["secret"]
    resp = client.post("/api/auth/2fa/enable", json={"code": totp.code_at(secret, totp.current_step())},
                       headers=headers)
    assert resp.status_code == 200, resp.text
    return secret, resp.json()["recovery_codes"]


# --- TOTP ------------------------------------------------------------------------------------------------------

def test_totp_matches_rfc6238_vectors():
    # RFC 6238 appendix B, SHA-1 secret "12345678901234567890", 8 digits -> last 6 digits here.
    import base64

    secret = base64.b32encode(b"12345678901234567890").decode()
    for t, expected in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")):
        assert totp.code_at(secret, t // 30) == expected
    assert totp.match_step(secret, "287082", now=59) == 1
    assert totp.match_step(secret, "287082", now=59, last_step=1) is None  # never reuse a code
    assert totp.match_step(secret, "28708", now=59) is None


# --- forced password change ------------------------------------------------------------------------------------

def test_new_user_must_change_password_first(client, db, admin):
    h_admin = auth_headers(client, admin.email)
    created = client.post("/api/users", json={"email": "new@8848digital.com", "full_name": "New",
                                               "password": "temporary-password-1"}, headers=h_admin)
    assert created.status_code == 201 and created.json()["must_change_password"] is True

    tok = login(client, "new@8848digital.com", "temporary-password-1").json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    me = client.get("/api/auth/me", headers=h).json()
    assert me["setup_required"] == "password"
    blocked = client.get("/api/clients", headers=h)
    assert blocked.status_code == 403 and blocked.headers["x-account-setup"] == "password"

    bad = client.post("/api/auth/password", json={"current_password": "wrong", "new_password": NEW_PASSWORD},
                      headers=h)
    assert bad.status_code == 400
    same = client.post("/api/auth/password", json={"current_password": "temporary-password-1",
                                                   "new_password": "temporary-password-1"}, headers=h)
    assert same.status_code == 400
    ok = client.post("/api/auth/password", json={"current_password": "temporary-password-1",
                                                 "new_password": NEW_PASSWORD}, headers=h)
    assert ok.status_code == 204
    assert client.get("/api/clients", headers=h).status_code == 200
    assert client.get("/api/auth/me", headers=h).json()["setup_required"] is None
    assert login(client, "new@8848digital.com", NEW_PASSWORD).status_code == 200
    assert "user.password_changed" in _actions(db)


def test_admin_password_reset_forces_change_and_signs_out(client, admin, engineer):
    h_eng = auth_headers(client, engineer.email)
    h_admin = auth_headers(client, admin.email)
    resp = client.patch(f"/api/users/{engineer.id}", json={"password": "reset-by-admin-123"}, headers=h_admin)
    assert resp.json()["must_change_password"] is True
    assert client.get("/api/auth/me", headers=h_eng).status_code == 401  # old session signed out


# --- two-factor sign-in ----------------------------------------------------------------------------------------

def test_two_factor_login_flow_recovery_codes_and_lockout(client, db, engineer, settings):
    settings(mfa_max_attempts=3)
    h = auth_headers(client, engineer.email)
    secret, codes = _enable_totp(client, h)
    assert len(codes) == 10

    first = login(client, engineer.email)
    assert first.status_code == 200
    body = first.json()
    assert body["mfa_required"] is True and body["access_token"] is None and body["user"] is None
    mfa_token = body["mfa_token"]
    # The 2FA token isn't a session.
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {mfa_token}"}).status_code == 401

    wrong = client.post("/api/auth/login/2fa", json={"mfa_token": mfa_token, "code": "000000"})
    assert wrong.status_code == 401
    # The code used to enable 2FA can't be replayed, so use the next step's code.
    next_code = totp.code_at(secret, totp.current_step() + 1)
    ok = client.post("/api/auth/login/2fa", json={"mfa_token": mfa_token, "code": next_code})
    assert ok.status_code == 200, ok.text
    assert ok.json()["user"]["totp_enabled"] is True
    replay = client.post("/api/auth/login/2fa", json={"mfa_token": mfa_token, "code": next_code})
    assert replay.status_code == 401

    # A recovery code works once.
    tok = login(client, engineer.email).json()["mfa_token"]
    assert client.post("/api/auth/login/2fa", json={"mfa_token": tok, "code": codes[0].upper()}).status_code == 200
    tok = login(client, engineer.email).json()["mfa_token"]
    assert client.post("/api/auth/login/2fa", json={"mfa_token": tok, "code": codes[0]}).status_code == 401

    # Too many wrong codes lock the 2FA step, even for a right code.
    for _ in range(2):
        client.post("/api/auth/login/2fa", json={"mfa_token": tok, "code": "111111"})
    locked = client.post("/api/auth/login/2fa", json={"mfa_token": tok, "code": codes[1]})
    assert locked.status_code == 429
    acts = _actions(db)
    assert {"user.2fa_enabled", "auth.2fa_failed", "auth.2fa_locked", "auth.recovery_code_used"} <= set(acts)


def test_admins_must_set_up_two_factor(client, db, admin, settings):
    settings(require_admin_2fa=True)
    h = auth_headers(client, admin.email)
    me = client.get("/api/auth/me", headers=h).json()
    assert me["setup_required"] == "2fa" and me["two_factor_required"] is True
    blocked = client.get("/api/users", headers=h)
    assert blocked.status_code == 403 and blocked.headers["x-account-setup"] == "2fa"
    secret, codes = _enable_totp(client, h)
    assert client.get("/api/users", headers=h).status_code == 200
    # Admins can't turn it off while it's required.
    off = client.post("/api/auth/2fa/disable", json={"password": PASSWORD,
                                                      "code": totp.code_at(secret, totp.current_step() + 1)}, headers=h)
    assert off.status_code == 403


def test_engineer_can_disable_and_admin_can_reset_two_factor(client, db, admin, engineer):
    h = auth_headers(client, engineer.email)
    secret, codes = _enable_totp(client, h)
    regen = client.post("/api/auth/2fa/recovery-codes", json={"code": totp.code_at(secret, totp.current_step() + 1)},
                        headers=h)
    assert regen.status_code == 200 and regen.json()["recovery_codes"] != codes
    off = client.post("/api/auth/2fa/disable", json={"password": PASSWORD, "code": regen.json()["recovery_codes"][0]},
                      headers=h)
    assert off.status_code == 204

    _enable_totp(client, h)
    h_admin = auth_headers(client, admin.email)
    reset = client.post(f"/api/users/{engineer.id}/reset-2fa", headers=h_admin)
    assert reset.status_code == 200 and reset.json()["totp_enabled"] is False
    assert client.get("/api/auth/me", headers=h).status_code == 401  # signed out everywhere
    assert login(client, engineer.email).json()["mfa_required"] is False
    assert {"user.2fa_disabled", "user.2fa_reset", "user.recovery_codes_regenerated"} <= set(_actions(db))


def test_totp_secret_is_encrypted_and_never_returned(client, db, engineer):
    h = auth_headers(client, engineer.email)
    secret, _ = _enable_totp(client, h)
    db.expire_all()
    user = db.get(User, engineer.id)
    assert secret.encode() not in user.totp_secret_enc
    assert secret not in client.get("/api/auth/me", headers=h).text
    assert client.post("/api/auth/2fa/setup", headers=h).status_code == 409


# --- admin network allowlist -----------------------------------------------------------------------------------

def test_admin_allowed_networks(client, db, admin, engineer, settings):
    settings(admin_allowed_cidrs="10.9.0.0/16")  # the test client's IP is "testclient", outside any network
    assert login(client, admin.email).status_code == 403
    assert login(client, engineer.email).status_code == 200  # engineers aren't limited
    assert "auth.blocked_network" in _actions(db)
    settings(admin_allowed_cidrs="")
    h = auth_headers(client, admin.email)
    settings(admin_allowed_cidrs="10.9.0.0/16")
    assert client.get("/api/users", headers=h).status_code == 403  # also checked on every request


# --- sessions --------------------------------------------------------------------------------------------------

def test_sessions_list_revoke_and_sign_out_everywhere(client, db, admin, engineer):
    h1 = auth_headers(client, engineer.email)
    h2 = auth_headers(client, engineer.email)
    h3 = auth_headers(client, engineer.email)
    rows = client.get("/api/auth/sessions", headers=h1).json()
    assert len(rows) == 3 and sum(r["current"] for r in rows) == 1
    other = next(r for r in rows if not r["current"])
    assert client.delete(f"/api/auth/sessions/{other['id']}", headers=h1).status_code == 204
    alive = [client.get("/api/auth/me", headers=h).status_code for h in (h1, h2, h3)]
    assert alive.count(401) == 1

    resp = client.post("/api/auth/sessions/revoke-all", json={"include_current": False}, headers=h1)
    assert resp.json()["signed_out"] == 1
    assert [client.get("/api/auth/me", headers=h).status_code for h in (h1, h2, h3)].count(200) == 1

    # Admin signs the engineer out everywhere.
    h_admin = auth_headers(client, admin.email)
    assert len(client.get(f"/api/users/{engineer.id}/sessions", headers=h_admin).json()) == 1
    assert client.post(f"/api/users/{engineer.id}/sessions/revoke-all", headers=h_admin).json()["signed_out"] == 1
    assert client.get("/api/auth/me", headers=h1).status_code == 401

    # Logout ends the session server-side, so the token stops working.
    h4 = auth_headers(client, engineer.email)
    client.post("/api/auth/logout", headers=h4)
    assert client.get("/api/auth/me", headers=h4).status_code == 401
    assert {"session.revoked", "session.revoked_all"} <= set(_actions(db))


def test_tokens_without_a_session_are_refused(client, engineer):
    from app.core.security import create_access_token

    old_style = create_access_token(str(engineer.id), "engineer")
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_style}"}).status_code == 401
    forged = create_access_token(str(engineer.id), "engineer", sid=str(uuid.uuid4()))
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_disabling_a_user_signs_them_out(client, admin, engineer):
    h = auth_headers(client, engineer.email)
    h_admin = auth_headers(client, admin.email)
    client.patch(f"/api/users/{engineer.id}", json={"is_active": False}, headers=h_admin)
    client.patch(f"/api/users/{engineer.id}", json={"is_active": True}, headers=h_admin)
    assert client.get("/api/auth/me", headers=h).status_code == 401


# --- per-client access -----------------------------------------------------------------------------------------

def test_engineers_see_only_assigned_clients(client, db, admin, engineer, make_user):
    h_admin = auth_headers(client, admin.email)
    acme = make_client(client, h_admin, "Acme", "acme")
    globex = make_client(client, h_admin, "Globex", "globex")
    dep = client.post("/api/deployments", json={**inv(site_name="erp.globex.example"), "client_id": globex["id"]},
                      headers=h_admin).json()
    run = Run(deployment_id=uuid.UUID(dep["id"]), kind=RunKind.preflight, status=RunStatus.succeeded)
    db.add(run)
    db.commit()

    h = auth_headers(client, engineer.email)
    assert client.get("/api/clients", headers=h).json() == []
    assert client.get(f"/api/clients/{globex['id']}", headers=h).status_code == 404
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).status_code == 404
    assert client.get(f"/api/runs/{run.id}", headers=h).status_code == 404
    assert client.get(f"/api/runs/{run.id}/stream", headers=h).status_code == 404
    assert client.get("/api/deployments", headers=h).json() == []
    # Engineers can't create things under a client they can't see.
    resp = client.post("/api/deployments", json={**inv(site_name="erp2.globex.example"), "client_id": globex["id"]},
                       headers=h)
    assert resp.status_code == 404

    # Assign Globex: now it's visible, Acme still isn't.
    put = client.put(f"/api/users/{engineer.id}/clients", json={"client_ids": [globex["id"]]}, headers=h_admin)
    assert put.status_code == 200 and put.json()["client_ids"] == [globex["id"]]
    assert [c["name"] for c in client.get("/api/clients", headers=h).json()] == ["Globex"]
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).status_code == 200
    assert client.get(f"/api/runs/{run.id}", headers=h).status_code == 200
    assert client.get(f"/api/clients/{acme['id']}", headers=h).status_code == 404
    me = client.get("/api/auth/me", headers=h).json()
    assert me["client_ids"] == [globex["id"]]

    # Removing the assignment takes effect on the next request.
    client.put(f"/api/users/{engineer.id}/clients", json={"client_ids": []}, headers=h_admin)
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).status_code == 404

    # Admins see everything; the change is audited with client names.
    assert len(client.get("/api/clients", headers=h_admin).json()) == 2
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "user.client_access_changed")).all()
    assert entries[0].details["added"] == ["Globex"] and entries[1].details["removed"] == ["Globex"]


def test_engineer_creating_a_client_is_assigned_and_names_stay_unique(client, admin, engineer):
    h_admin = auth_headers(client, admin.email)
    make_client(client, h_admin, "Hidden Co", "hidden")
    h = auth_headers(client, engineer.email)
    # Name and code clash with a client the engineer can't see is still a clash.
    assert client.post("/api/clients", json={"name": "Hidden Co", "code": "x1"}, headers=h).status_code == 409
    assert client.post("/api/clients", json={"name": "Some Other Co", "code": "hidden"}, headers=h).status_code == 409
    mine = make_client(client, h, "Mine", "mine")
    dep = client.post("/api/deployments", json={**inv(site_name="erp.mine.example"), "client_id": mine["id"]},
                      headers=h)
    assert dep.status_code == 201, dep.text
    assert [c["name"] for c in client.get("/api/clients", headers=h).json()] == ["Mine"]


def test_client_access_endpoints_are_admin_only(client, engineer):
    h = auth_headers(client, engineer.email)
    assert client.get(f"/api/users/{engineer.id}/clients", headers=h).status_code == 403
    assert client.put(f"/api/users/{engineer.id}/clients", json={"client_ids": []}, headers=h).status_code == 403
    assert client.post(f"/api/users/{engineer.id}/reset-2fa", headers=h).status_code == 403


def test_migration_assigns_existing_engineers_to_existing_clients():
    """0020 keeps today's access: every existing engineer gets every existing client."""
    import os

    import sqlalchemy as sa
    from alembic import command

    from tests.conftest import alembic_config

    if not os.environ["DATABASE_URL"].startswith("sqlite"):
        pytest.skip("runs against the SQLite test database only")
    cfg = alembic_config()
    command.downgrade(cfg, "0019")
    try:
        from app.db import engine

        with engine.begin() as conn:
            uid, cid = uuid.uuid4(), uuid.uuid4()
            conn.execute(sa.text("INSERT INTO users (id, email, full_name, hashed_password, role, is_active, "
                                 "created_at, updated_at) VALUES (:id, 'e@x.com', 'E', 'x', 'engineer', 1, "
                                 "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"), {"id": uid.hex})
            conn.execute(sa.text("INSERT INTO clients (id, name, code, maintenance_windows, timezone, created_at, "
                                 "updated_at) VALUES (:id, 'C', 'c', '[]', 'UTC', CURRENT_TIMESTAMP, "
                                 "CURRENT_TIMESTAMP)"), {"id": cid.hex})
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            rows = conn.execute(sa.text("SELECT user_id, client_id FROM user_client_access")).all()
        assert len(rows) == 1
    finally:
        command.upgrade(cfg, "head")


# --- Google sign-in --------------------------------------------------------------------------------------------

@pytest.fixture
def google(settings, monkeypatch):
    settings(google_oauth_client_id="cid.apps.googleusercontent.com", google_oauth_client_secret="shh",
             launchpad_public_url="https://launchpad.example", sso_allowed_domains="8848digital.com")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    class _Key:
        def __init__(self):
            self.key = key.public_key()

    class _Jwks:
        def get_signing_key_from_jwt(self, token):
            return _Key()

    monkeypatch.setattr(sso, "_jwks_client", lambda: _Jwks())
    state = {"claims": {}}

    def fake_exchange(code, verifier):
        assert code == "auth-code" and verifier
        now = int(time.time())
        claims = {"iss": "https://accounts.google.com", "aud": "cid.apps.googleusercontent.com", "sub": "g-1",
                  "iat": now, "exp": now + 300, "email_verified": True, "hd": "8848digital.com",
                  "nonce": state["nonce"], **state["claims"]}
        return jwt.encode(claims, key, algorithm="RS256")

    monkeypatch.setattr(sso, "exchange_code", fake_exchange)
    return state


def _google_round_trip(client, state, **claims):
    state["claims"] = claims
    start = client.get("/api/auth/sso/google/start?next=/clients", follow_redirects=False)
    assert start.status_code == 303
    loc = start.headers["location"]
    assert loc.startswith(sso.AUTH_URL) and "code_challenge_method=S256" in loc and "hd=8848digital.com" in loc
    from urllib.parse import parse_qs, urlparse

    q = parse_qs(urlparse(loc).query)
    assert q["redirect_uri"] == ["https://launchpad.example/api/auth/sso/google/callback"]
    state["nonce"] = q["nonce"][0]
    return client.get(f"/api/auth/sso/google/callback?code=auth-code&state={q['state'][0]}", follow_redirects=False)


def test_google_sign_in(client, db, engineer, google):
    assert client.get("/api/auth/providers").json()["google"] is True
    done = _google_round_trip(client, google, email="Engineer@8848digital.com")
    assert done.status_code == 303 and done.headers["location"] == "/clients"
    assert client.get("/api/auth/me").json()["email"] == engineer.email  # session cookie set
    sess = client.get("/api/auth/sessions").json()
    assert sess[0]["auth_method"] == "google"


def test_google_sign_in_then_two_factor(client, db, engineer, google):
    h = auth_headers(client, engineer.email)
    secret, _ = _enable_totp(client, h)
    client.cookies.clear()
    done = _google_round_trip(client, google, email=engineer.email)
    assert done.headers["location"].startswith("/login?step=2fa")
    assert client.get("/api/auth/me").status_code == 401  # no session yet
    ok = client.post("/api/auth/login/2fa", json={"code": totp.code_at(secret, totp.current_step() + 1)})
    assert ok.status_code == 200, ok.text
    assert client.get("/api/auth/sessions").json()[0]["mfa"] is True


@pytest.mark.parametrize("claims, message", [
    ({"email": "nobody@8848digital.com"}, "no active Launchpad account"),
    ({"email": "engineer@8848digital.com", "hd": "gmail.com"}, "company Google account"),
    ({"email": "engineer@gmail.com", "hd": None}, "company Google account"),
    ({"email": "engineer@8848digital.com", "email_verified": False}, "verified email"),
    ({"email": "engineer@8848digital.com", "aud": "someone-else"}, "couldn"),
])
def test_google_sign_in_refusals(client, db, engineer, google, claims, message):
    done = _google_round_trip(client, google, **claims)
    assert done.status_code == 303 and done.headers["location"].startswith("/login?error=")
    from urllib.parse import unquote

    assert message in unquote(done.headers["location"])
    assert client.get("/api/auth/me").status_code == 401
    assert "auth.sso_failed" in _actions(db)


def test_google_callback_rejects_wrong_state_and_is_off_by_default(client, engineer, google, settings):
    client.get("/api/auth/sso/google/start", follow_redirects=False)
    bad = client.get("/api/auth/sso/google/callback?code=auth-code&state=forged", follow_redirects=False)
    assert "expired" in bad.headers["location"]
    settings(google_oauth_client_id="")
    assert client.get("/api/auth/providers").json()["google"] is False
    assert client.get("/api/auth/sso/google/start", follow_redirects=False).status_code == 404


def test_admin_role_is_never_scoped(client, db, admin):
    h = auth_headers(client, admin.email)
    me = client.get("/api/auth/me", headers=h).json()
    assert me["client_ids"] is None and me["role"] == UserRole.admin.value
