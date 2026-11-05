import uuid

from app.db import SessionLocal
from app.models import Run
from app.workers.celery_app import celery_app


@celery_app.task(name="launchpad.ping")
def ping() -> str:
    """Smoke-test task: `celery -A app.workers.celery_app call launchpad.ping`."""
    return "pong"


@celery_app.task(name="launchpad.preflight", acks_late=True)
def preflight(run_id: str) -> str:
    from app.services import preflight as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_preflight(run_id: uuid.UUID) -> str:
    """Queue a preflight run. Returns the Celery task id. Patched in tests."""
    result = preflight.apply_async(args=[str(run_id)], retry=False)
    return result.id


@celery_app.task(name="launchpad.deploy", acks_late=False)
def deploy_run(run_id: str) -> str:
    """Plan (check mode) or execute (approved) run. Not acks_late: never re-run an install twice."""
    from app.services import deploy as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_deploy(run_id: uuid.UUID) -> str:
    """Queue a plan/execute run. Returns the Celery task id. Patched in tests."""
    result = deploy_run.apply_async(args=[str(run_id)], retry=False)
    return result.id


@celery_app.task(name="launchpad.verify", acks_late=True)
def verify_run(run_id: str) -> str:
    """Post-install verification. Read-only, so it is safe to retry."""
    from app.services import verify as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_verify(run_id: uuid.UUID) -> str:
    """Queue a verify run. Returns the Celery task id. Patched in tests."""
    result = verify_run.apply_async(args=[str(run_id)], retry=False)
    return result.id
