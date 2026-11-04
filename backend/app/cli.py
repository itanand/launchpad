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


def reveal_secret(site_name: str, name: str, operator: str) -> int:
    """Print one deployment credential to this terminal. Audited. Never exposed via the web UI."""
    from app.models import Deployment, Secret  # noqa: PLC0415
    from app.services import secrets as secret_svc  # noqa: PLC0415

    with SessionLocal() as db:
        deps = db.scalars(select(Deployment).where(Deployment.site_name == site_name)).all()
        if len(deps) != 1:
            print(f"Expected exactly one deployment for {site_name}, found {len(deps)}.", file=sys.stderr)
            return 1
        secret = db.scalar(select(Secret).where(Secret.deployment_id == deps[0].id, Secret.name == name))
        if secret is None:
            names = [s.name for s in db.scalars(select(Secret).where(Secret.deployment_id == deps[0].id))]
            print(f"No secret '{name}'. Available: {', '.join(names) or 'none (run a plan first)'}", file=sys.stderr)
            return 1
        value = secret_svc.read(db, secret, purpose=f"cli reveal by {operator}")
        db.commit()
        print(value)
        return 0


COMMANDS = {"ensure-admin": ensure_admin, "reveal-secret": reveal_secret}
USAGE = """Usage:
  python -m app.cli ensure-admin
  python -m app.cli reveal-secret <site-name> <mariadb_root_password|site_admin_password> <your-name>"""


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        print(USAGE, file=sys.stderr)
        return 2
    if argv[0] == "reveal-secret":
        if len(argv) != 4:
            print(USAGE, file=sys.stderr)
            return 2
        return reveal_secret(*argv[1:])
    return COMMANDS[argv[0]]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
