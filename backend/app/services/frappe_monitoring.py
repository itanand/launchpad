"""Frappe-specific monitoring (Phase 10): what the agent's Frappe probe reports, stored and judged.

The probe (ansible/roles/monitoring/files/lp_frappe_probe.py) runs every
MONITORING_FRAPPE_INTERVAL_SECONDS on the primary app server and reports: sites and installed apps
with versions, scheduler state and last run, Error Log counts and latest entries, failed scheduled
jobs, and for the bench the RQ queues, workers, failed jobs and long-running jobs.

Health rules (fixed here; configurable thresholds and alerts come with "Alerts and incidents"):
- Scheduler: fail if disabled/inactive or the last scheduled job ran > 30 min ago (warn in maintenance mode).
- Workers: fail if none; warn if any is suspended.
- Backlog: warn > 100 queued jobs, fail > 500.
- Failed jobs: warn if any failed RQ jobs or failed scheduled jobs in the last day.
- Long-running jobs: warn if any job has run > 10 min.
- Errors: warn on any Error Log entry in the last hour, fail at 50 or more.
- Freshness: warn if the probe hasn't reported for 3 intervals.
All text from the servers (job names, error lines) passes the log masker before it's stored.
"""

import re
import uuid
from datetime import datetime, timedelta

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, object_session

from app.models.base import utcnow
from app.models.frappe_monitoring import FrappeBench, FrappeSample, FrappeSite, FrappeVersionEvent
from app.models.monitoring import MonitoringAgent
from app.services import integrations
from app.services.masking import Masker

SCHEDULER_STALE = timedelta(minutes=30)
BACKLOG_WARN, BACKLOG_FAIL = 100, 500
ERRORS_FAIL = 50
OK, WARN, FAIL, UNKNOWN = "ok", "warn", "fail", "unknown"
_mask = Masker()


def _t(v, n: int = 300) -> str:
    return _mask(str(v or ""))[:n]


# --------------------------------------------------------------------------- validation (lenient but bounded)


class App(BaseModel):
    app: str = Field(max_length=64)
    version: str = Field(default="", max_length=64)
    branch: str = Field(default="", max_length=128)


class SiteReport(BaseModel):
    site: str = Field(max_length=255)
    apps: list[App] = Field(default_factory=list, max_length=60)
    scheduler: dict = Field(default_factory=dict)
    error_log: dict = Field(default_factory=dict)
    scheduled_job_failures: dict = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list, max_length=20)
    backups: dict = Field(default_factory=dict)
    usage: dict = Field(default_factory=dict)  # probe 1.3.0 (Phase 21)


class ProbeReport(BaseModel):
    probe_version: str = Field(default="", max_length=32)
    collected_at: datetime | None = None
    sites: list[SiteReport] = Field(default_factory=list, max_length=100)
    queues: list[dict] = Field(default_factory=list, max_length=50)
    workers: list[dict] = Field(default_factory=list, max_length=200)
    failed_jobs: list[dict] = Field(default_factory=list, max_length=50)
    long_running: list[dict] = Field(default_factory=list, max_length=50)
    errors: list[str] = Field(default_factory=list, max_length=20)


def version_key(v: str | None) -> tuple:
    """15.10.2 > 15.9.0: compare the numeric parts, not the text."""
    return tuple(int(x) for x in re.findall(r"\d+", v or ""))


def change_note(old: str | None, new: str | None) -> str:
    if old is None:
        return "installed"
    if new is None:
        return "removed"
    return "upgraded" if version_key(new) > version_key(old) else "downgraded" if version_key(new) < version_key(old) else "changed"


def _int(v) -> int:
    try:
        return max(0, int(v))
    except (TypeError, ValueError):
        return 0


def _job(j: dict) -> dict:
    return {"id": _t(j.get("id"), 64), "queue": _t(j.get("queue"), 128), "method": _t(j.get("method"), 200),
            "site": _t(j.get("site"), 255), "enqueued_at": _t(j.get("enqueued_at"), 40) or None,
            "started_at": _t(j.get("started_at"), 40) or None, "ended_at": _t(j.get("ended_at"), 40) or None,
            "running_seconds": _int(j.get("running_seconds")) if j.get("running_seconds") is not None else None,
            "error": _t(j.get("error"))}


def _worker(w: dict) -> dict:
    return {"name": _t(w.get("name"), 200), "state": _t(w.get("state"), 32),
            "queues": [_t(q, 128) for q in (w.get("queues") or [])[:10]],
            "current_job": _t(w.get("current_job"), 200) or None, "last_heartbeat": _t(w.get("last_heartbeat"), 40) or None}


def _scheduler(s: dict) -> dict:
    return {"disabled": bool(s.get("disabled")), "inactive": bool(s.get("inactive")),
            "last_run_at": _t(s.get("last_run_at"), 40) or None, "maintenance_mode": bool(s.get("maintenance_mode")),
            "paused": bool(s.get("paused"))} if s else {}


def _error_log(e: dict) -> dict:
    if not e:
        return {}
    return {"last_hour": _int(e.get("last_hour")), "last_day": _int(e.get("last_day")),
            "latest": [{"name": _t(x.get("name"), 64), "at": _t(x.get("at"), 40), "method": _t(x.get("method"), 200),
                        "error": _t(x.get("error"))} for x in (e.get("latest") or [])[:5]]}


def _job_failures(f: dict) -> dict:
    if not f:
        return {}
    return {"last_day": _int(f.get("last_day")),
            "latest": [{"job": _t(x.get("job"), 200), "at": _t(x.get("at"), 40), "error": _t(x.get("error"))}
                       for x in (f.get("latest") or [])[:5]]}


# --------------------------------------------------------------------------- ingestion


def ingest(db: Session, agent: MonitoringAgent, raw: dict) -> dict:
    """Store one probe result for the agent's server. Returns {"sites": n} or raises ValueError."""
    try:
        rep = ProbeReport.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(f"Bad Frappe probe report: {exc.errors()[0]['msg']}") from None
    now = utcnow()
    at = rep.collected_at or now
    if at.tzinfo is None:
        at = at.replace(tzinfo=now.tzinfo)
    if at > now + timedelta(minutes=5) or at < now - timedelta(days=1):
        at = now
    server = agent.server
    bench = db.scalar(select(FrappeBench).where(FrappeBench.server_id == server.id))
    if bench is None:
        bench = FrappeBench(server_id=server.id, deployment_id=server.deployment_id)
        db.add(bench)
    bench.collected_at, bench.probe_version = at, rep.probe_version or None
    bench.queues = [{"name": _t(q.get("name"), 128), "queued": _int(q.get("queued")), "running": _int(q.get("running")),
                     "failed": _int(q.get("failed"))} for q in rep.queues]
    bench.workers = [_worker(w) for w in rep.workers]
    bench.failed_jobs = [_job(j) for j in rep.failed_jobs]
    bench.long_running = [_job(j) for j in rep.long_running]
    bench.errors = [_t(e) for e in rep.errors]

    errors_hour = 0
    for s in rep.sites:
        site = db.scalar(select(FrappeSite).where(FrappeSite.deployment_id == server.deployment_id, FrappeSite.site_name == s.site))
        if site is None:
            site = FrappeSite(deployment_id=server.deployment_id, site_name=s.site, first_seen_at=now, apps=[])
            db.add(site)
            db.flush()
        site.server_id, site.collected_at, site.errors = server.id, at, [_t(e) for e in s.errors]
        if s.apps:  # a failed connect reports no apps: keep the last known ones
            new = {a.app: a.version for a in s.apps}
            old = {a["app"]: a.get("version") for a in (site.apps or [])}
            if site.apps:  # the first sighting isn't a "change"
                for app in sorted(set(new) | set(old)):
                    if new.get(app) != old.get(app):
                        db.add(FrappeVersionEvent(site_id=site.id, app=app, old_version=old.get(app), new_version=new.get(app), at=at,
                                                  note=change_note(old.get(app) if app in old else None,
                                                                   new.get(app) if app in new else None)))
            site.apps = [a.model_dump() for a in s.apps]
            site.frappe_version, site.erpnext_version = new.get("frappe") or None, new.get("erpnext") or None
        if s.scheduler:
            site.scheduler = _scheduler(s.scheduler)
        if s.error_log:
            site.error_log = _error_log(s.error_log)
            errors_hour += site.error_log.get("last_hour", 0)
        if s.scheduled_job_failures:
            site.scheduled_job_failures = _job_failures(s.scheduled_job_failures)
        if s.usage:
            site.usage = {k: _int(s.usage.get(k)) for k in ("users", "active_users_30d", "db_bytes", "files_bytes")
                          if s.usage.get(k) is not None}
        if s.backups:
            from app.services import backups  # noqa: PLC0415 (backups imports this module)

            try:
                backups.ingest_site(db, site, s.backups, now)
            except ValueError as exc:  # one malformed section must not lose the rest of the probe
                site.errors = [*site.errors, _t(exc)]

    db.add(FrappeSample(
        server_id=server.id, collected_at=at,
        queued=sum(q["queued"] for q in bench.queues), running=sum(q["running"] for q in bench.queues),
        failed=sum(q["failed"] for q in bench.queues), workers=len(bench.workers),
        busy_workers=sum(1 for w in bench.workers if w["state"] == "busy"), long_running=len(bench.long_running),
        errors_last_hour=errors_hour,
    ))
    return {"sites": len(rep.sites)}


# --------------------------------------------------------------------------- health


def interval(db: Session, client_id: uuid.UUID | None) -> int:
    try:
        return int(integrations.value(db, "MONITORING_FRAPPE_INTERVAL_SECONDS", client_id) or 300)
    except ValueError:
        return 300


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=utcnow().tzinfo)


def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=utcnow().tzinfo)


def check(cid: str, label: str, status: str, detail: str) -> dict:
    return {"id": cid, "label": label, "status": status, "detail": detail}


def bench_checks(bench: FrappeBench | None, probe_interval: int, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    if bench is None or bench.collected_at is None:
        return [check("freshness", "Frappe data", UNKNOWN, "The Frappe probe hasn't reported yet")]
    out = []
    age = (now - _aware(bench.collected_at)).total_seconds()
    out.append(check("freshness", "Frappe data", OK if age <= 3 * probe_interval else WARN,
                     f"Probed {int(age // 60)} min ago" if age >= 60 else "Probed just now"))
    workers = bench.workers or []
    suspended = [w["name"] for w in workers if w.get("state") == "suspended"]
    if not workers:
        out.append(check("workers", "Background workers", FAIL, "No RQ workers are running"))
    elif suspended:
        out.append(check("workers", "Background workers", WARN, f"Suspended: {', '.join(suspended[:5])}"))
    else:
        busy = sum(1 for w in workers if w.get("state") == "busy")
        out.append(check("workers", "Background workers", OK, f"{len(workers)} workers, {busy} busy"))
    queued = sum(q.get("queued", 0) for q in bench.queues or [])
    worst = max(bench.queues or [{"name": "-", "queued": 0}], key=lambda q: q.get("queued", 0))
    status = FAIL if queued > BACKLOG_FAIL else WARN if queued > BACKLOG_WARN else OK
    out.append(check("backlog", "Queue backlog", status,
                     f"{queued} jobs waiting" + (f" (most in {worst['name']}: {worst['queued']})" if queued else "")))
    failed = sum(q.get("failed", 0) for q in bench.queues or [])
    out.append(check("failed_jobs", "Failed background jobs", WARN if failed else OK,
                     f"{failed} in the failed registry" if failed else "None"))
    long = bench.long_running or []
    out.append(check("long_running", "Long-running jobs", WARN if long else OK,
                     f"{len(long)} running over 10 min; longest {long[0].get('method')} ({(long[0].get('running_seconds') or 0) // 60} min)"
                     if long else "None"))
    if bench.errors:
        out.append(check("probe", "Probe", WARN, "; ".join(bench.errors)[:300]))
    return out


def site_checks(site: FrappeSite, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    out = []
    sch = site.scheduler or {}
    if not sch:
        out.append(check("scheduler", "Scheduler", UNKNOWN, "Not reported"))
    elif sch.get("maintenance_mode"):
        out.append(check("scheduler", "Scheduler", WARN, "Site is in maintenance mode"))
    elif sch.get("disabled") or sch.get("inactive") or sch.get("paused"):
        out.append(check("scheduler", "Scheduler", FAIL, f"Scheduler is {'paused' if sch.get('paused') else 'disabled'}. "
                         f"Run: bench --site {site.site_name} enable-scheduler"))
    else:
        last = _parse(sch.get("last_run_at"))
        if last is None:
            out.append(check("scheduler", "Scheduler", WARN, "Enabled, but no scheduled job has run yet"))
        elif now - last > SCHEDULER_STALE:
            out.append(check("scheduler", "Scheduler", FAIL, f"Enabled, but the last scheduled job ran {int((now - last).total_seconds() // 60)} min ago"))
        else:
            out.append(check("scheduler", "Scheduler", OK, f"Last job ran {max(0, int((now - last).total_seconds() // 60))} min ago"))
    el = site.error_log or {}
    hour = el.get("last_hour")
    if hour is None:
        out.append(check("errors", "Application errors", UNKNOWN, "Not reported"))
    else:
        out.append(check("errors", "Application errors", FAIL if hour >= ERRORS_FAIL else WARN if hour else OK,
                         f"{hour} in the last hour, {el.get('last_day', 0)} in the last day"))
    jf = (site.scheduled_job_failures or {}).get("last_day")
    if jf is not None:
        out.append(check("scheduled_failures", "Failed scheduled jobs", WARN if jf else OK, f"{jf} in the last day"))
    if site.errors:
        out.append(check("probe", "Probe", WARN, "; ".join(site.errors)[:300]))
    return out


def overall(checks: list[dict]) -> str:
    states = {c["status"] for c in checks}
    return FAIL if FAIL in states else WARN if WARN in states else UNKNOWN if states <= {UNKNOWN} else OK


# --------------------------------------------------------------------------- views + retention


def site_out(site: FrappeSite, bench: FrappeBench | None, probe_interval: int) -> dict:
    from app.services import backups  # noqa: PLC0415 (backups imports this module)

    checks = site_checks(site) + bench_checks(bench, probe_interval)
    return {"id": str(site.id), "site_name": site.site_name, "deployment_id": str(site.deployment_id),
            "server_id": str(site.server_id) if site.server_id else None, "first_seen_at": site.first_seen_at,
            "collected_at": site.collected_at, "apps": site.apps, "frappe_version": site.frappe_version,
            "erpnext_version": site.erpnext_version, "scheduler": site.scheduler, "error_log": site.error_log,
            "scheduled_job_failures": site.scheduled_job_failures, "checks": checks, "status": overall(checks),
            "backup": backups.site_view(object_session(site), site)}


def latest_bench(benches: list[FrappeBench]) -> FrappeBench | None:
    """The most recently probed bench (a deployment normally has one: its primary app server)."""
    probed = [b for b in benches if b.collected_at is not None]
    return max(probed, key=lambda b: _aware(b.collected_at)) if probed else (benches[0] if benches else None)


def bench_out(bench: FrappeBench) -> dict:
    return {"server_id": str(bench.server_id), "collected_at": bench.collected_at, "probe_version": bench.probe_version,
            "queues": bench.queues, "workers": bench.workers, "failed_jobs": bench.failed_jobs,
            "long_running": bench.long_running, "errors": bench.errors}


def purge(db: Session, before: datetime, server_ids: list) -> int:
    r = db.execute(delete(FrappeSample).where(FrappeSample.server_id.in_(server_ids), FrappeSample.collected_at < before)
                   .execution_options(synchronize_session=False))
    return r.rowcount or 0
