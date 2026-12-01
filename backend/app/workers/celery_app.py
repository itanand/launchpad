from celery import Celery
from celery.signals import worker_ready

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
        # Phase 20: scheduled exposure scans (hourly check for due schedules), GeoIP refresh and Shield scores.
        "shield-hourly": {"task": "launchpad.shield_hourly", "schedule": 3600, "options": {"expires": 3500}},
        "shield-daily": {"task": "launchpad.shield_daily", "schedule": 24 * 3600},
        # Phase 21: uptime of every Launchpad-installed site, for the client dashboard.
        "site-uptime-5min": {"task": "launchpad.site_uptime", "schedule": 300, "options": {"expires": 290}},
    },
)


@worker_ready.connect
def _on_worker_ready(sender=None, **_):  # pragma: no cover - needs a running worker
    """Phase 20A: fetch the GeoIP files at start when they're missing or old (the daily beat task first fires a day
    after beat starts). Only downloads when needed; a failure just leaves lookups empty until the next try."""
    try:
        sender.app.send_task("launchpad.geoip_refresh")
    except Exception:  # noqa: BLE001
        pass
