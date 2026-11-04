from app.workers.celery_app import celery_app


@celery_app.task(name="launchpad.ping")
def ping() -> str:
    """Smoke-test task: `celery -A app.workers.celery_app call launchpad.ping`."""
    return "pong"
