"""Client portal, staff side (Phase 21): launch policies per bench, client portal users, failed requests.

Saving a launch policy is the recorded approval for the client's self-service requests on that bench (D33)."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select

from app.api.clients import get_client_or_404
from app.api.deployments import get_deployment_or_404
from app.core.deps import CurrentUser, DbSession
from app.core.security import hash_password
from app.models import User, UserRole
from app.models.portal import LaunchPolicy, PortalRequest
from app.services import audit, portal, sessions
from app.services.audit import AuditAction

router = APIRouter(tags=["portal-admin"])


class PolicyIn(BaseModel):
    enabled: bool = True
    label: str = Field(min_length=1, max_length=100)
    allowed_apps: list[str] = Field(default_factory=list, max_length=20)
    max_sites: int = 5
    min_free_disk_gb: int = 10
    parent_domains: list[str] = Field(default_factory=list, max_length=10)
    allow_custom_domains: bool = False
    allow_app_install: bool = True
    allow_site_delete: bool = True
    run_anytime: bool = False


class CloseIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class PortalUserIn(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=12, max_length=256)
    role: UserRole = UserRole.client_admin


class PortalUserPatch(BaseModel):
    is_active: bool


def _requests(db, dep_id) -> list[dict]:
    rows = db.scalars(select(PortalRequest).where(PortalRequest.deployment_id == dep_id)
                      .order_by(PortalRequest.created_at.desc()).limit(25)).all()
    return [portal.request_out(db, r, staff=True) for r in rows]


@router.get("/deployments/{deployment_id}/launch-policy")
def get_policy(deployment_id: uuid.UUID, _: CurrentUser, db: DbSession):
    dep = get_deployment_or_404(db, deployment_id)
    pol = db.scalar(select(LaunchPolicy).where(LaunchPolicy.deployment_id == dep.id))
    return {**portal.policy_out(db, pol, dep), "requests": _requests(db, dep.id)}


@router.put("/deployments/{deployment_id}/launch-policy")
def save_policy(deployment_id: uuid.UUID, body: PolicyIn, user: CurrentUser, request: Request, db: DbSession):
    """Approve (or change, which is a new approval) what the client's admins may do on this bench."""
    dep = get_deployment_or_404(db, deployment_id)
    try:
        pol, warnings = portal.save_policy(db, dep, user, body.model_dump())
    except portal.PortalError as exc:
        db.rollback()
        raise HTTPException(exc.code, detail=str(exc)) from None
    audit.record(db, AuditAction.PORTAL_POLICY_SAVED if pol.enabled else AuditAction.PORTAL_POLICY_DISABLED, actor=user,
                 target_type="deployment", target_id=str(dep.id),
                 details={"policy": str(pol.id), "revision": pol.revision, "production": portal.deploy.requires_admin(dep),
                          **body.model_dump()}, request=request)
    db.commit()
    return {**portal.policy_out(db, pol, dep), "requests": _requests(db, dep.id), "warnings": warnings}


def _req(db, request_id: uuid.UUID) -> PortalRequest:
    req = db.get(PortalRequest, request_id)
    if req is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Request not found")
    return req


@router.post("/launch-requests/{request_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry(request_id: uuid.UUID, user: CurrentUser, db: DbSession):
    """After fixing the cause: run the client's request again (same launch policy approval)."""
    req = _req(db, request_id)
    try:
        new = portal.retry(db, req, user)
    except portal.PortalError as exc:
        db.rollback()
        raise HTTPException(exc.code, detail=str(exc)) from None
    return portal.request_out(db, new, staff=True)


@router.post("/launch-requests/{request_id}/close")
def close(request_id: uuid.UUID, body: CloseIn, user: CurrentUser, db: DbSession):
    """Done by hand or not to be done: resolves the incident. The client keeps seeing the request as failed."""
    req = _req(db, request_id)
    try:
        portal.close(db, req, user, body.note)
    except portal.PortalError as exc:
        raise HTTPException(exc.code, detail=str(exc)) from None
    db.commit()
    return portal.request_out(db, req, staff=True)


# --------------------------------------------------------------------------- client portal users (staff)


def _user_out(u: User) -> dict:
    return {"id": str(u.id), "email": u.email, "full_name": u.full_name, "role": u.role.value, "is_active": u.is_active,
            "last_login_at": u.last_login_at, "totp_enabled": u.totp_enabled, "created_at": u.created_at}


@router.get("/clients/{client_id}/portal-users")
def list_portal_users(client_id: uuid.UUID, _: CurrentUser, db: DbSession):
    client = get_client_or_404(db, client_id)
    return [_user_out(u) for u in portal.client_users(db, client.id)]


@router.post("/clients/{client_id}/portal-users", status_code=status.HTTP_201_CREATED)
def invite_portal_user(client_id: uuid.UUID, body: PortalUserIn, user: CurrentUser, request: Request, db: DbSession):
    """An admin or the client's assigned engineer adds a client admin (or viewer) for this client's portal."""
    client = get_client_or_404(db, client_id)
    if body.role not in (UserRole.client_admin, UserRole.client_viewer):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Portal users are client admins or viewers")
    email = body.email.lower()
    if db.scalar(select(User.id).where(func.lower(User.email) == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A user with this email already exists")
    u = User(email=email, full_name=body.full_name, hashed_password=hash_password(body.password), role=body.role,
             client_id=client.id, invited_by_id=user.id, must_change_password=True)
    db.add(u)
    db.flush()
    audit.record(db, AuditAction.PORTAL_USER_INVITED, actor=user, target_type="user", target_id=str(u.id),
                 details={"email": email, "role": body.role.value, "client": client.name}, request=request)
    db.commit()
    return _user_out(u)


@router.patch("/clients/{client_id}/portal-users/{user_id}")
def update_portal_user(client_id: uuid.UUID, user_id: uuid.UUID, body: PortalUserPatch, user: CurrentUser,
                       request: Request, db: DbSession):
    client = get_client_or_404(db, client_id)
    u = db.get(User, user_id)
    if u is None or u.client_id != client.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="User not found")
    u.is_active = body.is_active
    signed_out = 0 if body.is_active else sessions.revoke_all(db, u.id, "disabled_by_staff")
    audit.record(db, AuditAction.PORTAL_USER_UPDATED, actor=user, target_type="user", target_id=str(u.id),
                 details={"email": u.email, "is_active": body.is_active, "client": client.name,
                          "sessions_signed_out": signed_out}, request=request)
    db.commit()
    return _user_out(u)
