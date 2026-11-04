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
