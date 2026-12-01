"""Client portal API (Phase 21, docs/decisions.md D33): only for client users (client_admin, client_viewer).

Every route here is under /api/portal/, the only part of the API a client user can reach (app/core/deps.py), and every
query is limited to the user's own client (app/core/scope.py). Viewers read; client admins also act."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select

from app.core.deps import CurrentUser, DbSession
from app.core.security import hash_password
from app.models import User, UserRole
from app.models.portal import PortalRequest
from app.services import audit, monthly_report, portal, report, sessions, shield, trends
from app.services.audit import AuditAction

router = APIRouter(prefix="/portal", tags=["portal"])


def _client_user(user: CurrentUser) -> User:
    if not user.is_client_user:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="The portal is for client accounts")
    return user


PortalUser = Annotated[User, Depends(_client_user)]


def _err(exc: portal.PortalError) -> HTTPException:
    return HTTPException(exc.code, detail=str(exc))


class FirstUserIn(BaseModel):
    email: str = Field(max_length=255)
    first_name: str = Field(max_length=80)
    last_name: str = Field(default="", max_length=80)
    time_zone: str | None = Field(default=None, max_length=64)
    country: str | None = Field(default=None, max_length=60)


class LaunchIn(BaseModel):
    policy_id: uuid.UUID
    domain_kind: str = Field(default="subdomain", max_length=16)
    subdomain: str | None = Field(default=None, max_length=63)
    parent_domain: str | None = Field(default=None, max_length=253)
    custom_domain: str | None = Field(default=None, max_length=253)
    apps: list[str] = Field(default_factory=list, max_length=20)
    first_user: FirstUserIn


class AppIn(BaseModel):
    app: str = Field(max_length=64)


class DeleteIn(BaseModel):
    confirm: str = Field(max_length=253)


class InviteIn(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=12, max_length=256)
    role: UserRole = UserRole.client_viewer


class PortalUserUpdate(BaseModel):
    is_active: bool


@router.get("/dashboard")
def dashboard(user: PortalUser, db: DbSession):
    return portal.dashboard(db, user)


@router.post("/sites", status_code=status.HTTP_202_ACCEPTED)
def launch(body: LaunchIn, user: PortalUser, db: DbSession):
    """Launch a website. Runs under the server's launch policy; poll /portal/requests/{id} for progress."""
    try:
        req = portal.launch(db, user, body.model_dump())
    except portal.PortalError as exc:
        db.rollback()
        raise _err(exc) from None
    return portal.request_out(db, req)


@router.get("/requests/{request_id}")
def get_request(request_id: uuid.UUID, user: PortalUser, db: DbSession):
    req = db.get(PortalRequest, request_id)
    if req is None or req.client_id != user.client_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Request not found")
    return portal.request_out(db, req)


@router.post("/sites/{site}/apps", status_code=status.HTTP_202_ACCEPTED)
def add_app(site: str, body: AppIn, user: PortalUser, db: DbSession):
    try:
        req = portal.add_app(db, user, site.lower(), body.app)
    except portal.PortalError as exc:
        db.rollback()
        raise _err(exc) from None
    return portal.request_out(db, req)


@router.post("/sites/{site}/delete", status_code=status.HTTP_202_ACCEPTED)
def delete_site(site: str, body: DeleteIn, user: PortalUser, db: DbSession):
    try:
        req = portal.delete_site(db, user, site.lower(), body.confirm)
    except portal.PortalError as exc:
        db.rollback()
        raise _err(exc) from None
    return portal.request_out(db, req)


@router.post("/sites/{site}/backup", status_code=status.HTTP_202_ACCEPTED)
def backup(site: str, user: PortalUser, db: DbSession):
    try:
        req = portal.backup_now(db, user, site.lower())
    except portal.PortalError as exc:
        db.rollback()
        raise _err(exc) from None
    return portal.request_out(db, req)


# --------------------------------------------------------------------------- reports (customer copies)


@router.get("/reports/monthly.{fmt}")
def monthly(fmt: str, user: PortalUser, request: Request, db: DbSession, month: str | None = None):
    if fmt not in ("pdf", "md"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not found")
    from app.models import Client  # noqa: PLC0415

    client = db.get(Client, user.client_id)
    try:
        rep = monthly_report.build(db, client, trends.parse_month(month))
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    audit.record(db, AuditAction.REPORT_DOWNLOADED, actor=user, target_type="client", target_id=str(client.id),
                 details={"report": "monthly", "month": rep["period"]["month"], "format": fmt, "portal": True},
                 request=request)
    db.commit()
    name = f"monthly-{client.code}-{rep['period']['month']}.{fmt}"
    disp = {"Content-Disposition": f'attachment; filename="{name}"'}
    if fmt == "pdf":
        return Response(monthly_report.to_pdf(rep), media_type="application/pdf", headers=disp)
    return PlainTextResponse(monthly_report.to_markdown(rep), media_type="text/markdown; charset=utf-8", headers=disp)


@router.get("/reports/security.{fmt}")
def security(fmt: str, user: PortalUser, request: Request, db: DbSession):
    """The customer copy of the security report (servers numbered, no internal IPs)."""
    if fmt not in ("pdf", "md"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not found")
    from app.models import Client  # noqa: PLC0415

    client = db.get(Client, user.client_id)
    audit.record(db, AuditAction.REPORT_DOWNLOADED, actor=user, target_type="client", target_id=str(client.id),
                 details={"report": "shield", "format": fmt, "customer": True, "portal": True}, request=request)
    db.commit()
    title, sub, secs = shield.report(db, client, True)
    disp = {"Content-Disposition": f'attachment; filename="security-{client.code}.{fmt}"'}
    if fmt == "pdf":
        return Response(report.render_pdf(title, sub, secs), media_type="application/pdf", headers=disp)
    return PlainTextResponse(report.render_markdown(title, sub, secs), media_type="text/markdown; charset=utf-8",
                             headers=disp)


# --------------------------------------------------------------------------- the client's own users


def _user_out(u: User) -> dict:
    return {"id": str(u.id), "email": u.email, "full_name": u.full_name, "role": u.role.value, "is_active": u.is_active,
            "last_login_at": u.last_login_at, "totp_enabled": u.totp_enabled, "created_at": u.created_at}


@router.get("/users")
def users(user: PortalUser, db: DbSession):
    return [_user_out(u) for u in portal.client_users(db, user.client_id)]


@router.post("/users", status_code=status.HTTP_201_CREATED)
def invite(body: InviteIn, user: PortalUser, request: Request, db: DbSession):
    """Client admins add read-only viewers for their own organisation. They change the password at first sign-in."""
    if user.role != UserRole.client_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only your organisation's portal admins can add users")
    if body.role != UserRole.client_viewer:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="You can add viewers. Ask the team to add another admin")
    email = body.email.lower()
    if db.scalar(select(User.id).where(func.lower(User.email) == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A user with this email already exists")
    u = User(email=email, full_name=body.full_name, hashed_password=hash_password(body.password), role=body.role,
             client_id=user.client_id, invited_by_id=user.id, must_change_password=True)
    db.add(u)
    db.flush()
    audit.record(db, AuditAction.PORTAL_USER_INVITED, actor=user, target_type="user", target_id=str(u.id),
                 details={"email": email, "role": body.role.value, "client_id": str(user.client_id)}, request=request)
    db.commit()
    return _user_out(u)


@router.patch("/users/{user_id}")
def update_user(user_id: uuid.UUID, body: PortalUserUpdate, user: PortalUser, request: Request, db: DbSession):
    if user.role != UserRole.client_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only your organisation's portal admins can change users")
    u = db.get(User, user_id)
    if u is None or u.client_id != user.client_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="User not found")
    if u.role != UserRole.client_viewer:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Ask the team to change another admin's account")
    u.is_active = body.is_active
    signed_out = 0 if body.is_active else sessions.revoke_all(db, u.id, "disabled_by_client_admin")
    audit.record(db, AuditAction.PORTAL_USER_UPDATED, actor=user, target_type="user", target_id=str(u.id),
                 details={"email": u.email, "is_active": body.is_active, "sessions_signed_out": signed_out},
                 request=request)
    db.commit()
    return _user_out(u)
