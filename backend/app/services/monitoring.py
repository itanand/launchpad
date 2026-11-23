"""Monitoring agents (Phase 10): registration, revocable tokens, ingestion, heartbeat, retention.

- Each server gets one agent with its own token (`lpa_...`). Only the token's SHA-256 is used to
  authenticate; the token itself is an encrypted Secret so Ansible can install it. Rotate =
  new token (the old one stops working immediately); revoke = agent can't report any more.
- Agents push over HTTPS to POST /api/agent/report. Every authenticated report is a heartbeat; a
  report with at least one valid sample is also a successful collection.
- Configuration per client (or all clients, or .env), via integration settings:
  MONITORING_INTERVAL_SECONDS (60), MONITORING_RAW_RETENTION_DAYS (7), MONITORING_ROLLUP_RETENTION_DAYS (90).
- Hourly maintenance rolls raw samples up into hourly averages/maxima and purges data past retention.
"""

import hashlib
import secrets as pysecrets
import uuid
from collections import defaultdict
from datetime import datetime, timedelta

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Deployment, SecretKind, Server, User
from app.models.base import utcnow
from app.models.monitoring import MetricRollup, MetricSample, MonitoringAgent
from app.services import audit, backups, frappe_monitoring, integrations, secrets
from app.services.audit import AuditAction

TOKEN_PREFIX = "lpa_"
SERVICES = ("mariadb", "redis", "nginx", "supervisor")
MAX_FUTURE = timedelta(minutes=5)
MAX_AGE = timedelta(days=1)
NUMERIC = ("cpu_pct", "load1", "mem_used_pct", "mem_total_mb", "swap_used_pct", "disk_used_pct", "disk_total_gb",
           "net_rx_bps", "net_tx_bps")


class AgentError(Exception):
    pass


# --------------------------------------------------------------------------- configuration


def _int_setting(db: Session, key: str, client_id, default: int) -> int:
    try:
        return int(integrations.value(db, key, client_id) or default)
    except ValueError:
        return default


def config(db: Session, client_id: uuid.UUID | None) -> dict:
    return {
        "interval_seconds": _int_setting(db, "MONITORING_INTERVAL_SECONDS", client_id, 60),
        "raw_retention_days": _int_setting(db, "MONITORING_RAW_RETENTION_DAYS", client_id, 7),
        "rollup_retention_days": _int_setting(db, "MONITORING_ROLLUP_RETENTION_DAYS", client_id, 90),
    }


def public_url() -> str:
    return get_settings().launchpad_public_url.rstrip("/")


def _client_id(server: Server) -> uuid.UUID:
    return server.deployment.client_id


# --------------------------------------------------------------------------- tokens


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _secret_name(server_id: uuid.UUID) -> str:
    return f"monitoring_agent_token:{server_id}"


def _new_token(db: Session, server: Server, actor: User | None) -> tuple[str, str]:
    token = TOKEN_PREFIX + pysecrets.token_urlsafe(32)
    secrets.store(db, client_id=_client_id(server), deployment_id=server.deployment_id, kind=SecretKind.other,
                  name=_secret_name(server.id), value=token, actor=actor)
    return token, _hash(token)


def agent_for(db: Session, server_id: uuid.UUID) -> MonitoringAgent | None:
    return db.scalar(select(MonitoringAgent).where(MonitoringAgent.server_id == server_id))


def register(db: Session, server: Server, actor: User | None, request=None) -> MonitoringAgent:
    """Register an agent for `server` (no-op if one is active; a revoked one gets a new token)."""
    agent = agent_for(db, server.id)
    if agent and agent.status == "active":
        return agent
    token, digest = _new_token(db, server, actor)
    if agent is None:
        agent = MonitoringAgent(server_id=server.id, token_hash=digest, token_prefix=token[:12], status="active",
                                created_by_id=actor.id if actor else None)
        db.add(agent)
    else:
        agent.token_hash, agent.token_prefix, agent.status, agent.revoked_at = digest, token[:12], "active", None
        agent.rotated_at = utcnow()
    db.flush()
    audit.record(db, AuditAction.AGENT_REGISTERED, actor=actor, target_type="server", target_id=str(server.id),
                 details={"hostname": server.hostname, "token_prefix": agent.token_prefix}, request=request)
    return agent


def rotate(db: Session, agent: MonitoringAgent, actor: User, request=None) -> MonitoringAgent:
    if agent.status != "active":
        raise AgentError("Register the agent again instead: it is revoked")
    token, digest = _new_token(db, agent.server, actor)
    agent.token_hash, agent.token_prefix, agent.rotated_at = digest, token[:12], utcnow()
    audit.record(db, AuditAction.AGENT_ROTATED, actor=actor, target_type="server", target_id=str(agent.server_id),
                 details={"hostname": agent.server.hostname, "token_prefix": agent.token_prefix}, request=request)
    return agent


def revoke(db: Session, agent: MonitoringAgent, actor: User, request=None) -> MonitoringAgent:
    agent.status, agent.revoked_at = "revoked", utcnow()
    # A fresh random hash so the old token can never match again, even before re-registration.
    agent.token_hash = _hash(pysecrets.token_urlsafe(32))
    audit.record(db, AuditAction.AGENT_REVOKED, actor=actor, target_type="server", target_id=str(agent.server_id),
                 details={"hostname": agent.server.hostname}, request=request)
    return agent


def agent_token(db: Session, server: Server, purpose: str) -> str | None:
    """Plaintext token for installing the agent (audited secret read). None if not registered/revoked."""
    agent = agent_for(db, server.id)
    if agent is None or agent.status != "active":
        return None
    from app.models import Secret  # noqa: PLC0415

    secret = db.scalar(select(Secret).where(Secret.deployment_id == server.deployment_id, Secret.name == _secret_name(server.id)))
    return secrets.read(db, secret, purpose=purpose) if secret else None


def authenticate(db: Session, authorization: str | None) -> MonitoringAgent | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    token = authorization[7:].strip()
    if not token.startswith(TOKEN_PREFIX) or len(token) > 200:
        return None
    agent = db.scalar(select(MonitoringAgent).where(MonitoringAgent.token_hash == _hash(token)))
    return agent if agent and agent.status == "active" else None


def install_vars(db: Session, dep: Deployment, masker=None, auto_register: bool = True) -> tuple[dict, dict[str, dict]]:
    """(extra vars, per-host vars) for the monitoring role's agent tasks. Empty without a public URL."""
    url = public_url()
    if not url:
        return {"lp_agent_url": ""}, {}
    hosts = {}
    for s in dep.servers:
        if auto_register:
            register(db, s, None)
        token = agent_token(db, s, purpose=f"agent install on {s.hostname}")
        if token:
            if masker is not None:
                masker.add(token)
            hosts[s.hostname] = {"lp_agent_token": token, "lp_agent_server_id": str(s.id)}
    return {"lp_agent_url": url, "lp_agent_interval": config(db, dep.client_id)["interval_seconds"],
            "lp_agent_frappe_interval": frappe_monitoring.interval(db, dep.client_id)}, hosts


# --------------------------------------------------------------------------- ingestion


class Sample(BaseModel):
    collected_at: datetime
    cpu_pct: float | None = Field(default=None, ge=0, le=100)
    load1: float | None = Field(default=None, ge=0, le=10_000)
    mem_used_pct: float | None = Field(default=None, ge=0, le=100)
    mem_total_mb: float | None = Field(default=None, ge=0, le=100_000_000)
    swap_used_pct: float | None = Field(default=None, ge=0, le=100)
    disk_used_pct: float | None = Field(default=None, ge=0, le=100)
    disk_total_gb: float | None = Field(default=None, ge=0, le=1_000_000)
    net_rx_bps: float | None = Field(default=None, ge=0)
    net_tx_bps: float | None = Field(default=None, ge=0)
    services: dict = Field(default_factory=dict)


class Report(BaseModel):
    agent_version: str = Field(default="", max_length=32)
    hostname: str = Field(default="", max_length=255)
    samples: list[dict] = Field(default_factory=list, max_length=100)
    errors: list[str] = Field(default_factory=list, max_length=50)
    frappe: dict | None = None  # Frappe probe result (primary app server, every probe interval)
    security: dict | None = None  # Phase 19D: hourly security facts (root timer), sent when they change
    apps: dict | None = None  # Phase 18D: hosted app facts (hosting servers, every 5 minutes), sent when they change


def _clean_services(raw: dict) -> dict:
    out = {}
    for name in SERVICES:
        v = raw.get(name)
        if isinstance(v, dict):
            out[name] = {k: v[k] for k in list(v)[:12] if isinstance(k, str) and len(str(v[k])) <= 500}
            out[name]["up"] = bool(v.get("up"))
    return out


def ingest(db: Session, agent: MonitoringAgent, body: dict, ip: str | None = None) -> dict:
    """Store a report. Returns {"accepted", "rejected", "interval_seconds"}. Every call is a heartbeat."""
    try:
        report = Report.model_validate(body)
    except ValidationError as exc:
        raise AgentError(f"Bad report: {exc.errors()[0]['msg']}") from None
    now = utcnow()
    accepted = rejected = 0
    for raw in report.samples:
        try:
            s = Sample.model_validate(raw)
        except ValidationError:
            rejected += 1
            continue
        at = s.collected_at if s.collected_at.tzinfo else s.collected_at.replace(tzinfo=now.tzinfo)
        if at > now + MAX_FUTURE or at < now - MAX_AGE:
            rejected += 1
            continue
        db.add(MetricSample(server_id=agent.server_id, collected_at=at, received_at=now,
                            services=_clean_services(s.services), **{k: getattr(s, k) for k in NUMERIC}))
        accepted += 1
        if agent.last_collection_at is None or at > _aware(agent.last_collection_at):
            agent.last_collection_at = at
    frappe_note = None
    if report.frappe is not None:
        try:
            frappe_monitoring.ingest(db, agent, report.frappe)
        except ValueError as exc:
            frappe_note = str(exc)[:300]
    security_note = None
    if report.security is not None:
        from app.services import security_monitor  # noqa: PLC0415

        try:
            security_monitor.ingest(db, agent, report.security, now)
        except (ValueError, TypeError, KeyError) as exc:
            security_note = f"security facts rejected: {str(exc)[:200]}"
    if report.apps is not None:
        from app.services import hosting  # noqa: PLC0415

        try:
            hosting.ingest_facts(db, agent.server, report.apps)
        except (ValueError, TypeError, KeyError) as exc:
            security_note = (security_note + "; " if security_note else "") + f"app facts rejected: {str(exc)[:200]}"
    agent.last_heartbeat_at = now
    agent.agent_version = report.agent_version or agent.agent_version
    agent.reported_hostname = report.hostname or agent.reported_hostname
    agent.last_ip = ip
    notes = list(report.errors) + ([f"{rejected} sample(s) rejected"] if rejected else []) + ([frappe_note] if frappe_note else []) + ([security_note] if security_note else [])
    agent.last_error = "; ".join(notes)[:1000] or None
    cid = _client_id(agent.server)
    return {"accepted": accepted, "rejected": rejected, "interval_seconds": config(db, cid)["interval_seconds"],
            "frappe_interval_seconds": frappe_monitoring.interval(db, cid)}


# --------------------------------------------------------------------------- status


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=utcnow().tzinfo)


def status(agent: MonitoringAgent | None, interval: int, now: datetime | None = None) -> dict:
    """online: heard from within 3 intervals; stale: within 15; offline: longer; never; revoked; unregistered."""
    now = now or utcnow()
    if agent is None:
        return {"state": "unregistered", "collecting": False}
    if agent.status == "revoked":
        return {"state": "revoked", "collecting": False}
    hb, col = _aware(agent.last_heartbeat_at), _aware(agent.last_collection_at)
    if hb is None:
        return {"state": "never", "collecting": False}
    age = (now - hb).total_seconds()
    state = "online" if age <= 3 * interval else "stale" if age <= 15 * interval else "offline"
    return {"state": state, "collecting": col is not None and (now - col).total_seconds() <= 3 * interval,
            "heartbeat_age_seconds": int(age)}


def latest_sample(db: Session, server_id: uuid.UUID) -> MetricSample | None:
    return db.scalar(select(MetricSample).where(MetricSample.server_id == server_id).order_by(MetricSample.collected_at.desc()).limit(1))


def sample_out(s: MetricSample | None) -> dict | None:
    if s is None:
        return None
    return {"collected_at": s.collected_at, **{k: getattr(s, k) for k in NUMERIC}, "services": s.services or {}}


# --------------------------------------------------------------------------- history


RANGES = {"1h": timedelta(hours=1), "6h": timedelta(hours=6), "24h": timedelta(hours=24), "7d": timedelta(days=7),
          "30d": timedelta(days=30), "90d": timedelta(days=90)}


def history(db: Session, server_id: uuid.UUID, range_: str) -> dict:
    """Raw samples up to 24h, hourly rollups beyond (rollups also cover hours whose raw data was purged)."""
    span = RANGES.get(range_)
    if span is None:
        raise AgentError(f"range must be one of {', '.join(RANGES)}")
    since = utcnow() - span
    if span <= timedelta(hours=24):
        rows = db.scalars(select(MetricSample).where(MetricSample.server_id == server_id, MetricSample.collected_at >= since)
                          .order_by(MetricSample.collected_at)).all()
        return {"resolution": "raw", "points": [sample_out(r) for r in rows]}
    rows = db.scalars(select(MetricRollup).where(MetricRollup.server_id == server_id, MetricRollup.hour >= since)
                      .order_by(MetricRollup.hour)).all()
    return {"resolution": "hourly", "points": [
        {"hour": r.hour, "samples": r.samples, "cpu_avg": r.cpu_avg, "cpu_max": r.cpu_max, "mem_avg": r.mem_avg,
         "mem_max": r.mem_max, "disk_max": r.disk_max, "net_rx_avg": r.net_rx_avg, "net_tx_avg": r.net_tx_avg,
         "service_down": r.service_down} for r in rows]}


# --------------------------------------------------------------------------- rollups + retention


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _max(vals):
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def rollup(db: Session, now: datetime | None = None, lookback_hours: int = 48) -> int:
    """(Re)compute hourly rollups for complete hours in the lookback window. Idempotent."""
    now = now or utcnow()
    end = now.replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(hours=lookback_hours)
    rows = db.scalars(select(MetricSample).where(MetricSample.collected_at >= start, MetricSample.collected_at < end)).all()
    buckets: dict[tuple, list[MetricSample]] = defaultdict(list)
    for r in rows:
        at = _aware(r.collected_at)
        buckets[(r.server_id, at.replace(minute=0, second=0, microsecond=0))].append(r)
    for (server_id, hour), items in buckets.items():
        existing = db.scalar(select(MetricRollup).where(MetricRollup.server_id == server_id, MetricRollup.hour == hour))
        down: dict[str, int] = defaultdict(int)
        for it in items:
            for name, st in (it.services or {}).items():
                if not st.get("up"):
                    down[name] += 1
        values = dict(
            samples=len(items), cpu_avg=_avg(i.cpu_pct for i in items), cpu_max=_max(i.cpu_pct for i in items),
            mem_avg=_avg(i.mem_used_pct for i in items), mem_max=_max(i.mem_used_pct for i in items),
            disk_max=_max(i.disk_used_pct for i in items), net_rx_avg=_avg(i.net_rx_bps for i in items),
            net_tx_avg=_avg(i.net_tx_bps for i in items), service_down=dict(down),
        )
        if existing:
            for k, v in values.items():
                setattr(existing, k, v)
        else:
            db.add(MetricRollup(server_id=server_id, hour=hour, **values))
    return len(buckets)


def purge(db: Session, now: datetime | None = None) -> dict:
    """Delete raw samples and rollups past each client's retention."""
    now = now or utcnow()
    removed = {"samples": 0, "rollups": 0}
    servers = db.scalars(select(Server)).all()
    by_client: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for s in servers:
        by_client[s.deployment.client_id].append(s.id)
    for client_id, ids in by_client.items():
        cfg = config(db, client_id)
        r1 = db.execute(delete(MetricSample).where(MetricSample.server_id.in_(ids),
                                                   MetricSample.collected_at < now - timedelta(days=cfg["raw_retention_days"]))
                        .execution_options(synchronize_session=False))
        r2 = db.execute(delete(MetricRollup).where(MetricRollup.server_id.in_(ids),
                                                   MetricRollup.hour < now - timedelta(days=cfg["rollup_retention_days"]))
                        .execution_options(synchronize_session=False))
        removed["samples"] += r1.rowcount or 0
        removed["rollups"] += r2.rowcount or 0
        removed["frappe_samples"] = removed.get("frappe_samples", 0) + frappe_monitoring.purge(
            db, now - timedelta(days=cfg["raw_retention_days"]), ids)
        removed["backups"] = removed.get("backups", 0) + backups.purge(db, now - timedelta(days=cfg["rollup_retention_days"]), ids)
    return removed


def maintenance(db: Session, now: datetime | None = None) -> dict:
    from app.services import trends  # noqa: PLC0415

    hours = rollup(db, now)
    db.flush()
    months = trends.refresh(db, now)  # monthly aggregates outlive the rollups purged next
    removed = purge(db, now)
    db.commit()
    return {"rolled_up_hours": hours, "monthly_rows": months, **removed}
