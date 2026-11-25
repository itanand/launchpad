"""Post-install verification (flow step 6).

Two parts, both read-only:
1. `verify.yml` collects facts on every server (services, bench processes, Redis, DB,
   scheduler, last backup, node_exporter). Rules live here so they're unit-tested.
2. From the Launchpad host, the site is checked the way a user reaches it: it loads, the SSL
   certificate is valid, the Administrator can log in, and socket.io answers.

Runs after every successful install, and on demand. Needs no approval: it changes nothing.
"""

import json
import socket
import ssl
import time
from collections.abc import Callable
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Deployment, Run, RunKind, RunStatus, RunStep, RunStepStatus, User
from app.models.base import utcnow
from app.services import ansible_run, audit, deploy, preflight, secrets, ssh_keys
from app.services.audit import AuditAction
from app.services.masking import Masker

REPORT_TASK = "Launchpad verify report"
PASS, FAIL, WARN, SKIP = "pass", "fail", "warn", "skip"

LABELS = {
    "ssh": "SSH reachable",
    "services": "System services",
    "processes": "Bench processes",
    "bench_commands": "Bench commands",
    "redis": "Redis reachable",
    "database": "Database reachable",
    "scheduler": "Scheduler enabled",
    "backup": "Last backup",
    "monitoring": "Monitoring (node_exporter)",
    "db_bind": "MariaDB network binding",
    "https": "Site loads",
    "certificate": "SSL certificate",
    "login": "Administrator login",
    "socketio": "Realtime (socket.io)",
}
CERT_WARN_DAYS = 14

# supervisorctl program name fragments -> what they are.
PROCESS_KINDS = [("frappe-web", "web"), ("schedule", "scheduler"), ("socketio", "socketio"), ("worker", "workers"), ("redis", "redis")]


class QueueUnavailable(Exception):
    pass


def check(cid: str, status: str, detail: str) -> dict:
    return {"id": cid, "label": LABELS[cid], "status": status, "detail": detail}


def _as_list(v: Any) -> list:
    return preflight._as_list(v)  # noqa: SLF001 — same tolerant parsing as preflight


def _as_dict(v: Any) -> dict:
    if isinstance(v, dict):
        return v
    if isinstance(v, str) and v.strip().startswith("{"):
        try:
            import ast  # noqa: PLC0415

            return ast.literal_eval(v)
        except (ValueError, SyntaxError):
            try:
                return json.loads(v)
            except ValueError:
                return {}
    return {}


def _as_int(v: Any, default: int = -1) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- server rules


def process_check(lines: list[str], primary: bool) -> dict:
    """Classify `supervisorctl status` lines and require web, workers and socketio (+ scheduler
    and Redis on the primary app server)."""
    lines = [ln for ln in lines if ln.strip()]
    if not lines:
        return check("processes", FAIL, "supervisorctl listed no processes. Is the bench production setup in place?")
    found: dict[str, int] = {}
    down = []
    for ln in lines:
        parts = ln.split()
        name, state = parts[0], parts[1] if len(parts) > 1 else "UNKNOWN"
        kind = next((k for frag, k in PROCESS_KINDS if frag in name), None)
        if state != "RUNNING":
            down.append(f"{name.split(':')[-1]} ({state})")
        elif kind:
            found[kind] = found.get(kind, 0) + 1
    required = ["web", "workers", "socketio"] + (["scheduler", "redis"] if primary else [])
    missing = [k for k in required if not found.get(k)]
    if down:
        return check("processes", FAIL, "Not running: " + ", ".join(down) + ". Check /home/frappe/frappe-bench/logs/.")
    if missing:
        return check("processes", FAIL, "Missing: " + ", ".join(missing))
    parts = [f"{found[k]} {k}" if k == "workers" else k for k in required]
    return check("processes", PASS, "Running: " + ", ".join(parts))


def db_bind_check(listening: list[str], server, tier: int) -> dict:
    addrs = []
    for ln in listening:
        parts = ln.split()
        if len(parts) >= 4 and parts[3].rsplit(":", 1)[-1] == "3306":
            addrs.append(parts[3].rsplit(":", 1)[0].strip("[]"))
    if not addrs:
        return check("db_bind", FAIL, "Nothing is listening on port 3306")
    wildcard = [a for a in addrs if a in ("0.0.0.0", "*", "::")]
    if tier == 1:
        if wildcard:
            return check("db_bind", WARN, "MariaDB listens on all interfaces. On a single server 127.0.0.1 is enough.")
        return check("db_bind", PASS, "Listens on " + ", ".join(addrs))
    if wildcard:
        return check("db_bind", FAIL, "MariaDB listens on all interfaces. It should bind to the private IP only.")
    if server.private_ip and server.private_ip in addrs:
        return check("db_bind", PASS, f"Bound to the private IP {server.private_ip}")
    return check("db_bind", FAIL, f"Listens on {', '.join(addrs)}, not the private IP {server.private_ip}. App servers can't connect.")


def backup_check(raw: str, enabled: bool) -> dict:
    if not enabled:
        return check("backup", SKIP, "Backups are off for this deployment")
    if not raw:
        return check("backup", FAIL, "No backup has run yet")
    try:
        st = json.loads(raw)
    except ValueError:
        return check("backup", FAIL, "The backup status file is unreadable")
    when = st.get("finished_at", "?")
    if not st.get("ok"):
        return check("backup", FAIL, f"The last backup ({when}) failed: {str(st.get('error', ''))[:400]}")
    size = sum(int(f.get("bytes", 0)) for f in st.get("files", []))
    detail = f"{when}: {len(st.get('files', []))} files, {size / 1024**2:.1f} MB"
    if st.get("s3") == "not configured":
        return check("backup", WARN, detail + ". Kept on the server only: no S3 bucket and keys are configured.")
    return check("backup", PASS, f"{detail}; {st.get('s3')}")


def evaluate_server(server, report: dict | None, unreachable: str | None, dep: Deployment, primary: bool) -> list[dict]:
    roles = list(server.roles)
    if unreachable is not None or report is None:
        msg = preflight._ssh_hint(unreachable or "", server) if unreachable is not None else "No facts were reported."  # noqa: SLF001
        return [check("ssh", FAIL, msg)]

    checks = [check("ssh", PASS, f"Connected to {preflight.ssh_address(server)}")]
    services = _as_dict(report.get("services"))
    down = [f"{name} ({state})" for name, state in services.items() if state != "active"]
    if down:
        checks.append(check("services", FAIL, "Not active: " + ", ".join(down)))
    else:
        checks.append(check("services", PASS, "Active: " + ", ".join(services) if services else "No services to check"))

    if "app" in roles:
        checks.append(process_check([str(x) for x in _as_list(report.get("supervisor"))], primary))
        if "bench_sudo_rc" in report:
            if _as_int(report.get("bench_sudo_rc")) == 0:
                checks.append(check("bench_commands", PASS, "The frappe user can manage the bench processes"))
            else:
                checks.append(check("bench_commands", FAIL, "bench restart won't work as the frappe user: 'sudo -n "
                                    "supervisorctl status' failed. " + str(report.get("bench_sudo_err", ""))[-200:]))
        pongs = [str(x).strip() for x in _as_list(report.get("redis"))]
        if not pongs:
            checks.append(check("redis", FAIL, "No Redis URLs in common_site_config.json"))
        elif all(p == "PONG" for p in pongs):
            checks.append(check("redis", PASS, f"Cache and queue answer PING ({len(pongs)} instances)"))
        else:
            checks.append(check("redis", FAIL, "Redis didn't answer: " + "; ".join(p or "no reply" for p in pongs)))
        if _as_int(report.get("db_rc")) == 0:
            apps = [ln.split()[0] for ln in str(report.get("db_out", "")).splitlines() if ln.strip() and not ln.startswith(" ")]
            checks.append(check("database", PASS, "Connected to the site database" + (f"; apps: {', '.join(apps[:8])}" if apps else "")))
        else:
            checks.append(check("database", FAIL, "bench couldn't reach the site database: " + str(report.get("db_out", ""))[-300:]))
        if primary:
            out = str(report.get("scheduler_out", "")).strip().splitlines()
            last = out[-1].strip().lower() if out else ""  # v16 prints true/false, older versions True/False
            if _as_int(report.get("scheduler_rc")) == 0 and last == "false":
                checks.append(check("scheduler", PASS, "Enabled for the site"))
            elif last == "true":
                checks.append(check("scheduler", FAIL, f"Inactive. Run: bench --site {dep.site_name} enable-scheduler"))
            else:
                checks.append(check("scheduler", WARN, "Couldn't read the scheduler state"))
            enabled = bool((dep.backup_config or {}).get("enabled", True))
            checks.append(backup_check(str(report.get("backup") or ""), enabled))

    if "db" in roles:
        checks.append(db_bind_check([str(x) for x in _as_list(report.get("listening"))], server, dep.tier))

    if _as_int(report.get("metrics_status")) == 200:
        checks.append(check("monitoring", PASS, "node_exporter answers on port 9100"))
    else:
        checks.append(check("monitoring", FAIL, "node_exporter didn't answer on 127.0.0.1:9100"))
    return checks


# --------------------------------------------------------------------------- site rules


def certificate_days(host: str, port: int = 443, timeout: float = 10) -> float:
    """Days until the site's certificate expires. Raises on TLS/connection errors."""
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=timeout) as sock, ctx.wrap_socket(sock, server_hostname=host) as tls:
        not_after = tls.getpeercert()["notAfter"]
    return (ssl.cert_time_to_seconds(not_after) - time.time()) / 86400


def site_checks(
    dep: Deployment,
    admin_password: str,
    client: httpx.Client | None = None,
    cert_days: Callable[[str], float] = certificate_days,
) -> list[dict]:
    scheme = "https" if dep.ssl_enabled else "http"
    base = f"{scheme}://{dep.site_name}"
    out: list[dict] = []
    http = client or httpx.Client(timeout=20, follow_redirects=True)
    try:
        try:
            r = http.get(f"{base}/api/method/ping")
            if r.status_code == 200 and "pong" in r.text:
                out.append(check("https", PASS, f"{base} answers (HTTP 200, ping → pong)"))
            else:
                out.append(check("https", FAIL, f"{base}/api/method/ping returned HTTP {r.status_code}"))
        except httpx.HTTPError as exc:
            out.append(check("https", FAIL, f"Couldn't load {base}: {exc.__class__.__name__}: {str(exc)[:200]}"))
            out += [check(c, SKIP, "Skipped: the site didn't load") for c in ("login", "socketio")]
            if dep.ssl_enabled:
                out.insert(1, check("certificate", SKIP, "Skipped: the site didn't load"))
            return out

        if dep.ssl_enabled:
            try:
                days = cert_days(dep.site_name)
                status = PASS if days > CERT_WARN_DAYS else WARN if days > 0 else FAIL
                out.append(check("certificate", status, f"Valid, expires in {days:.0f} days (certbot renews automatically)"
                                 if days > 0 else "Expired"))
            except Exception as exc:  # noqa: BLE001 — any TLS failure is a failed check
                out.append(check("certificate", FAIL, f"TLS check failed: {str(exc)[:200]}"))

        try:
            r = http.post(f"{base}/api/method/login", data={"usr": "Administrator", "pwd": admin_password})
            ok = r.status_code == 200 and "Logged In" in r.text
            who = http.get(f"{base}/api/method/frappe.auth.get_logged_user") if ok else None
            if ok and who is not None and "Administrator" in who.text:
                out.append(check("login", PASS, "Administrator logs in with the stored password"))
            else:
                out.append(check("login", FAIL, f"Login failed (HTTP {r.status_code})"))
                ok = False
            s = http.get(f"{base}/socket.io/", params={"EIO": "4", "transport": "polling"})
            if s.status_code == 200 and s.text.startswith("0"):
                out.append(check("socketio", PASS, "socket.io handshake succeeds through nginx"))
            else:
                out.append(check("socketio", FAIL, f"socket.io handshake returned HTTP {s.status_code}"))
            if ok:
                http.get(f"{base}/api/method/logout")
        except httpx.HTTPError as exc:
            out.append(check("login", FAIL, f"Request failed: {exc.__class__.__name__}"))
    finally:
        if client is None:
            http.close()
    return out


# --------------------------------------------------------------------------- orchestration


def summarize(groups: list[dict]) -> dict:
    counts = {PASS: 0, FAIL: 0, WARN: 0, SKIP: 0}
    for g in groups:
        for c in g["checks"]:
            counts[c["status"]] += 1
    return {**counts, "passed": counts[FAIL] == 0}


def create_run(db: Session, dep: Deployment, user: User | None) -> Run:
    run = Run(deployment_id=dep.id, kind=RunKind.verify, status=RunStatus.pending, requested_by_id=user.id if user else None)
    run.steps = [RunStep(position=1, name="Server checks"), RunStep(position=2, name="Site checks (from Launchpad)")]
    db.add(run)
    db.flush()
    return run


def _shared_paths(dep: Deployment) -> dict:
    """A second bench on a shared server (Phase 16) has its own bench directory and backup status file."""
    shared = deploy.shared_vars(dep)
    if not shared:
        return {}
    return {"lp_bench_path": dep.bench_path, "lp_backup_status_file": f".launchpad/last_backup-{shared['lp_bench_dir']}.json"}


def start(db: Session, dep: Deployment, user: User | None, request=None) -> Run:
    """Create and queue a verify run. Raises QueueUnavailable if the broker is down."""
    from app.workers import tasks  # noqa: PLC0415

    run = create_run(db, dep, user)
    audit.record(
        db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
        details={"kind": "verify", "deployment": str(dep.id), "site_name": dep.site_name}, request=request,
    )
    db.commit()
    try:
        run.celery_task_id = tasks.enqueue_verify(run.id)
    except Exception:  # noqa: BLE001 — broker down
        run.status = RunStatus.failed
        run.error_summary = "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise QueueUnavailable(run.error_summary) from None
    db.commit()
    return run


def execute(
    db: Session,
    run: Run,
    runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run,
    http_client: httpx.Client | None = None,
    cert_days: Callable[[str], float] = certificate_days,
) -> Run:
    dep = run.deployment
    s_servers, s_site = run.steps[0], run.steps[1]
    masker = Masker()
    run.status, run.started_at = RunStatus.running, utcnow()
    s_servers.status, s_servers.started_at = RunStepStatus.running, utcnow()
    db.commit()
    reports: dict[str, dict] = {}
    lines: list[str] = []

    def on_event(event: dict) -> None:
        if event.get("stdout"):
            lines.append(masker(event["stdout"]))
        data = event.get("event_data", {}) or {}
        if event.get("event") == "runner_on_ok" and data.get("task") == REPORT_TASK:
            reports[data.get("host")] = (data.get("res") or {}).get("msg", {})

    try:
        key_secret = ssh_keys.private_key_secret(db, dep.client_id)
        if key_secret is None:
            raise RuntimeError("This client has no SSH key")
        private_key = secrets.read(db, key_secret, purpose=f"verify run {run.id}")
        creds = deploy.read_credentials(db, dep, purpose=f"verify run {run.id}")
        admin_password = creds["site_admin_password"]
        for v in (private_key, *creds.values()):
            masker.add(v)
        db.commit()

        playbook = str(get_settings().ansible_dir / "playbooks" / "verify.yml")
        outcome = runner(playbook, deploy.build_inventory(dep), private_key,
                         extravars={"lp_site_name": dep.site_name, **_shared_paths(dep)}, on_event=on_event, timeout=900)
        del private_key
        primary = (deploy.app_servers(dep) or [None])[0]
        groups = []
        for s in sorted(dep.servers, key=lambda x: x.hostname):
            checks = evaluate_server(s, reports.get(s.hostname), outcome.unreachable.get(s.hostname), dep,
                                     primary is not None and s.id == primary.id)
            groups.append({"hostname": s.hostname, "address": preflight.ssh_address(s), "roles": list(s.roles), "checks": checks})
        s_servers.log = "\n".join(lines)
        s_servers.status = RunStepStatus.succeeded if all(c["status"] != FAIL for g in groups for c in g["checks"]) else RunStepStatus.failed
        s_servers.finished_at = utcnow()
        s_site.status, s_site.started_at = RunStepStatus.running, utcnow()
        db.commit()

        site = site_checks(dep, admin_password, http_client, cert_days)
        del admin_password, creds
        site = [{**c, "detail": masker(c["detail"])} for c in site]
        scheme = "https" if dep.ssl_enabled else "http"
        groups.append({"hostname": dep.site_name, "address": f"{scheme}://{dep.site_name}", "roles": ["site"], "checks": site})
        s_site.status = RunStepStatus.failed if any(c["status"] == FAIL for c in site) else RunStepStatus.succeeded
        s_site.log = "\n".join(f"[{c['status']}] {c['label']}: {c['detail']}" for c in site)
        s_site.finished_at = utcnow()

        summary = summarize(groups)
        run.result = {"servers": groups, "summary": summary}
        run.status = RunStatus.succeeded if summary["passed"] else RunStatus.failed
        run.error_summary = None if summary["passed"] else f"{summary[FAIL]} check(s) failed"
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        msg = masker(str(exc)) or exc.__class__.__name__
        run.status = RunStatus.failed
        run.error_summary = msg[:1000]
        for st in (s_servers, s_site):
            if st.status in (RunStepStatus.running, RunStepStatus.pending):
                st.status = RunStepStatus.failed if st.status == RunStepStatus.running else RunStepStatus.skipped
                st.finished_at = utcnow()
        s_servers.log = s_servers.log or "\n".join(lines)
        s_servers.error_message = s_servers.error_message or msg[:1000]
    finally:
        run.finished_at = utcnow()
        db.commit()
    return run
