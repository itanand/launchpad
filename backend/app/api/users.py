import uuid

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import delete, func, select

from app.core.deps import AdminUser, DbSession
from app.core.security import hash_password
from app.models import Client, User, UserClientAccess, UserRole
from app.models.base import utcnow
from app.schemas.user import ClientAccessIn, ClientAccessOut, SessionOut, UserCreate, UserOut, UserUpdate
from app.services import audit, sessions
from app.services.audit import AuditAction

router = APIRouter(prefix="/users", tags=["users"])
CLIENT_ROLES = (UserRole.client_admin, UserRole.client_viewer)


@router.get("", response_model=list[UserOut])
def list_users(_: AdminUser, db: DbSession):
    return db.scalars(select(User).order_by(User.created_at)).all()


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(body: UserCreate, admin: AdminUser, request: Request, db: DbSession):
    email = body.email.lower()
    if db.scalar(select(User).where(func.lower(User.email) == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A user with this email already exists")
    client_role = body.role in CLIENT_ROLES
    if client_role and body.client_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="A client portal user needs a client")
    if not client_role and body.client_id is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Only client portal users belong to a client")
    if client_role and db.get(Client, body.client_id) is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unknown client")
    user = User(
        email=email,
        full_name=body.full_name,
        hashed_password=hash_password(body.password),
        role=body.role,
        client_id=body.client_id if client_role else None,
        invited_by_id=admin.id,
        # The admin chose this password, so the user replaces it at first sign-in (Phase 17).
        must_change_password=True,
    )
    db.add(user)
    db.flush()
    audit.record(
        db,
        AuditAction.USER_CREATED,
        actor=admin,
        target_type="user",
        target_id=str(user.id),
        details={"email": email, "role": body.role.value, **({"client_id": str(body.client_id)} if client_role else {})},
        request=request,
    )
    db.commit()
    return user


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: uuid.UUID, body: UserUpdate, admin: AdminUser, request: Request, db: DbSession
):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="User not found")

    changes = body.model_dump(exclude_unset=True)
    new_role = changes.get("role")
    if new_role is not None and (new_role in CLIENT_ROLES) != user.is_client_user:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail="Staff and client portal accounts can't be turned into each other. Create a new user")
    demoting_or_disabling = (new_role is not None and new_role != UserRole.admin) or changes.get("is_active") is False
    if user.role == UserRole.admin and demoting_or_disabling:
        active_admins = db.scalar(
            select(func.count()).select_from(User).where(User.role == UserRole.admin, User.is_active)
        )
        if active_admins <= 1:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Cannot remove the last active admin")

    if "password" in changes:
        user.hashed_password = hash_password(changes.pop("password"))
        changes["password"] = "changed"  # audit marker only, never the value
        user.must_change_password = True
        changes["sessions_signed_out"] = sessions.revoke_all(db, user.id, "password_reset_by_admin")
    for field in ("full_name", "role", "is_active", "must_change_password"):
        if field in changes and changes[field] is not None:
            setattr(user, field, changes[field])
    if changes.get("is_active") is False:
        changes["sessions_signed_out"] = sessions.revoke_all(db, user.id, "user_disabled")

    audit.record(
        db,
        AuditAction.USER_UPDATED,
        actor=admin,
        target_type="user",
        target_id=str(user.id),
        details={k: (v.value if hasattr(v, "value") else v) for k, v in changes.items()},
        request=request,
    )
    db.commit()
    return user


def _user_or_404(db, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


@router.post("/{user_id}/reset-2fa", response_model=UserOut)
def reset_two_factor(user_id: uuid.UUID, admin: AdminUser, request: Request, db: DbSession):
    """For a lost phone: turns the user's two-factor sign-in off and signs them out everywhere. Admins set it up
    again at their next sign-in (required); engineers may."""
    user = _user_or_404(db, user_id)
    if not user.totp_enabled and not user.totp_secret_enc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This user has no two-factor sign-in to reset")
    user.totp_secret_enc = user.totp_enabled_at = user.totp_last_step = user.recovery_code_hashes = None
    user.mfa_failed_count, user.mfa_locked_until = 0, None
    count = sessions.revoke_all(db, user.id, "2fa_reset_by_admin")
    audit.record(db, AuditAction.TWO_FACTOR_RESET, actor=admin, target_type="user", target_id=str(user.id),
                 details={"email": user.email, "sessions_signed_out": count}, request=request)
    db.commit()
    return user


@router.get("/{user_id}/sessions", response_model=list[SessionOut])
def user_sessions(user_id: uuid.UUID, _: AdminUser, db: DbSession):
    user = _user_or_404(db, user_id)
    return [SessionOut.model_validate(s) for s in sessions.list_for(db, user.id)]


@router.post("/{user_id}/sessions/revoke-all")
def revoke_user_sessions(user_id: uuid.UUID, admin: AdminUser, request: Request, db: DbSession):
    """Sign a user out everywhere (e.g. a lost laptop)."""
    user = _user_or_404(db, user_id)
    current = getattr(request.state, "session", None)
    keep = current.id if current is not None and user.id == admin.id else None
    count = sessions.revoke_all(db, user.id, "signed_out_by_admin", keep=keep)
    audit.record(db, AuditAction.SESSIONS_REVOKED_ALL, actor=admin, target_type="user", target_id=str(user.id),
                 details={"email": user.email, "count": count}, request=request)
    db.commit()
    return {"signed_out": count}


def _access_out(db, user: User) -> ClientAccessOut:
    ids = list(db.scalars(select(UserClientAccess.client_id).where(UserClientAccess.user_id == user.id)))
    return ClientAccessOut(user_id=user.id, all_clients=user.role == UserRole.admin, client_ids=ids)


@router.get("/{user_id}/clients", response_model=ClientAccessOut)
def get_client_access(user_id: uuid.UUID, _: AdminUser, db: DbSession):
    return _access_out(db, _user_or_404(db, user_id))


@router.put("/{user_id}/clients", response_model=ClientAccessOut)
def set_client_access(user_id: uuid.UUID, body: ClientAccessIn, admin: AdminUser, request: Request, db: DbSession):
    """The clients an engineer may see and work on. Admins always see every client."""
    user = _user_or_404(db, user_id)
    if user.is_client_user:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="A client portal user always sees just their own client")
    wanted = set(body.client_ids)
    known = set(db.scalars(select(Client.id).where(Client.id.in_(wanted)))) if wanted else set()
    unknown = wanted - known
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Unknown client(s): {len(unknown)}")
    current = set(db.scalars(select(UserClientAccess.client_id).where(UserClientAccess.user_id == user.id)))
    added, removed = wanted - current, current - wanted
    if removed:
        db.execute(delete(UserClientAccess).where(UserClientAccess.user_id == user.id,
                                                  UserClientAccess.client_id.in_(removed)))
    for cid in added:
        db.add(UserClientAccess(user_id=user.id, client_id=cid, granted_by_id=admin.id, created_at=utcnow()))
    if added or removed:
        names = dict(db.execute(select(Client.id, Client.name).where(Client.id.in_(added | removed))).all())
        audit.record(db, AuditAction.CLIENT_ACCESS_CHANGED, actor=admin, target_type="user", target_id=str(user.id),
                     details={"email": user.email, "added": sorted(names[c] for c in added),
                              "removed": sorted(names[c] for c in removed)}, request=request)
    db.commit()
    return _access_out(db, user)
