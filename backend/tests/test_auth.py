from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog
from tests.conftest import PASSWORD, login


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_login_sets_httponly_cookie_and_me_works(client, engineer):
    resp = login(client, engineer.email)
    assert resp.status_code == 200
    body = resp.json()
    assert body["user"]["email"] == engineer.email
    assert body["user"]["role"] == "engineer"
    assert "hashed_password" not in body["user"]

    set_cookie = resp.headers["set-cookie"]
    assert get_settings().session_cookie_name in set_cookie
    assert "HttpOnly" in set_cookie

    # TestClient keeps the cookie, so /me works without a header.
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == engineer.email


def test_login_is_case_insensitive(client, engineer):
    assert login(client, engineer.email.upper()).status_code == 200


def test_bad_password_rejected_and_audited(client, db, engineer):
    resp = login(client, engineer.email, "wrong-password")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid email or password"

    entry = db.scalar(select(AuditLog).where(AuditLog.action == "auth.login_failed"))
    assert entry is not None
    assert entry.actor_email == engineer.email
    # The attempted password must never be stored.
    assert "wrong-password" not in str(entry.details)


def test_unknown_user_gets_same_error(client):
    resp = login(client, "nobody@8848digital.com")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid email or password"


def test_inactive_user_cannot_login(client, make_user):
    user = make_user("gone@8848digital.com", active=False)
    assert login(client, user.email).status_code == 401


def test_me_requires_auth(client):
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_successful_login_and_logout_audited(client, db, engineer):
    login(client, engineer.email)
    assert client.post("/api/auth/logout").status_code == 204
    actions = [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.created_at))]
    assert actions == ["auth.login", "auth.logout"]
    # Cookie cleared -> no longer authenticated.
    assert client.get("/api/auth/me").status_code == 401


def test_logout_without_session_is_harmless(client):
    assert client.post("/api/auth/logout").status_code == 204


def test_password_never_in_response(client, engineer):
    resp = login(client, engineer.email)
    assert PASSWORD not in resp.text
