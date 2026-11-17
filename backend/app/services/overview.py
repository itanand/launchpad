"""The central monitoring dashboard in one call: infrastructure, servers, sites, backups, workers, incidents."""

import uuid
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Deployment, Server
from app.models.alerting import Incident
from app.models.base import utcnow
from app.models.frappe_monitoring import FrappeBench, FrappeSite
from app.models.monitoring import MetricSample, MonitoringAgent
from app.services import backups, frappe_monitoring as fm, monitoring

SPARK_HOURS = 6
SPARK_BUCKET_MIN = 10
SEV = {"warning": 1, "critical": 2}


def _spark(samples: list[MetricSample], now) -> dict:
    """CPU and memory averaged into 10-minute buckets over the last 6 hours (None where no data)."""
    n = SPARK_HOURS * 60 // SPARK_BUCKET_MIN
    start = now - timedelta(hours=SPARK_HOURS)
    cpu, mem = [[] for _ in range(n)], [[] for _ in range(n)]
    for s in samples:
        i = int((monitoring._aware(s.collected_at) - start).total_seconds() // (SPARK_BUCKET_MIN * 60))
        if 0 <= i < n:
            if s.cpu_pct is not None:
                cpu[i].append(s.cpu_pct)
            if s.mem_used_pct is not None:
                mem[i].append(s.mem_used_pct)
    avg = lambda b: round(sum(b) / len(b), 1) if b else None  # noqa: E731
    return {"start": start, "bucket_minutes": SPARK_BUCKET_MIN, "cpu": [avg(b) for b in cpu], "mem": [avg(b) for b in mem]}


def build(db: Session, client_id: uuid.UUID | None = None) -> dict:
    now = utcnow()
    q = select(Server).join(Deployment).options(selectinload(Server.deployment).selectinload(Deployment.client))
    if client_id:
        q = q.where(Deployment.client_id == client_id)
    servers = db.scalars(q.order_by(Server.hostname)).all()
    sids = [s.id for s in servers]
    agents = {a.server_id: a for a in db.scalars(select(MonitoringAgent).where(MonitoringAgent.server_id.in_(sids)))} if sids else {}

    samples: dict[uuid.UUID, list[MetricSample]] = defaultdict(list)
    if sids:
        for r in db.scalars(select(MetricSample).where(MetricSample.server_id.in_(sids),
                                                       MetricSample.collected_at >= now - timedelta(hours=SPARK_HOURS))
                            .order_by(MetricSample.collected_at)):
            samples[r.server_id].append(r)

    iq = select(Incident).where(Incident.status != "resolved")
    if client_id:
        iq = iq.where(Incident.client_id == client_id)
    incidents = db.scalars(iq.order_by(Incident.opened_at.desc())).all()
    by_server: dict[uuid.UUID, list[Incident]] = defaultdict(list)
    by_site: dict[uuid.UUID, list[Incident]] = defaultdict(list)
    for i in incidents:
        if i.site_id:
            by_site[i.site_id].append(i)
        elif i.server_id:
            by_server[i.server_id].append(i)

    def inc_summary(items: list[Incident]) -> dict:
        worst = max((i.severity for i in items), key=lambda s: SEV.get(s, 0), default=None)
        return {"count": len(items), "worst": worst}

    agent_states: dict[str, int] = defaultdict(int)
    server_rows = []
    for s in servers:
        a = agents.get(s.id)
        cfg = monitoring.config(db, s.deployment.client_id)
        health = monitoring.status(a, cfg["interval_seconds"], now)
        agent_states[health["state"]] += 1
        own = samples.get(s.id, [])
        latest = own[-1] if own else None
        if latest is None and a is not None:
            latest = monitoring.latest_sample(db, s.id)
        services = (latest.services or {}) if latest else {}
        server_rows.append({
            "server_id": str(s.id), "hostname": s.hostname, "roles": list(s.roles), "environment": s.environment.value,
            "deployment_id": str(s.deployment_id), "site_name": s.deployment.site_name,
            "client_id": str(s.deployment.client_id), "client_name": s.deployment.client.name,
            "state": health["state"], "last_heartbeat_at": a.last_heartbeat_at if a else None,
            "latest": monitoring.sample_out(latest),
            "services_down": sorted(n for n, st in services.items() if not (st or {}).get("up")),
            "spark": _spark(own, now),
            "incidents": inc_summary(by_server.get(s.id, [])),
        })

    dq = select(Deployment).options(selectinload(Deployment.client))
    if client_id:
        dq = dq.where(Deployment.client_id == client_id)
    deps = {d.id: d for d in db.scalars(dq)}
    hostnames = {s.id: s.hostname for s in servers}
    benches = [b for b in db.scalars(select(FrappeBench).where(FrappeBench.deployment_id.in_(list(deps))))] if deps else []
    bench_by_dep: dict[uuid.UUID, list[FrappeBench]] = defaultdict(list)
    for b in benches:
        bench_by_dep[b.deployment_id].append(b)

    site_rows, backup_rows, bench_rows = [], [], []
    site_states, backup_states = defaultdict(int), defaultdict(int)
    sites = db.scalars(select(FrappeSite).where(FrappeSite.deployment_id.in_(list(deps))).order_by(FrappeSite.site_name)).all() if deps else []
    sites_by_dep: dict[uuid.UUID, list[FrappeSite]] = defaultdict(list)
    for site in sites:
        sites_by_dep[site.deployment_id].append(site)

    for dep_id, dep in deps.items():
        bench = fm.latest_bench(bench_by_dep.get(dep_id, []))
        interval = fm.interval(db, dep.client_id)
        dep_sites = sites_by_dep.get(dep_id, [])
        if bench is not None:
            checks = fm.bench_checks(bench, interval, now)
            workers, queues = bench.workers or [], bench.queues or []
            bench_rows.append({
                "deployment_id": str(dep_id), "site_name": dep.site_name, "client_name": dep.client.name,
                "server_id": str(bench.server_id), "hostname": hostnames.get(bench.server_id),
                "collected_at": bench.collected_at, "status": fm.overall(checks), "checks": checks,
                "workers": len(workers), "busy": sum(1 for w in workers if w.get("state") == "busy"),
                "suspended": sum(1 for w in workers if w.get("state") == "suspended"),
                "queued": sum(q.get("queued", 0) for q in queues), "running": sum(q.get("running", 0) for q in queues),
                "failed": sum(q.get("failed", 0) for q in queues), "long_running": len(bench.long_running or []),
                "queues": queues,
                "schedulers": [_scheduler(x, now) for x in dep_sites],
            })
        for site in dep_sites:
            checks = fm.site_checks(site, now) + (fm.bench_checks(bench, interval, now) if bench else [])
            st = fm.overall(checks)
            site_states[st] += 1
            view = backups.site_view(db, site, now)
            backup_states[view["status"]] += 1
            own = by_site.get(site.id, [])
            site_rows.append({
                "id": str(site.id), "site_name": site.site_name, "deployment_id": str(dep_id), "client_name": dep.client.name,
                "server_id": str(site.server_id) if site.server_id else None, "hostname": hostnames.get(site.server_id),
                "collected_at": site.collected_at, "status": st, "frappe_version": site.frappe_version,
                "erpnext_version": site.erpnext_version, "apps": len(site.apps or []),
                "errors_last_hour": (site.error_log or {}).get("last_hour"),
                "problems": [c for c in checks if c["status"] in ("fail", "warn")],
                "incidents": inc_summary(own),
            })
            db_latest = backups.latest(list(_rows(db, site.id)), "database")
            backup_rows.append({
                "site_id": str(site.id), "site_name": site.site_name, "deployment_id": str(dep_id), "client_name": dep.client.name,
                "server_id": str(site.server_id) if site.server_id else None, "status": view["status"],
                "database": None if db_latest is None else {"taken_at": db_latest.taken_at, "bytes": db_latest.bytes,
                                                            "integrity": db_latest.integrity, "offsite": db_latest.offsite},
                "checks": {c["id"]: {"status": c["status"], "detail": c["detail"], "label": c["label"]} for c in view["checks"]},
                "local_bytes": view["local_bytes"], "offsite_configured": bool((view["offsite"] or {}).get("configured")),
                "last_restore_test": view["last_restore_test"],
            })

    sev_counts = {"critical": 0, "warning": 0, "acknowledged": 0}
    for i in incidents:
        sev_counts[i.severity] = sev_counts.get(i.severity, 0) + 1
        sev_counts["acknowledged"] += i.status == "acknowledged"

    return {
        "generated_at": now,
        "totals": {
            "clients": len({d.client_id for d in deps.values()}), "deployments": len(deps), "servers": len(servers),
            "agents": dict(agent_states), "sites": dict(site_states), "backups": dict(backup_states), "incidents": sev_counts,
            "benches": len(bench_rows),
        },
        "servers": server_rows,
        "sites": site_rows,
        "backups": backup_rows,
        "benches": bench_rows,
        "incidents": [{"id": str(i.id), "severity": i.severity, "status": i.status, "title": i.title, "target": i.target,
                       "rule": i.rule, "opened_at": i.opened_at, "last_seen_at": i.last_seen_at,
                       "client_name": deps[i.deployment_id].client.name if i.deployment_id in deps else None}
                      for i in sorted(incidents, key=lambda i: (-SEV.get(i.severity, 0), -i.opened_at.timestamp()))[:12]],
    }


def _scheduler(site: FrappeSite, now) -> dict:
    c = next((c for c in fm.site_checks(site, now) if c["id"] == "scheduler"), {"status": "unknown", "detail": ""})
    return {"site_name": site.site_name, "status": c["status"], "detail": c["detail"], "last_run_at": (site.scheduler or {}).get("last_run_at")}


def _rows(db: Session, site_id: uuid.UUID):
    from app.models.frappe_monitoring import FrappeBackup  # noqa: PLC0415

    return db.scalars(select(FrappeBackup).where(FrappeBackup.site_id == site_id))
