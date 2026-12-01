import os
import tempfile
from pathlib import Path

# Configure the app before it's imported. Tests use a throwaway SQLite file;
# set TEST_DATABASE_URL to run the suite against PostgreSQL instead.
_tmpdir = tempfile.mkdtemp(prefix="launchpad-tests-")
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", f"sqlite:///{Path(_tmpdir, 'test.db').as_posix()}"
)
os.environ["JWT_SECRET_KEY"] = "test-jwt-secret-key-that-is-long-enough-123456"
os.environ["SECRETS_ENCRYPTION_KEY"] = "Jj6m6x6Hk3o0bJz3m6vN9o3pZ0bq0hY9d1Pq3c9K0eE="
os.environ["APP_ENV"] = "test"
os.environ["FIRST_ADMIN_EMAIL"] = ""
os.environ["FIRST_ADMIN_PASSWORD"] = ""
# Most tests sign admins in without 2FA; the Phase 17 tests turn the requirement on explicitly.
os.environ["REQUIRE_ADMIN_2FA"] = "false"
os.environ["REQUIRE_CLIENT_ADMIN_2FA"] = "false"
# Phase 20: GeoIP files in a throwaway folder (tests write their own), never downloaded.
os.environ["GEOIP_DIR"] = str(Path(_tmpdir, "geoip"))
os.environ["GEOIP_DOWNLOAD"] = "false"

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core.security import hash_password  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base, User, UserRole  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parents[1]
PASSWORD = "correct-horse-battery"


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", os.environ["DATABASE_URL"])
    return cfg


@pytest.fixture(scope="session", autouse=True)
def _migrated_db():
    command.upgrade(alembic_config(), "head")
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def _clean_tables():
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture(autouse=True)
def _no_real_queue(monkeypatch):
    """Never talk to a real broker in tests. Queued verify runs are recorded, not executed."""
    from app.workers import tasks

    queued: list = []
    monkeypatch.setattr(tasks, "enqueue_verify", lambda run_id: queued.append(run_id) or "verify-task")
    monkeypatch.setattr(tasks, "enqueue_notification", lambda incident_id, kind: "notify-task")
    monkeypatch.setattr(tasks, "enqueue_infra", lambda run_id: queued.append(run_id) or "infra-task")
    monkeypatch.setattr(tasks, "enqueue_investigation", lambda inv_id: queued.append(inv_id) or "investigate-task")
    monkeypatch.setattr(tasks, "enqueue_exposure_scan", lambda scan_id: queued.append(scan_id) or "scan-task")
    monkeypatch.setattr(tasks, "enqueue_code_check_repo", lambda *a: queued.append(a) or "check-task")
    monkeypatch.setattr(tasks, "enqueue_new_location_email", lambda *a: queued.append(("new_location",) + a) or "mail-task")
    return queued


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _make_user(db, email: str, role: UserRole, active: bool = True) -> User:
    user = User(
        email=email,
        full_name=email.split("@")[0],
        hashed_password=hash_password(PASSWORD),
        role=role,
        is_active=active,
    )
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def admin(db):
    return _make_user(db, "admin@8848digital.com", UserRole.admin)


@pytest.fixture
def engineer(db):
    return _make_user(db, "engineer@8848digital.com", UserRole.engineer)


@pytest.fixture
def make_user(db):
    return lambda email, role=UserRole.engineer, active=True: _make_user(db, email, role, active)


def login(client: TestClient, email: str, password: str = PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def auth_headers(client: TestClient, email: str) -> dict:
    resp = login(client, email)
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}
