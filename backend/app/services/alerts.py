"""Alerts and incidents (Phase 10).

Every minute (Celery beat `launchpad.evaluate_alerts`) the rules below are evaluated against the data the
agents, the Frappe probe and the backup checker already store. Each rule yields, per target, one of:

- firing (warning or critical): opens an incident, or updates the open one for the same fingerprint;
- ok: resolves the open incident automatically;
- unknown (no fresh data): leaves any open incident as it is.

A fingerprint is `rule:kind:id` (e.g. `cpu:server:<uuid>`, `service_down:server:<uuid>:redis`).
Deduplication: there is at most one unresolved incident per fingerprint; repeated firing only counts
occurrences and refreshes the latest value and evidence. A problem that comes back within REOPEN_WINDOW
of being resolved reopens that incident instead of opening a new one (flapping). An open incident whose
rule is disabled, or whose target is gone (server removed, agent revoked), is resolved with that reason.

Thresholds are per rule, for all clients or one client (a client row replaces the all-clients row);
missing rows mean the defaults in RULES. Notifications (email, Slack) go out after commit, see notify.py.
"""

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Deployment, Server, User
from app.models.alerting import AlertRuleSetting, Incident, IncidentEvent
from app.models.base import utcnow
from app.models.frappe_monitoring import FrappeBench, FrappeSite
from app.models.monitoring import MetricSample, MonitoringAgent
from app.services import audit
from app.services.audit import AuditAction

WARNING, CRITICAL = "warning", "critical"
SEVERITY_RANK = {None: 0, WARNING: 1, CRITICAL: 2}
REOPEN_WINDOW = timedelta(minutes=30)
MAX_WINDOW = 60
EVIDENCE_POINTS = 30
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Rule:
    key: str
    label: str
    group: str            # Server, Frappe, Backups
    unit: str             # %, min, jobs, errors, "" (state rules)
    help: str
    warn: float | None = None
    crit: float | None = None
    window: int | None = None    # minutes; None = the rule has no window
    thresholds: bool = True      # False: a state rule (warn/crit not editable)
    warn_enabled: bool = True
    max_value: float | None = None


RULES: list[Rule] = [
    Rule("agent_heartbeat", "Agent not reporting", "Server", "min",
         "Minutes since the agent's last report. A server whose agent never reported isn't alerted.", 5, 15),
    Rule("cpu", "CPU usage", "Server", "%", "Average CPU over the window.", 85, 95, 10, max_value=100),
    Rule("memory", "Memory usage", "Server", "%", "Average memory used over the window.", 90, 97, 10, max_value=100),
    Rule("disk", "Disk usage", "Server", "%", "Root filesystem used, latest sample.", 80, 90, max_value=100),
    Rule("service_down", "Service down", "Server", "",
         "MariaDB, Redis, Nginx or Supervisor reported down in every sample over the window. Always critical.",
         window=3, thresholds=False),
    Rule("frappe_probe", "Frappe probe not reporting", "Frappe", "min",
         "Minutes since the Frappe probe on the primary app server last reported.", 20, 60),
    Rule("workers", "Background workers", "Frappe", "",
         "Critical when no RQ worker runs; warning when a worker is suspended.", thresholds=False),
    Rule("queue_backlog", "Queue backlog", "Frappe", "jobs", "Jobs waiting in all RQ queues.", 100, 500),
    Rule("failed_jobs", "Failed background jobs", "Frappe", "jobs",
         "Jobs in RQ's failed registry (they stay there until cleared).", 25, None),
    Rule("long_running", "Long-running jobs", "Frappe", "jobs", "Jobs running longer than 10 minutes.", 1, 5),
    Rule("scheduler", "Scheduler", "Frappe", "min",
         "Minutes since the last scheduled job ran. Disabled or paused is critical, maintenance mode a warning.", 30, 60),
    Rule("app_errors", "Application errors", "Frappe", "errors", "Error Log entries in the last hour.", 10, 50),
    Rule("scheduled_job_failures", "Failed scheduled jobs", "Frappe", "jobs", "Failed scheduled jobs in the last day.", 3, None),
    Rule("backups", "Backups", "Backups", "",
         "A failing backup check (age, empty file, integrity, offsite copy, last run, restore test) is critical; "
         "a warning check opens a warning only when warnings are on.", thresholds=False, warn_enabled=False),
    # Phase 19D: from the agent's hourly security facts, the daily certificate check and the security scans.
    Rule("security_updates", "Security updates pending", "Security", "days",
         "Days since the server first had security updates waiting. Patch through an approved patch run.", 7, 30),
    Rule("db_public", "Database or Redis public", "Security", "",
         "MariaDB or Redis reachable from the internet (agent facts). Always critical.", thresholds=False),
    Rule("cert_expiry", "Certificate expiring", "Security", "",
         "Site certificate checked daily: warning at 14 days or fewer, critical at 3 or fewer or when the check fails.",
         thresholds=False),
    Rule("failed_logins", "Failed SSH logins", "Security", "attempts", "Failed SSH logins in the last hour.", 100, 1000),
    Rule("security_regression", "Security check regressed", "Security", "",
         "A check that passed in an earlier scan fails in the latest one.", thresholds=False),
    # Phase 20B: the latest external exposure scan of each in-scope IP.
    Rule("exposure", "Unexpected open port", "Security", "",
         "From the latest external port scan: a database, Redis or similar port open to the internet is critical; any "
         "other port the server shouldn't expose is a warning. Resolves when a later scan finds it closed.",
         thresholds=False),
    Rule("app_down", "Hosted app down", "Hosting", "",
         "A live hosted app's container isn't running or its health check fails (checked every 5 minutes on the "
         "hosting server). Always critical.", thresholds=False),
    Rule("app_memory", "Hosted app memory", "Hosting", "%", "Memory used by a hosted app, as a share of its limit.", 85, 95,
         max_value=100),
    # Phase 21: a client's self-service request (launch, app, delete, backup) that failed. Always critical: the client
    # is waiting. Resolves when an engineer retries it successfully or closes it.
    Rule("portal_request", "Client portal request failed", "Portal", "",
         "A site launch, app addition, site deletion or backup a client asked for in the portal failed.", thresholds=False),
]
BY_KEY = {r.key: r for r in RULES}


class AlertError(Exception):
    pass


# --------------------------------------------------------------------------- settings


def _defaults(rule: Rule) -> dict:
    return {"enabled": True, "warn_enabled": rule.warn_enabled, "warn": rule.warn, "crit": rule.crit, "window_minutes": rule.window}


def _row_values(row: AlertRuleSetting) -> dict:
    return {"enabled": row.enabled, "warn_enabled": row.warn_enabled, "warn": row.warn, "crit": row.crit,
            "window_minutes": row.window_minutes}


class Settings:
    """All rule settings, loaded once per evaluation."""

    def __init__(self, db: Session):
        self.rows: dict[tuple, AlertRuleSetting] = {(r.client_id, r.rule): r for r in db.scalars(select(AlertRuleSetting))}

    def resolve(self, key: str, client_id: uuid.UUID | None) -> tuple[dict, str]:
        rule = BY_KEY[key]
        if client_id is not None and (client_id, key) in self.rows:
            return _row_values(self.rows[(client_id, key)]), "client"
        if (None, key) in self.rows:
            return _row_values(self.rows[(None, key)]), "all clients"
        return _defaults(rule), "default"

    def get(self, key: str, client_id: uuid.UUID | None) -> dict:
        return self.resolve(key, client_id)[0]


def describe(db: Session, client_id: uuid.UUID | None) -> list[dict]:
    st = Settings(db)
    out = []
    for r in RULES:
        values, source = st.resolve(r.key, client_id)
        here = (client_id, r.key) in st.rows
        out.append({"key": r.key, "label": r.label, "group": r.group, "unit": r.unit, "help": r.help,
                    "thresholds": r.thresholds, "has_window": r.window is not None, "max_value": r.max_value,
                    "defaults": _defaults(r), "effective": values, "source": source, "set_here": here,
                    "updated_at": st.rows[(client_id, r.key)].updated_at if here else None})
    return out


def _validate(rule: Rule, v: dict) -> dict:
    out = {"enabled": bool(v.get("enabled", True)), "warn_enabled": bool(v.get("warn_enabled", rule.warn_enabled))}
    for k in ("warn", "crit"):
        raw = v.get(k) if rule.thresholds else getattr(rule, k)
        if raw in (None, ""):
            out[k] = None
            continue
        try:
            num = float(raw)
        except (TypeError, ValueError):
            raise AlertError(f"{rule.label}: {k} must be a number") from None
        if num < 0 or (rule.max_value is not None and num > rule.max_value):
            raise AlertError(f"{rule.label}: {k} must be between 0 and {rule.max_value or 'any'}")
        out[k] = num
    if rule.thresholds and out["enabled"]:
        if out["crit"] is None and (out["warn"] is None or not out["warn_enabled"]):
            raise AlertError(f"{rule.label}: set a critical threshold, a warning threshold, or turn the rule off")
        if out["warn"] is not None and out["crit"] is not None and out["warn"] > out["crit"]:
            raise AlertError(f"{rule.label}: the warning threshold must not be above the critical one")
    if rule.window is not None:
        try:
            w = int(v.get("window_minutes") or rule.window)
        except (TypeError, ValueError):
            raise AlertError(f"{rule.label}: window must be a whole number of minutes") from None
        if not 1 <= w <= MAX_WINDOW:
            raise AlertError(f"{rule.label}: window must be 1-{MAX_WINDOW} minutes")
        out["window_minutes"] = w
    else:
        out["window_minutes"] = None
    return out


def update(db: Session, client_id: uuid.UUID | None, values: dict[str, dict | None], actor: User, request=None) -> list[str]:
    """Set (dict) or reset to inherited (None) rule settings in one scope. Audited with before/after."""
    st = Settings(db)
    changes = []
    for key, v in values.items():
        rule = BY_KEY.get(key)
        if rule is None:
            raise AlertError(f"Unknown rule {key}")
        row = st.rows.get((client_id, key))
        before = _row_values(row) if row else None
        if v is None:
            if row is not None:
                db.delete(row)
                changes.append({"rule": key, "before": before, "after": None})
            continue
        # Fields left out keep their current effective value in this scope.
        clean = _validate(rule, {**st.get(key, client_id), **v})
        if before == clean:
            continue
        if row is None:
            row = AlertRuleSetting(client_id=client_id, rule=key)
            db.add(row)
        for k, val in clean.items():
            setattr(row, k, val)
        row.updated_by_id = actor.id
        changes.append({"rule": key, "before": before, "after": clean})
    if changes:
        db.flush()
        audit.record(db, AuditAction.ALERT_RULES_UPDATED, actor=actor, target_type="client" if client_id else "alert_rules",
                     target_id=str(client_id) if client_id else None,
                     details={"scope": "client" if client_id else "all clients", "changes": changes}, request=request)
    return [c["rule"] for c in changes]


# --------------------------------------------------------------------------- findings


@dataclass
class Finding:
    fingerprint: str
    rule: str
    state: str                  # firing | ok | unknown
    target: str
    client_id: uuid.UUID | None
    deployment_id: uuid.UUID | None = None
    server_id: uuid.UUID | None = None
    site_id: uuid.UUID | None = None
    severity: str | None = None
    title: str = ""
    detail: str = ""
    value: float | None = None
    threshold: float | None = None
    evidence: dict = field(default_factory=dict)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=utcnow().tzinfo)


def level(value: float | None, cfg: dict) -> tuple[str | None, float | None]:
    """(severity, threshold crossed) for a higher-is-worse value."""
    if value is None:
        return None, None
    if cfg.get("crit") is not None and value >= cfg["crit"]:
        return CRITICAL, cfg["crit"]
    if cfg.get("warn_enabled") and cfg.get("warn") is not None and value >= cfg["warn"]:
        return WARNING, cfg["warn"]
    return None, None


def _fmt(v: float | None, unit: str) -> str:
    if v is None:
        return "?"
    n = f"{v:.0f}" if abs(v) >= 10 or v == int(v) else f"{v:.1f}"
    return f"{n}%" if unit == "%" else f"{n} {unit}".strip()


def _threshold_finding(base: dict, rule: Rule, cfg: dict, value: float | None, title: str, detail: str, evidence: dict) -> Finding:
    if value is None:
        return Finding(state="unknown", **base)
    sev, thr = level(value, cfg)
    return Finding(state="firing" if sev else "ok", severity=sev, value=round(value, 2), threshold=thr,
                   title=title.format(v=_fmt(value, rule.unit)), detail=detail, evidence=evidence, **base)


def _server_findings(db: Session, st: Settings, now: datetime) -> list[Finding]:
    agents = db.scalars(select(MonitoringAgent).where(MonitoringAgent.status == "active")
                        .options(selectinload(MonitoringAgent.server).selectinload(Server.deployment))).all()
    if not agents:
        return []
    ids = [a.server_id for a in agents]
    rows = db.scalars(select(MetricSample).where(MetricSample.server_id.in_(ids),
                                                 MetricSample.collected_at >= now - timedelta(minutes=MAX_WINDOW))
                      .order_by(MetricSample.collected_at)).all()
    by_server: dict[uuid.UUID, list[MetricSample]] = {}
    for r in rows:
        by_server.setdefault(r.server_id, []).append(r)

    out = []
    for a in agents:
        s = a.server
        cid = s.deployment.client_id
        base_kw = {"target": s.hostname, "client_id": cid, "deployment_id": s.deployment_id, "server_id": s.id}
        samples = by_server.get(s.id, [])

        def within(minutes: int) -> list[MetricSample]:
            since = now - timedelta(minutes=minutes)
            return [x for x in samples if _aware(x.collected_at) >= since]

        def series(items: list[MetricSample], attr: str) -> list[dict]:
            return [{"at": x.collected_at.isoformat(), "value": getattr(x, attr)} for x in items[-EVIDENCE_POINTS:]]

        cfg = st.get("agent_heartbeat", cid)
        if cfg["enabled"]:
            rule = BY_KEY["agent_heartbeat"]
            hb = _aware(a.last_heartbeat_at)
            minutes = None if hb is None else max(0.0, (now - hb).total_seconds() / 60)
            out.append(_threshold_finding(
                {"fingerprint": f"agent_heartbeat:server:{s.id}", "rule": rule.key, **base_kw}, rule, cfg, minutes,
                f"Agent on {s.hostname} not reporting for {{v}}",
                "No report from the Launchpad agent. Check the server is up, `systemctl status launchpad-agent`, "
                "and that it can reach Launchpad over HTTPS.",
                {"last_heartbeat_at": a.last_heartbeat_at.isoformat() if a.last_heartbeat_at else None,
                 "last_collection_at": a.last_collection_at.isoformat() if a.last_collection_at else None,
                 "last_error": a.last_error, "last_ip": a.last_ip, "agent_version": a.agent_version}))

        for key, attr, what in (("cpu", "cpu_pct", "CPU"), ("memory", "mem_used_pct", "Memory")):
            cfg = st.get(key, cid)
            if not cfg["enabled"]:
                continue
            rule = BY_KEY[key]
            win = within(cfg["window_minutes"] or rule.window)
            vals = [getattr(x, attr) for x in win if getattr(x, attr) is not None]
            avg = sum(vals) / len(vals) if vals else None
            out.append(_threshold_finding(
                {"fingerprint": f"{key}:server:{s.id}", "rule": key, **base_kw}, rule, cfg, avg,
                f"{what} {{v}} on {s.hostname}",
                f"Average over the last {cfg['window_minutes']} min ({len(vals)} samples), peak {_fmt(max(vals), '%') if vals else '?'}.",
                {"window_minutes": cfg["window_minutes"], "samples": series(win, attr),
                 "load1": win[-1].load1 if win else None, "mem_total_mb": win[-1].mem_total_mb if win else None}))

        cfg = st.get("disk", cid)
        if cfg["enabled"]:
            rule = BY_KEY["disk"]
            recent = within(15)
            last = recent[-1] if recent else None
            out.append(_threshold_finding(
                {"fingerprint": f"disk:server:{s.id}", "rule": "disk", **base_kw}, rule, cfg, last.disk_used_pct if last else None,
                f"Disk {{v}} full on {s.hostname}",
                f"Root filesystem{f' of {last.disk_total_gb:.0f} GB' if last and last.disk_total_gb else ''}. "
                "Old backups, logs and bench `logs/` are the usual suspects.",
                {"samples": series(recent, "disk_used_pct"), "disk_total_gb": last.disk_total_gb if last else None}))

        cfg = st.get("service_down", cid)
        if cfg["enabled"]:
            win = within(cfg["window_minutes"] or 3)
            names = sorted({n for x in win for n in (x.services or {})})
            for name in names:
                states = [(x, (x.services or {}).get(name)) for x in win if name in (x.services or {})]
                down = bool(states) and all(not (st_ or {}).get("up") for _, st_ in states)
                latest = states[-1][1] if states else {}
                fp = {"fingerprint": f"service_down:server:{s.id}:{name}", "rule": "service_down", **base_kw}
                info = ", ".join(f"{k}: {v}" for k, v in (latest or {}).items() if k != "up")[:300]
                out.append(Finding(
                    state="firing" if down else "ok", severity=CRITICAL if down else None,
                    title=f"{name} down on {s.hostname}",
                    detail=f"Down in all {len(states)} samples over the last {cfg['window_minutes']} min." + (f" {info}" if info else ""),
                    evidence={"service": name, "states": [{"at": x.collected_at.isoformat(), **(v or {})} for x, v in states[-EVIDENCE_POINTS:]]},
                    **fp))
    return out


def _frappe_findings(db: Session, st: Settings, now: datetime) -> list[Finding]:
    from app.services import backups, frappe_monitoring as fm  # noqa: PLC0415

    out = []
    active = {a.server_id for a in db.scalars(select(MonitoringAgent).where(MonitoringAgent.status == "active"))}
    deps = {d.id: d for d in db.scalars(select(Deployment))}
    hostnames = {s.id: s.hostname for s in db.scalars(select(Server))}
    benches = [b for b in db.scalars(select(FrappeBench)) if b.server_id in active]
    fresh_bench: dict[uuid.UUID, bool] = {}
    for b in benches:
        dep = deps.get(b.deployment_id)
        if dep is None:
            continue
        cid = dep.client_id
        interval = fm.interval(db, cid)
        host = hostnames.get(b.server_id, "?")
        label = f"{dep.site_name} bench"
        base_kw = {"target": label, "client_id": cid, "deployment_id": dep.id, "server_id": b.server_id}
        col = _aware(b.collected_at)
        age = None if col is None else (now - col).total_seconds() / 60
        fresh = age is not None and age * 60 <= 3 * interval
        fresh_bench[b.server_id] = fresh

        cfg = st.get("frappe_probe", cid)
        if cfg["enabled"]:
            out.append(_threshold_finding(
                {"fingerprint": f"frappe_probe:server:{b.server_id}", "rule": "frappe_probe", **base_kw},
                BY_KEY["frappe_probe"], cfg, age, f"Frappe probe on {host} silent for {{v}}",
                "The agent is reporting but the Frappe probe isn't. See the agent's last error on the server page.",
                {"collected_at": b.collected_at.isoformat() if b.collected_at else None, "probe_errors": b.errors or []}))
        if not fresh:
            for key in ("workers", "queue_backlog", "failed_jobs", "long_running"):
                if st.get(key, cid)["enabled"]:
                    out.append(Finding(fingerprint=f"{key}:server:{b.server_id}", rule=key, state="unknown", **base_kw))
            continue

        workers = b.workers or []
        queues = b.queues or []
        cfg = st.get("workers", cid)
        if cfg["enabled"]:
            suspended = [w.get("name") for w in workers if w.get("state") == "suspended"]
            sev = CRITICAL if not workers else WARNING if suspended and cfg["warn_enabled"] else None
            out.append(Finding(
                fingerprint=f"workers:server:{b.server_id}", rule="workers", state="firing" if sev else "ok", severity=sev,
                title=f"No background workers on {host}" if not workers else f"{len(suspended)} suspended worker(s) on {host}",
                detail="Check supervisor: `sudo supervisorctl status`." if not workers else f"Suspended: {', '.join(map(str, suspended[:5]))}",
                value=float(len(workers)), evidence={"workers": workers[:20], "queues": queues}, **base_kw))
        for key, value, title, ev in (
            ("queue_backlog", sum(q.get("queued", 0) for q in queues), "Queue backlog {v} on " + label, {"queues": queues, "workers": len(workers)}),
            ("failed_jobs", sum(q.get("failed", 0) for q in queues), "{v} failed in the RQ registry on " + label, {"failed_jobs": (b.failed_jobs or [])[:10]}),
            ("long_running", len(b.long_running or []), "{v} running over 10 min on " + label, {"long_running": (b.long_running or [])[:10]}),
        ):
            cfg = st.get(key, cid)
            if cfg["enabled"]:
                worst = max(queues, key=lambda q: q.get("queued", 0)) if queues else None
                detail = f"Most waiting in {worst['name']}: {worst.get('queued', 0)}." if key == "queue_backlog" and worst else ""
                out.append(_threshold_finding({"fingerprint": f"{key}:server:{b.server_id}", "rule": key, **base_kw},
                                              BY_KEY[key], cfg, float(value), title, detail, ev))

    for site in db.scalars(select(FrappeSite)):
        dep = deps.get(site.deployment_id)
        if dep is None or site.server_id not in active:
            continue
        cid = dep.client_id
        base_kw = {"target": site.site_name, "client_id": cid, "deployment_id": dep.id, "server_id": site.server_id, "site_id": site.id}
        fresh = fresh_bench.get(site.server_id, False)

        cfg = st.get("scheduler", cid)
        if cfg["enabled"]:
            fp = {"fingerprint": f"scheduler:site:{site.id}", "rule": "scheduler", **base_kw}
            sch = site.scheduler or {}
            if not fresh or not sch:
                out.append(Finding(state="unknown", **fp))
            elif sch.get("disabled") or sch.get("inactive") or sch.get("paused"):
                out.append(Finding(state="firing", severity=CRITICAL, title=f"Scheduler {'paused' if sch.get('paused') else 'disabled'} on {site.site_name}",
                                   detail=f"Run: bench --site {site.site_name} enable-scheduler", evidence={"scheduler": sch}, **fp))
            elif sch.get("maintenance_mode"):
                sev = WARNING if cfg["warn_enabled"] else None
                out.append(Finding(state="firing" if sev else "ok", severity=sev, title=f"{site.site_name} is in maintenance mode",
                                   detail="Scheduled jobs don't run in maintenance mode.", evidence={"scheduler": sch}, **fp))
            else:
                last = fm._parse(sch.get("last_run_at"))
                minutes = None if last is None else max(0.0, (now - last).total_seconds() / 60)
                out.append(_threshold_finding(fp, BY_KEY["scheduler"], cfg, minutes, f"Scheduler idle for {{v}} on {site.site_name}",
                                              "Enabled, but no scheduled job has run. Check the schedule process in supervisor.",
                                              {"scheduler": sch}))
        for key, value, title in (
            ("app_errors", (site.error_log or {}).get("last_hour"), "{v} in the last hour on " + site.site_name),
            ("scheduled_job_failures", (site.scheduled_job_failures or {}).get("last_day"), "{v} failed scheduled jobs in a day on " + site.site_name),
        ):
            cfg = st.get(key, cid)
            if not cfg["enabled"]:
                continue
            fp = {"fingerprint": f"{key}:site:{site.id}", "rule": key, **base_kw}
            ev = {"latest": ((site.error_log if key == "app_errors" else site.scheduled_job_failures) or {}).get("latest", [])[:10]}
            out.append(_threshold_finding(fp, BY_KEY[key], cfg, float(value) if fresh and value is not None else None, title, "", ev))

        cfg = st.get("backups", cid)
        if cfg["enabled"]:
            fp = {"fingerprint": f"backups:site:{site.id}", "rule": "backups", **base_kw}
            view = backups.site_view(db, site, now)
            checks = view["checks"]
            failing = [c for c in checks if c["status"] == "fail"]
            warning = [c for c in checks if c["status"] == "warn"]
            if not site.backup_info:
                out.append(Finding(state="unknown", **fp))
            elif failing or (warning and cfg["warn_enabled"]):
                sev = CRITICAL if failing else WARNING
                bad = failing or warning
                out.append(Finding(state="firing", severity=sev, value=float(len(bad)),
                                   title=f"Backups {'failing' if failing else 'need attention'} on {site.site_name}: {', '.join(c['label'] for c in bad[:3])}",
                                   detail="; ".join(f"{c['label']}: {c['detail']}" for c in bad)[:1000],
                                   evidence={"checks": checks, "latest": view["latest"]}, **fp))
            else:
                out.append(Finding(state="ok", **fp))
    return out


def _security_findings(db: Session, st: Settings, now: datetime) -> list[Finding]:
    from app.models.security import ServerSecurityState, SiteCertificate  # noqa: PLC0415
    from app.services import security_monitor  # noqa: PLC0415

    out: list[Finding] = []
    active = {a.server_id for a in db.scalars(select(MonitoringAgent).where(MonitoringAgent.status == "active"))}
    states = db.scalars(select(ServerSecurityState).options(
        selectinload(ServerSecurityState.server).selectinload(Server.deployment))).all() if active else []
    for state in states:
        s = state.server
        if s is None or s.id not in active:
            continue
        cid = s.deployment.client_id
        base = {"target": s.hostname, "client_id": cid, "deployment_id": s.deployment_id, "server_id": s.id}
        fresh = now - _aware(state.received_at) <= security_monitor.STALE_AFTER

        cfg = st.get("security_updates", cid)
        if cfg["enabled"]:
            rule = BY_KEY["security_updates"]
            since = _aware(state.security_updates_since)
            days = None if not fresh else (0.0 if since is None else (now - since).total_seconds() / 86400)
            pkgs = [p.get("name") for p in ((state.facts.get("system") or {}).get("upgradable") or {}).get("packages", [])
                    if p.get("security")][:15]
            prod = " (production: in a downtime window)." if s.environment.value == "production" else "."
            out.append(_threshold_finding(
                {"fingerprint": f"security_updates:server:{s.id}", "rule": rule.key, **base}, rule, cfg, days,
                f"{state.security_updates} security update(s) pending for {{v}} on {s.hostname}",
                "Plan a patch run from the deployment's Security card" + prod,
                {"packages": pkgs, "since": since.isoformat() if since else None, "reboot_required": state.reboot_required}))

        cfg = st.get("db_public", cid)
        if cfg["enabled"]:
            chk = next((c for c in state.checks if c["id"] == "db_exposure"), None)
            fp = {"fingerprint": f"db_public:server:{s.id}", "rule": "db_public", **base}
            if not fresh or chk is None:
                out.append(Finding(state="unknown", **fp))
            else:
                firing = chk["status"] == "fail"
                out.append(Finding(state="firing" if firing else "ok", severity=CRITICAL if firing else None,
                                   title=f"Database/Redis reachable from the internet on {s.hostname}",
                                   detail=chk["detail"], evidence={"check": chk}, **fp))

        cfg = st.get("failed_logins", cid)
        if cfg["enabled"]:
            rule = BY_KEY["failed_logins"]
            f2b = (state.facts.get("logins") or {}).get("fail2ban") or {}
            out.append(_threshold_finding(
                {"fingerprint": f"failed_logins:server:{s.id}", "rule": rule.key, **base}, rule, cfg,
                float(state.failed_logins_1h) if fresh and state.failed_logins_1h is not None else None,
                f"{{v}} failed SSH logins in an hour on {s.hostname}",
                "Usually internet-wide password guessing. Make sure password login is off (Security: SSH fix) and fail2ban runs.",
                {"fail2ban": f2b}))

    deps = db.scalars(select(Deployment)).all()
    certs = {c.deployment_id: c for c in db.scalars(select(SiteCertificate))}
    for dep in deps:
        cid = dep.client_id
        base = {"target": dep.site_name, "client_id": cid, "deployment_id": dep.id}
        cfg = st.get("cert_expiry", cid)
        cert = certs.get(dep.id)
        if cfg["enabled"] and dep.ssl_enabled and cert is not None:
            fp = {"fingerprint": f"cert_expiry:deployment:{dep.id}", "rule": "cert_expiry", **base}
            if now - _aware(cert.checked_at) > timedelta(days=2):
                out.append(Finding(state="unknown", **fp))
            elif cert.days_left is None:
                out.append(Finding(state="firing", severity=CRITICAL, title=f"Certificate check failed for {dep.site_name}",
                                   detail=cert.error or "", evidence={"error": cert.error}, **fp))
            else:
                sev = CRITICAL if cert.days_left <= 3 else WARNING if cert.days_left <= 14 else None
                out.append(Finding(state="firing" if sev else "ok", severity=sev, value=cert.days_left,
                                   title=f"Certificate for {dep.site_name} expires in {cert.days_left:.0f} days",
                                   detail="certbot should renew it 30 days before expiry. Check the certbot timer and "
                                          "run certbot renew --dry-run on the web server.", evidence={"days_left": cert.days_left}, **fp))
        cfg = st.get("security_regression", cid)
        if cfg["enabled"]:
            found, latest = security_monitor.regressions(db, dep)
            if latest is not None:
                fp = {"fingerprint": f"security_regression:deployment:{dep.id}", "rule": "security_regression", **base}
                sev = (CRITICAL if any(f["severity"] == "critical" for f in found) else WARNING) if found else None
                out.append(Finding(state="firing" if found else "ok", severity=sev,
                                   title=f"{len(found)} security check(s) regressed on {dep.site_name}" if found else "",
                                   detail="; ".join(f"{f['where']}: {f['label']}" for f in found)[:900],
                                   evidence={"scan_run_id": str(latest.id), "regressions": found}, **fp))
    return out


def findings(db: Session, now: datetime | None = None) -> list[Finding]:
    now = now or utcnow()
    st = Settings(db)
    return (_server_findings(db, st, now) + _frappe_findings(db, st, now) + _security_findings(db, st, now)
            + _hosting_findings(db, st, now) + _exposure_findings(db, st, now) + _portal_findings(db, st))


def _portal_findings(db: Session, st: Settings) -> list[Finding]:
    from app.services import portal  # noqa: PLC0415

    return [f for f in portal.findings(db) if f.state == "ok" or st.get("portal_request", f.client_id)["enabled"]]


def _exposure_findings(db: Session, st: Settings, now: datetime) -> list[Finding]:
    """Phase 20B: one incident per unexpected open port (by client, IP and port), from each IP's latest scan."""
    from app.services import exposure  # noqa: PLC0415

    out: list[Finding] = []
    firing: set[str] = set()
    for scan in exposure.latest_per_ip(db):
        if not st.get("exposure", scan.client_id)["enabled"]:
            continue
        for f in scan.findings or []:
            if not str(f.get("id", "")).startswith("port:"):
                continue
            fp = f"exposure:{scan.client_id}:{scan.ip}:{f['port']}"
            firing.add(fp)
            new = f["port"] in ((scan.changes or {}).get("opened") or [])
            out.append(Finding(fingerprint=fp, rule="exposure", state="firing",
                               severity=CRITICAL if f["severity"] == "critical" else WARNING,
                               target=f"{scan.address}:{f['port']}", client_id=scan.client_id, server_id=scan.server_id,
                               deployment_id=uuid.UUID(f["deployment_id"]) if f.get("deployment_id") else None,
                               title=(f"Newly open: {f['title']}" if new else f["title"]) + f" ({scan.address})",
                               detail=f"{f.get('detail', '')} Fix: {f.get('fix', '')} (Shield: exposure scan {scan.id})",
                               evidence={"scan_id": str(scan.id), "port": f["port"], "ip": scan.ip, "newly_open": new}))
    for inc in db.scalars(select(Incident).where(Incident.rule == "exposure", Incident.status != "resolved")):
        if inc.fingerprint not in firing:
            out.append(Finding(fingerprint=inc.fingerprint, rule="exposure", state="ok", target=inc.target,
                               client_id=inc.client_id, title="Closed in the latest scan"))
    return out


APP_STALE_AFTER_MIN = 20


def _hosting_findings(db: Session, st: Settings, now: datetime) -> list[Finding]:
    """Phase 18D: hosted apps, from the hosting server's 5-minute facts."""
    from app.models.hosting import HostingApp, HostingAppState  # noqa: PLC0415

    out: list[Finding] = []
    states = {s.app_id: s for s in db.scalars(select(HostingAppState))}
    apps = db.scalars(select(HostingApp).where(HostingApp.status != "removed", HostingApp.status != "new")
                      .options(selectinload(HostingApp.server))).all()
    for app in apps:
        state = states.get(app.id)
        base = {"target": app.domains[0] if app.domains else app.name, "client_id": app.client_id,
                "deployment_id": app.deployment_id, "server_id": app.server_id}
        fresh = state is not None and (now - _aware(state.collected_at)).total_seconds() <= APP_STALE_AFTER_MIN * 60
        cfg = st.get("app_down", app.client_id)
        if cfg["enabled"]:
            fp = {"fingerprint": f"app_down:app:{app.id}", "rule": "app_down", **base}
            if app.status == "stopped" or app.active_slot is None:
                out.append(Finding(state="ok", **fp))  # stopped on purpose, or never went live
            elif not fresh:
                out.append(Finding(state="unknown", **fp))
            else:
                firing = not state.running or state.healthy is False
                why = "the container isn't running" if not state.running else (
                    f"the health check answered {state.http_status}" if state.http_status else f"the health check failed ({state.detail or 'no answer'})")
                out.append(Finding(state="firing" if firing else "ok", severity=CRITICAL if firing else None,
                                   title=f"App {app.name} is down: {why}",
                                   detail=f"{', '.join(app.domains or [])} on {app.server.hostname if app.server else '?'}. "
                                          "Check the app's log (Hosting: Logs), then restart or roll back.",
                                   evidence={"running": state.running, "http_status": state.http_status,
                                             "restarts": state.restarts, "detail": state.detail}, **fp))
        cfg = st.get("app_memory", app.client_id)
        if cfg["enabled"]:
            rule = BY_KEY["app_memory"]
            pct = None
            if fresh and state.running and state.mem_mb is not None and app.memory_mb:
                pct = min(100.0, 100.0 * state.mem_mb / app.memory_mb)
            out.append(_threshold_finding(
                {"fingerprint": f"app_memory:app:{app.id}", "rule": rule.key, **base}, rule, cfg, pct,
                f"App {app.name} uses {{v}} of its {app.memory_mb} MB memory limit",
                "Near the limit the container is killed and restarted. Raise the limit in the app's settings and redeploy.",
                {"mem_mb": state.mem_mb if state else None, "limit_mb": app.memory_mb}))
    return out


# --------------------------------------------------------------------------- incident lifecycle


def _event(db: Session, inc: Incident, kind: str, message: str | None = None, *, actor: User | None = None,
           evidence: dict | None = None, at: datetime | None = None, severity: str | None = None) -> IncidentEvent:
    ev = IncidentEvent(incident_id=inc.id, kind=kind, message=message, actor_id=actor.id if actor else None,
                       actor_email=actor.email if actor else None, evidence=evidence or {}, at=at or utcnow(),
                       severity=severity or inc.severity)
    db.add(ev)
    return ev


def _snapshot(f: Finding) -> dict:
    """JSON-safe copy (evidence can hold datetimes, e.g. backup file times)."""
    return json.loads(json.dumps({"value": f.value, "threshold": f.threshold, "detail": f.detail, **f.evidence}, default=str))


def apply(db: Session, found: list[Finding], now: datetime | None = None) -> dict:
    """Turn findings into incident changes. Returns counts and the notifications to send after commit."""
    now = now or utcnow()
    active = {i.fingerprint: i for i in db.scalars(select(Incident).where(Incident.status != "resolved"))}
    recent = {}
    for i in db.scalars(select(Incident).where(Incident.status == "resolved", Incident.resolved_at >= now - REOPEN_WINDOW)
                        .order_by(Incident.resolved_at)):
        recent[i.fingerprint] = i
    notify: list[tuple[uuid.UUID, str]] = []
    counts = {"opened": 0, "updated": 0, "reopened": 0, "resolved": 0, "escalated": 0}
    seen = set()

    for f in found:
        seen.add(f.fingerprint)
        inc = active.get(f.fingerprint)
        if f.state == "firing":
            if inc is not None:
                inc.occurrences += 1
                inc.last_seen_at, inc.value, inc.threshold = now, f.value, f.threshold
                inc.title, inc.detail, inc.evidence = f.title[:255], f.detail, _snapshot(f)
                if f.severity != inc.severity:
                    up = SEVERITY_RANK[f.severity] > SEVERITY_RANK[inc.severity]
                    inc.severity = f.severity
                    if up:
                        inc.peak_severity = CRITICAL
                    _event(db, inc, "escalated" if up else "deescalated", f"{'Escalated' if up else 'Down'} to {f.severity}: {f.title}",
                           evidence=_snapshot(f), at=now)
                    counts["escalated"] += up
                    if up:
                        notify.append((inc.id, "escalated"))
                counts["updated"] += 1
                continue
            old = recent.get(f.fingerprint)
            if old is not None:
                old.status, old.resolved_at, old.resolved_by_id, old.resolution = "open", None, None, None
                old.acknowledged_at = old.acknowledged_by_id = None
                old.reopen_count += 1
                old.occurrences += 1
                old.severity, old.last_seen_at, old.value, old.threshold = f.severity, now, f.value, f.threshold
                old.peak_severity = max(old.peak_severity, f.severity, key=SEVERITY_RANK.get)
                old.title, old.detail, old.evidence = f.title[:255], f.detail, _snapshot(f)
                _event(db, old, "reopened", f"Came back within {int(REOPEN_WINDOW.total_seconds() // 60)} min of resolving: {f.title}",
                       evidence=_snapshot(f), at=now)
                active[f.fingerprint] = old
                recent.pop(f.fingerprint)
                notify.append((old.id, "reopened"))
                counts["reopened"] += 1
                continue
            inc = Incident(fingerprint=f.fingerprint, rule=f.rule, severity=f.severity, peak_severity=f.severity, status="open",
                           title=f.title[:255], detail=f.detail, client_id=f.client_id, deployment_id=f.deployment_id,
                           server_id=f.server_id, site_id=f.site_id, target=f.target[:255], value=f.value, threshold=f.threshold,
                           opened_at=now, last_seen_at=now, occurrences=1, reopen_count=0, evidence=_snapshot(f))
            db.add(inc)
            db.flush()
            _event(db, inc, "opened", f.title, evidence=_snapshot(f), at=now)
            active[f.fingerprint] = inc
            notify.append((inc.id, "opened"))
            counts["opened"] += 1
        elif f.state == "ok" and inc is not None:
            _resolve(db, inc, now, "Condition cleared" + (f": {f.title}" if f.title else ""), evidence=_snapshot(f))
            notify.append((inc.id, "resolved"))
            counts["resolved"] += 1

    for fp, inc in active.items():
        if fp not in seen and inc.status != "resolved":
            _resolve(db, inc, now, "No longer evaluated: the rule was turned off, or the server, site or agent was removed")
            counts["resolved"] += 1
    return {**counts, "notify": notify}


def _resolve(db: Session, inc: Incident, now: datetime, message: str, *, actor: User | None = None, evidence: dict | None = None) -> None:
    inc.status, inc.resolved_at = "resolved", now
    inc.resolution = "manual" if actor else "auto"
    inc.resolved_by_id = actor.id if actor else None
    _event(db, inc, "resolved", message, actor=actor, evidence=evidence, at=now)


def evaluate(db: Session, now: datetime | None = None, enqueue: bool = True) -> dict:
    """Evaluate every rule, apply, commit, then queue notifications."""
    now = now or utcnow()
    result = apply(db, findings(db, now), now)
    db.commit()
    if enqueue:
        from app.workers import tasks  # noqa: PLC0415

        for incident_id, kind in result["notify"]:
            try:
                tasks.enqueue_notification(incident_id, kind)
            except Exception:  # noqa: BLE001 - incidents are stored; a broker outage only loses the message
                log.exception("Couldn't queue the %s notification for incident %s", kind, incident_id)
        from app.services import investigate  # noqa: PLC0415 — Phase 11, AI_AUTO_INVESTIGATE (off by default)

        for incident_id, kind in result["notify"]:
            try:
                investigate.auto_start(db, incident_id, kind)
            except Exception:  # noqa: BLE001 - an investigation is optional; never break alert evaluation
                db.rollback()
                log.exception("Couldn't start the automatic investigation for incident %s", incident_id)
    return {**{k: v for k, v in result.items() if k != "notify"}, "notifications": len(result["notify"])}


# --------------------------------------------------------------------------- engineer actions


def acknowledge(db: Session, inc: Incident, actor: User, note: str | None = None, request=None) -> Incident:
    if inc.status == "resolved":
        raise AlertError("This incident is resolved")
    if inc.status == "acknowledged":
        raise AlertError("Already acknowledged")
    inc.status, inc.acknowledged_at, inc.acknowledged_by_id = "acknowledged", utcnow(), actor.id
    _event(db, inc, "acknowledged", (note or "").strip()[:2000] or None, actor=actor)
    audit.record(db, AuditAction.INCIDENT_ACKNOWLEDGED, actor=actor, target_type="incident", target_id=str(inc.id),
                 details={"title": inc.title}, request=request)
    return inc


def resolve(db: Session, inc: Incident, actor: User, note: str | None = None, request=None) -> Incident:
    if inc.status == "resolved":
        raise AlertError("Already resolved")
    _resolve(db, inc, utcnow(), (note or "").strip()[:2000] or "Resolved by hand", actor=actor)
    audit.record(db, AuditAction.INCIDENT_RESOLVED, actor=actor, target_type="incident", target_id=str(inc.id),
                 details={"title": inc.title}, request=request)
    return inc


def add_note(db: Session, inc: Incident, actor: User, message: str, request=None) -> IncidentEvent:
    text = (message or "").strip()
    if not text:
        raise AlertError("Write a note first")
    ev = _event(db, inc, "note", text[:4000], actor=actor)
    audit.record(db, AuditAction.INCIDENT_NOTE_ADDED, actor=actor, target_type="incident", target_id=str(inc.id), request=request)
    return ev
