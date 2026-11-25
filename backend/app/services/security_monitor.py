"""Continuous security monitoring (Phase 19D, docs/decisions.md D27).

- Every hour a root timer on each server writes security facts; the agent sends them (`ingest`). The same
  rules as the scan turn them into checks and a score, kept per server in ServerSecurityState.
- Daily (`daily`): Launchpad checks each site's certificate, and starts the scheduled scans that are due
  (SECURITY_SCAN_INTERVAL_DAYS, per client).
- `findings` feeds the alert engine (alerts.py, group "Security"): security updates pending too long, a
  database or Redis port reachable from the internet, a certificate about to expire, failed-login spikes,
  and checks that passed before but fail in the latest scan.
"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Deployment, Run, RunKind, RunStatus, Server
from app.models.base import utcnow
from app.models.monitoring import MonitoringAgent
from app.models.security import ServerSecurityState, SiteCertificate
from app.services import integrations, security, ssh_keys

STALE_AFTER = timedelta(hours=3)
REGRESSION_LOOKBACK = 5
MAX_FACT_BYTES = 512 * 1024


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=utcnow().tzinfo)


# --------------------------------------------------------------------------- agent facts


def _clean(facts: dict) -> dict:
    """Keep what the rules use; bound the package list."""
    system = facts.get("system") if isinstance(facts.get("system"), dict) else {}
    up = system.get("upgradable") if isinstance(system.get("upgradable"), dict) else {}
    if up:
        system = {**system, "upgradable": {**up, "packages": list(up.get("packages") or [])[:200]}}
    logins = facts.get("logins") if isinstance(facts.get("logins"), dict) else {}
    return {"system": system, "logins": logins, "is_root": bool(facts.get("is_root")), "collected_at": facts.get("collected_at")}


def ingest(db: Session, agent: MonitoringAgent, facts: dict, now: datetime | None = None) -> ServerSecurityState:
    """Store the agent's hourly security facts for its server and evaluate them."""
    now = now or utcnow()
    if not isinstance(facts, dict) or not isinstance(facts.get("system"), dict):
        raise ValueError("security facts: no system section")
    server: Server = agent.server
    dep: Deployment = server.deployment
    clean = _clean(facts)
    report = {"facts": {"system": clean["system"], "bench": {"found": False}, "is_root": clean["is_root"]}}
    from app.services import security_ops  # noqa: PLC0415

    checks = [c for c in security.evaluate_server(server, report, None, dep, security_ops.auto_updates_setting(db, dep))
              if c["id"] != "reach"]
    summary = security.summarize([{"checks": checks}])
    up = clean["system"].get("upgradable") or {}
    pending = int(up.get("security") or 0)

    state = db.scalar(select(ServerSecurityState).where(ServerSecurityState.server_id == server.id))
    if state is None:
        state = ServerSecurityState(server_id=server.id, collected_at=now, received_at=now, security_updates=0)
        db.add(state)
    try:
        collected = datetime.fromisoformat(str(clean.get("collected_at") or "").replace("Z", "+00:00"))
    except ValueError:
        collected = now
    state.collected_at = _aware(collected) if _aware(collected) <= now + timedelta(minutes=10) else now
    state.received_at = now
    state.facts = clean
    state.checks = checks
    state.score = summary["score"]
    if pending and not state.security_updates:
        state.security_updates_since = now
    elif not pending:
        state.security_updates_since = None
    state.security_updates = pending
    logins = clean["logins"]
    state.failed_logins_1h = int(logins["failed_logins_1h"]) if isinstance(logins.get("failed_logins_1h"), int) else None
    state.reboot_required = bool(clean["system"].get("reboot_required"))
    return state


# --------------------------------------------------------------------------- daily job


def scan_interval_days(db: Session, client_id: uuid.UUID) -> int:
    try:
        return max(0, int(integrations.value(db, "SECURITY_SCAN_INTERVAL_DAYS", client_id) or 7))
    except ValueError:
        return 7


def check_certificates(db: Session, cert_days=None, now: datetime | None = None) -> int:
    from app.services import verify  # noqa: PLC0415

    now = now or utcnow()
    probe = cert_days or verify.certificate_days
    n = 0
    for dep in db.scalars(select(Deployment).where(Deployment.ssl_enabled.is_(True))):
        row = db.scalar(select(SiteCertificate).where(SiteCertificate.deployment_id == dep.id))
        if row is None:
            row = SiteCertificate(deployment_id=dep.id, checked_at=now)
            db.add(row)
        row.checked_at = now
        try:
            row.days_left, row.error = round(probe(dep.site_name), 1), None
        except Exception as exc:  # noqa: BLE001 — any TLS failure is recorded
            row.days_left, row.error = None, str(exc)[:500]
        n += 1
    # Phase 16: sites added to a bench later carry their certificate state on the deployment.
    for dep in db.scalars(select(Deployment).where(Deployment.kind == "install")):
        extra = [dict(s) for s in dep.extra_sites or []]
        if not any(s.get("ssl") for s in extra):
            continue
        for s in extra:
            if not s.get("ssl"):
                continue
            try:
                s["cert"] = {"days_left": round(probe(s["site_name"]), 1), "error": None, "checked_at": now.isoformat()}
            except Exception as exc:  # noqa: BLE001
                s["cert"] = {"days_left": None, "error": str(exc)[:500], "checked_at": now.isoformat()}
            n += 1
        dep.extra_sites = extra  # reassign: in-place JSON edits aren't tracked
    return n


RENEW_AT_DAYS = 30  # certbot renews certificates with 30 days or fewer left


def renewal(days_left: float | None, error: str | None, managed: bool) -> tuple[str, str]:
    """(state, explanation) of a certificate's renewal. Launchpad installs renew through certbot (bench's cron job)."""
    if days_left is None:
        return "check_failed", f"The certificate check failed: {error or 'no answer'}"
    if not managed:
        return ("ok" if days_left > 14 else "expiring"), "Managed by the client (not a Launchpad install)"
    if days_left > RENEW_AT_DAYS:
        return "ok", f"Renews automatically when {RENEW_AT_DAYS} days are left"
    if days_left > 14:
        return "due", "Inside the renewal period: certbot should renew it within a day or two"
    return "failing", "Renewal hasn't happened: run sudo certbot renew on the server and check its log"


def certificates(db: Session) -> list[dict]:
    """Every site with SSL: days left and renewal status (dashboard)."""
    rows = []
    certs = {c.deployment_id: c for c in db.scalars(select(SiteCertificate))}
    for dep in db.scalars(select(Deployment).where(Deployment.ssl_enabled.is_(True), Deployment.kind != "hosting")
                          .options(selectinload(Deployment.client))):
        managed = (dep.kind or "install") == "install"
        c = certs.get(dep.id)
        if c is not None:
            state, why = renewal(c.days_left, c.error, managed)
            rows.append({"deployment_id": str(dep.id), "client_name": dep.client.name, "site_name": dep.site_name,
                         "days_left": c.days_left, "checked_at": c.checked_at, "error": c.error, "renewal": state, "detail": why})
        for s in dep.extra_sites or []:
            cert = s.get("cert")
            if s.get("ssl") and cert:
                state, why = renewal(cert.get("days_left"), cert.get("error"), managed)
                rows.append({"deployment_id": str(dep.id), "client_name": dep.client.name, "site_name": s["site_name"],
                             "days_left": cert.get("days_left"), "checked_at": cert.get("checked_at"), "error": cert.get("error"),
                             "renewal": state, "detail": why})
    order = {"failing": 0, "check_failed": 1, "expiring": 2, "due": 3, "ok": 4}
    return sorted(rows, key=lambda r: (order[r["renewal"]], r["days_left"] if r["days_left"] is not None else -1))


def due_scans(db: Session, now: datetime | None = None) -> list[Deployment]:
    now = now or utcnow()
    out = []
    deps = db.scalars(select(Deployment).where(Deployment.kind != "hosting")
                      .options(selectinload(Deployment.servers), selectinload(Deployment.runs))).all()
    for dep in deps:
        days = scan_interval_days(db, dep.client_id)
        if not days or not dep.servers or ssh_keys.private_key_secret(db, dep.client_id) is None:
            continue
        scans = [r for r in dep.runs if r.kind == RunKind.security_scan]
        if any(r.status in (RunStatus.pending, RunStatus.running) for r in scans):
            continue
        last = max((_aware(r.created_at) for r in scans), default=None)
        if last is None or now - last >= timedelta(days=days):
            out.append(dep)
    return out


def daily(db: Session, now: datetime | None = None, cert_days=None) -> dict:
    certs = check_certificates(db, cert_days, now)
    db.commit()
    started = 0
    for dep in due_scans(db, now):
        try:
            security.start(db, dep, None)
            started += 1
        except security.QueueUnavailable:
            break
    return {"certificates": certs, "scans_started": started}


# --------------------------------------------------------------------------- history and overview


def score_history(db: Session, dep: Deployment, limit: int = 30) -> list[dict]:
    scans = db.scalars(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.security_scan,
                                         Run.status == RunStatus.succeeded).order_by(Run.created_at.desc()).limit(limit)).all()
    out = []
    for r in reversed(scans):
        s = (r.result or {}).get("summary") or {}
        out.append({"run_id": str(r.id), "at": r.finished_at or r.created_at, "score": s.get("score"), "grade": s.get("grade"),
                    "fail": s.get("fail", 0), "critical": (s.get("failed_by_severity") or {}).get("critical", 0)})
    return out


def server_states(db: Session, dep: Deployment) -> list[dict]:
    ids = [s.id for s in dep.servers]
    rows = {r.server_id: r for r in db.scalars(select(ServerSecurityState).where(ServerSecurityState.server_id.in_(ids)))} if ids else {}
    out = []
    now = utcnow()
    for s in sorted(dep.servers, key=lambda x: x.hostname):
        st = rows.get(s.id)
        out.append({
            "server_id": str(s.id), "hostname": s.hostname,
            "state": None if st is None else {
                "collected_at": st.collected_at, "stale": now - _aware(st.received_at) > STALE_AFTER, "score": st.score,
                "grade": security.grade(st.score), "security_updates": st.security_updates,
                "security_updates_since": st.security_updates_since, "failed_logins_1h": st.failed_logins_1h,
                "reboot_required": st.reboot_required,
                "findings": [c for c in st.checks if c["status"] in ("fail", "warn")],
                "packages": [p for p in ((st.facts.get("system") or {}).get("upgradable") or {}).get("packages", []) if p.get("security")][:50],
            },
        })
    return out


def regressions(db: Session, dep: Deployment) -> tuple[list[dict], Run | None]:
    """Checks failing in the latest scan that passed in one of the scans before it."""
    scans = db.scalars(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.security_scan,
                                         Run.status == RunStatus.succeeded).order_by(Run.created_at.desc())
                       .limit(REGRESSION_LOOKBACK + 1)).all()
    if len(scans) < 2:
        return [], scans[0] if scans else None
    latest, earlier = scans[0], scans[1:]

    def statuses(run: Run) -> dict[tuple[str, str], str]:
        return {(g["hostname"], c["id"]): c["status"] for g in (run.result or {}).get("servers", []) for c in g["checks"]}

    passed_before = set()
    for r in earlier:
        passed_before |= {k for k, v in statuses(r).items() if v == "pass"}
    out = []
    for g in (latest.result or {}).get("servers", []):
        for c in g["checks"]:
            if c["status"] == "fail" and (g["hostname"], c["id"]) in passed_before:
                out.append({"where": g["hostname"], "id": c["id"], "label": c["label"], "severity": c.get("severity"), "detail": c["detail"]})
    return out, latest
