import uuid

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import func, select

from app.core.deps import AdminUser, DbSession
from app.core.security import hash_password
from app.models import User, UserRole
from app.schemas.user import UserCreate, UserOut, UserUpdate
from app.services import audit
from app.services.audit import AuditAction

router = APIRouter(prefix="/users", tags=["users"])


@router.get("", response_model=list[UserOut])
def list_users(_: AdminUser, db: DbSession):
    return db.scalars(select(User).order_by(User.created_at)).all()


@router.post("", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(body: UserCreate, admin: AdminUser, request: Request, db: DbSession):
    email = body.email.lower()
    if db.scalar(select(User).where(func.lower(User.email) == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A user with this email already exists")
    user = User(
        email=email,
        full_name=body.full_name,
        hashed_password=hash_password(body.password),
        role=body.role,
    )
    db.add(user)
    db.flush()
    audit.record(
        db,
        AuditAction.USER_CREATED,
        actor=admin,
        target_type="user",
        target_id=str(user.id),
        details={"email": email, "role": body.role.value},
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
    demoting_or_disabling = changes.get("role") == UserRole.engineer or changes.get("is_active") is False
    if user.role == UserRole.admin and demoting_or_disabling:
        active_admins = db.scalar(
            select(func.count()).select_from(User).where(User.role == UserRole.admin, User.is_active)
        )
        if active_admins <= 1:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Cannot remove the last active admin")

    if "password" in changes:
        user.hashed_password = hash_password(changes.pop("password"))
        changes["password"] = "changed"  # audit marker only, never the value
    for field in ("full_name", "role", "is_active"):
        if field in changes:
            setattr(user, field, changes[field])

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
