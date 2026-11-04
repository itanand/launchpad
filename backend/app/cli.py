"""Management commands: `python -m app.cli ensure-admin`."""

import sys

from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import hash_password
from app.db import SessionLocal
from app.models import User, UserRole
from app.services import audit
from app.services.audit import AuditAction


def ensure_admin() -> int:
    settings = get_settings()
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.role == UserRole.admin)):
            print("Admin user already exists; nothing to do.")
            return 0
        if not settings.first_admin_email or not settings.first_admin_password:
            print("No admin exists and FIRST_ADMIN_EMAIL / FIRST_ADMIN_PASSWORD are not set.")
            return 0
        if len(settings.first_admin_password) < 12:
            print("FIRST_ADMIN_PASSWORD must be at least 12 characters.", file=sys.stderr)
            return 1
        user = User(
            email=settings.first_admin_email.lower(),
            full_name=settings.first_admin_name,
            hashed_password=hash_password(settings.first_admin_password),
            role=UserRole.admin,
        )
        db.add(user)
        db.flush()
        audit.record(
            db,
            AuditAction.USER_CREATED,
            target_type="user",
            target_id=str(user.id),
            details={"email": user.email, "role": "admin", "source": "bootstrap"},
        )
        db.commit()
        print(f"Created admin user {user.email}.")
        return 0


COMMANDS = {"ensure-admin": ensure_admin}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in COMMANDS:
        print(f"Usage: python -m app.cli [{' | '.join(COMMANDS)}]", file=sys.stderr)
        return 2
    return COMMANDS[argv[0]]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
