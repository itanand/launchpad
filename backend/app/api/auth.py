from fastapi import APIRouter, HTTPException, Request, Response, status
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.deps import CurrentUser, DbSession, OptionalUser
from app.core.security import create_access_token, dummy_verify, verify_password
from app.models import User
from app.models.base import utcnow
from app.schemas.user import LoginRequest, LoginResponse, UserOut
from app.services import audit
from app.services.audit import AuditAction

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest, request: Request, response: Response, db: DbSession):
    email = body.email.lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email))

    if user is None:
        dummy_verify()
        ok = False
    else:
        ok = verify_password(body.password, user.hashed_password) and user.is_active

    if not ok:
        audit.record(
            db,
            AuditAction.LOGIN_FAILED,
            actor=user,
            actor_email=email,
            details={"reason": "inactive" if user and not user.is_active else "bad_credentials"},
            request=request,
        )
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    user.last_login_at = utcnow()
    audit.record(db, AuditAction.LOGIN_SUCCESS, actor=user, request=request)
    db.commit()

    settings = get_settings()
    token = create_access_token(str(user.id), user.role.value)
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.access_token_expire_minutes * 60,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return LoginResponse(user=UserOut.model_validate(user), access_token=token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(user: OptionalUser, request: Request, response: Response, db: DbSession):
    if user is not None:
        audit.record(db, AuditAction.LOGOUT, actor=user, request=request)
        db.commit()
    response.delete_cookie(get_settings().session_cookie_name, path="/")


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser):
    return user
