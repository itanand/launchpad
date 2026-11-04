from sqlalchemy import select

from app.models import AuditLog
from tests.conftest import auth_headers, login

NEW_USER = {
    "email": "New.Engineer@8848digital.com",
    "full_name": "New Engineer",
    "password": "a-long-enough-password",
    "role": "engineer",
}


def test_admin_can_create_user_who_can_then_login(client, db, admin):
    headers = auth_headers(client, admin.email)
    resp = client.post("/api/users", json=NEW_USER, headers=headers)
    assert resp.status_code == 201, resp.text
    assert resp.json()["email"] == "new.engineer@8848digital.com"

    entry = db.scalar(select(AuditLog).where(AuditLog.action == "user.created"))
    assert entry.actor_id == admin.id
    assert NEW_USER["password"] not in str(entry.details)

    client.cookies.clear()
    assert login(client, NEW_USER["email"], NEW_USER["password"]).status_code == 200


def test_engineer_cannot_manage_users(client, engineer):
    headers = auth_headers(client, engineer.email)
    assert client.get("/api/users", headers=headers).status_code == 403
    assert client.post("/api/users", json=NEW_USER, headers=headers).status_code == 403


def test_duplicate_email_rejected(client, admin, engineer):
    headers = auth_headers(client, admin.email)
    body = {**NEW_USER, "email": engineer.email.upper()}
    assert client.post("/api/users", json=body, headers=headers).status_code == 409


def test_short_password_rejected(client, admin):
    headers = auth_headers(client, admin.email)
    body = {**NEW_USER, "password": "short"}
    assert client.post("/api/users", json=body, headers=headers).status_code == 422


def test_cannot_remove_last_admin(client, admin):
    headers = auth_headers(client, admin.email)
    resp = client.patch(f"/api/users/{admin.id}", json={"role": "engineer"}, headers=headers)
    assert resp.status_code == 400
    resp = client.patch(f"/api/users/{admin.id}", json={"is_active": False}, headers=headers)
    assert resp.status_code == 400


def test_deactivated_user_token_stops_working(client, admin, engineer):
    admin_headers = auth_headers(client, admin.email)
    eng_headers = auth_headers(client, engineer.email)
    client.cookies.clear()
    assert client.get("/api/auth/me", headers=eng_headers).status_code == 200

    resp = client.patch(f"/api/users/{engineer.id}", json={"is_active": False}, headers=admin_headers)
    assert resp.status_code == 200
    assert client.get("/api/auth/me", headers=eng_headers).status_code == 401
