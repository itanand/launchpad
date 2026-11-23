from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "launchpad",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.workers.tasks"],
)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    timezone="UTC",
    broker_connection_retry_on_startup=True,
    # Phase 8: refresh cloud prices once a day (run `celery beat`, see docker-compose).
    beat_schedule={
        "refresh-pricing-daily": {"task": "launchpad.refresh_pricing", "schedule": 24 * 3600, "kwargs": {"only_stale": True}},
        # Phase 10: hourly metric rollups + retention purge.
        "monitoring-maintenance-hourly": {"task": "launchpad.monitoring_maintenance", "schedule": 3600},
        # Phase 10 alerts: evaluate every rule, open/update/resolve incidents, queue notifications.
        "evaluate-alerts-minutely": {"task": "launchpad.evaluate_alerts", "schedule": 60, "options": {"expires": 55}},
        # Phase 19D: certificate checks and scheduled security scans.
        "security-daily": {"task": "launchpad.security_daily", "schedule": 24 * 3600},
    },
)
