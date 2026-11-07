"""Existing client setups: servers a client already runs, which Launchpad only monitors.

Safety rules (docs/decisions.md D21):
- An existing setup never runs the tier install playbooks. Its "preflight" is a read-only scan
  (playbooks/discover.yml) and its only install is the agent-only playbook (playbooks/agent.yml).
- Launchpad never generates or stores a MariaDB root or Administrator password for it.
- Every agent install still goes through plan -> recorded approval -> execute; production stages need an admin.

The scan also suggests a free bench name and port set, for a later second setup on the same server.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Deployment, DeploymentStatus, Run, RunStatus, RunStep, RunStepStatus, Server
from app.models.base import utcnow
from app.services import ansible_run, preflight, secrets, ssh_keys
from app.services.ansible_run import PlaybookOutcome
from app.services.masking import Masker

KIND = "existing"
SCAN_PLAYBOOK = "discover.yml"
AGENT_PLAYBOOK = "agent.yml"
REPORT_TASK = "Launchpad scan report"

# Run steps for an existing setup's plan/install: the agent-only playbook's two parts.
STEPS: list[tuple[str, str]] = [
    ("prepare", "Check the server and the bench (read-only)"),
    ("monitoring", "Install / update the Launchpad agent (nothing else changes)"),
]

DEFAULT_BENCH_USER = "frappe"
DEFAULT_BENCH_DIR = "frappe-bench"
BENCH_USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
BENCH_PATH = re.compile(r"^/[A-Za-z0-9._/-]{1,250}$")
BENCH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# Bench's own default ports; a new bench on the same server shifts them all by the same offset.
BASE_PORTS = {"redis_cache": 13000, "redis_queue": 11000, "redis_socketio": 12000, "webserver_port": 8000, "socketio_port": 9000}

PASS, FAIL, WARN, SKIP = preflight.PASS, preflight.FAIL, preflight.WARN, preflight.SKIP


def is_existing(dep: Deployment) -> bool:
    return (dep.kind or "install") == KIND


def valid_bench_user(user: str) -> bool:
    return bool(BENCH_USER.match(user or ""))


def valid_bench_path(path: str) -> bool:
    return bool(BENCH_PATH.match(path or "")) and ".." not in path.split("/")


def bench_user(dep: Deployment) -> str:
    return dep.bench_user or DEFAULT_BENCH_USER


def bench_path(dep: Deployment) -> str:
    return (dep.bench_path or f"/home/{bench_user(dep)}/{DEFAULT_BENCH_DIR}").rstrip("/")


def extravars(dep: Deployment) -> dict:
    """The only variables the agent-only playbook gets besides the agent's own. No secrets."""
    return {"lp_bench_user": bench_user(dep), "lp_bench_path": bench_path(dep), "lp_tier": dep.tier}


def tier_for(servers: list[dict]) -> int:
    """Tier label for an existing setup, from its server roles (it isn't validated like a new install)."""
    if len(servers) <= 1:
        return 1
    if any(set(s.get("roles") or []) == {"web"} for s in servers):
        return 3
    return 2


# --------------------------------------------------------------------------- scan results (pure)


def _parse_scan(report: dict) -> dict:
    raw = report.get("scan")
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(str(raw or "") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _version_tuple(text: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(text or ""))[:3]
    return tuple(int(n) for n in nums)


def suggest_new_bench(benches: list[dict], listening: list[int], parent: str) -> dict:
    """A bench name and port set that clash with nothing on this server.

    Name: frappe-bench if free in `parent`, else frappe-bench-2, -3, ... Ports: bench's defaults
    shifted by the smallest offset at which none is listening or claimed by another bench.
    """
    parent = parent.rstrip("/") or "/home/frappe"
    taken = {b.get("name") for b in benches if str(b.get("path", "")).rsplit("/", 1)[0] == parent}
    for b in benches:
        if str(b.get("path", "")).rsplit("/", 1)[0] == parent:
            taken.update(b.get("siblings") or [])
    name, n = DEFAULT_BENCH_DIR, 1
    while name in taken:
        n += 1
        name = f"{DEFAULT_BENCH_DIR}-{n}"
    used = {int(p) for p in listening if str(p).isdigit()}
    for b in benches:
        used.update(int(p) for p in (b.get("ports") or {}).values() if isinstance(p, int))
    offset = 0
    while any(base + offset in used for base in BASE_PORTS.values()) and offset < 500:
        offset += 1
    return {"name": name, "path": f"{parent}/{name}", "ports": {k: v + offset for k, v in BASE_PORTS.items()}}


def pick_bench(benches: list[dict], user: str | None, path: str | None) -> tuple[dict | None, str]:
    """The bench to monitor: the configured path, or the only bench found. ('', reason) when unclear."""
    if path:
        match = next((b for b in benches if str(b.get("path", "")).rstrip("/") == path.rstrip("/")), None)
        if match is None:
            found = ", ".join(f"{b.get('path')} ({b.get('user')})" for b in benches) or "none"
            return None, f"No bench at {path}. Benches found: {found}."
        if user and match.get("user") and match.get("user") != user:
            return None, f"{path} belongs to {match.get('user')}, not {user}. Change the bench user to {match.get('user')}."
        return match, ""
    if len(benches) == 1:
        return benches[0], ""
    if not benches:
        return None, "No Frappe bench found under /home, /opt or /srv."
    return None, "Several benches found. Pick the one to monitor: " + ", ".join(str(b.get("path")) for b in benches)


def _check(cid: str, label: str, status: str, detail: str) -> dict:
    return {"id": cid, "label": label, "status": status, "detail": detail}


def evaluate_server(dep: Deployment, server: Server, report: dict | None, unreachable: str | None, primary: bool) -> tuple[list[dict], dict]:
    """(checks, scan facts) for one server."""
    if unreachable is not None or report is None:
        msg = preflight._ssh_hint(unreachable or "", server) if unreachable is not None else "No facts were reported."
        rest = [("sudo", "Passwordless sudo"), ("python", "System Python")] + ([("bench", "Bench")] if primary else [])
        return [_check("ssh", "SSH reachable", FAIL, msg)] + [_check(c, label, SKIP, "Skipped: SSH failed") for c, label in rest], {}

    scan = _parse_scan(report)
    checks = [_check("ssh", "SSH reachable", PASS, f"Connected as {server.ssh_user}@{preflight.ssh_address(server)}:{server.ssh_port}")]
    dist, ver = str(report.get("distribution", "")), str(report.get("distribution_version", ""))
    checks.append(_check("os", "Operating system", PASS if dist in ("Ubuntu", "Debian") else WARN,
                         f"{dist or 'Unknown'} {ver}".strip() + ("" if dist in ("Ubuntu", "Debian") else ". The agent is only tested on Ubuntu.")))
    if preflight._as_bool(report.get("sudo_ok")):
        checks.append(_check("sudo", "Passwordless sudo", PASS, f"{server.ssh_user} can sudo without a password"))
    else:
        checks.append(_check("sudo", "Passwordless sudo", FAIL, f"{server.ssh_user} can't sudo without a password, which installing the "
                             f"agent needs. Add '{server.ssh_user} ALL=(ALL) NOPASSWD:ALL' to /etc/sudoers.d/launchpad."))

    py = str(scan.get("python3") or "")
    if not scan:
        err = str(report.get("scan_error") or "").strip()
        checks.append(_check("python", "System Python", FAIL, f"The scan didn't run{': ' + err if err else ''}. Is /usr/bin/python3 installed?"))
    elif _version_tuple(py) >= (3, 8):
        checks.append(_check("python", "System Python", PASS, f"Python {py}"))
    else:
        checks.append(_check("python", "System Python", FAIL, f"Python {py or 'unknown'}. The agent needs 3.8 or newer."))

    benches = [b for b in scan.get("benches") or [] if isinstance(b, dict)]
    if primary:
        chosen, why = pick_bench(benches, dep.bench_user, dep.bench_path)
        if chosen is None:
            checks.append(_check("bench", "Bench", FAIL if scan else SKIP, why or "Skipped: the scan didn't run"))
        else:
            sites = chosen.get("sites") or []
            checks.append(_check("bench", "Bench", PASS, f"{chosen.get('path')} (user {chosen.get('user')}): Frappe "
                                 f"{chosen.get('frappe_version') or 'unknown'}, {len(sites)} site{'s' if len(sites) != 1 else ''}"))
            bench_py = str(chosen.get("python") or "")
            if _version_tuple(bench_py) < (3, 9):
                checks.append(_check("bench_python", "Bench Python", WARN, f"The bench runs Python {bench_py or 'unknown'}. Server "
                                     "metrics work, but site, worker and backup health need 3.9 or newer."))
            if dep.site_name and sites and dep.site_name not in sites:
                checks.append(_check("site", "Site", WARN, f"{dep.site_name} isn't on this bench. Sites found: {', '.join(sites[:10])}."
                                     " All sites on the bench are monitored."))
    elif "app" in server.roles:
        checks.append(_check("bench", "Bench", PASS, f"{len(benches)} bench(es) found. Only the primary app server reports Frappe health."))
    return checks, scan


def evaluate(dep: Deployment, outcome: PlaybookOutcome) -> dict:
    from app.services import deploy  # noqa: PLC0415 (deploy imports this module)

    apps = deploy.app_servers(dep)
    primary = apps[0].hostname if apps else None
    servers_out, discovery = [], {}
    for s in sorted(dep.servers, key=lambda x: x.hostname):
        checks, scan = evaluate_server(dep, s, outcome.reports.get(s.hostname), outcome.unreachable.get(s.hostname), s.hostname == primary)
        servers_out.append({"hostname": s.hostname, "address": preflight.ssh_address(s), "roles": list(s.roles), "checks": checks})
        if scan:
            benches = [b for b in scan.get("benches") or [] if isinstance(b, dict)]
            chosen, _ = pick_bench(benches, dep.bench_user, dep.bench_path) if s.hostname == primary else (None, "")
            parent = str(chosen.get("path", "")).rsplit("/", 1)[0] if chosen else f"/home/{bench_user(dep)}"
            discovery[s.hostname] = {
                "os": f"{s.os_name or ''} {s.os_version or ''}".strip(),
                "python3": scan.get("python3"),
                "benches": benches,
                "services": scan.get("services") or {},
                "listening": (scan.get("listening") or [])[:200],
                "new_bench": suggest_new_bench(benches, scan.get("listening") or [], parent) if "app" in s.roles else None,
                "monitored_bench": chosen.get("path") if chosen else None,
            }
    counts = {PASS: 0, FAIL: 0, WARN: 0, SKIP: 0}
    for srv in servers_out:
        for c in srv["checks"]:
            counts[c["status"]] += 1
    return {"servers": servers_out, "discovery": discovery, "scanned_at": utcnow().isoformat(),
            "summary": {**counts, "passed": counts[FAIL] == 0 and counts[SKIP] == 0}}


def apply_discovery(dep: Deployment, result: dict) -> None:
    """Remember what the scan found; fill in the bench when it was left blank and only one was found."""
    dep.discovery = {"scanned_at": result.get("scanned_at"), "servers": result.get("discovery") or {}}
    from app.services import deploy  # noqa: PLC0415

    apps = deploy.app_servers(dep)
    if not apps:
        return
    found = (result.get("discovery") or {}).get(apps[0].hostname) or {}
    path = found.get("monitored_bench")
    bench = next((b for b in found.get("benches") or [] if b.get("path") == path), None)
    if bench:
        if not dep.bench_path:
            dep.bench_path = bench["path"]
        if not dep.bench_user and bench.get("user"):
            dep.bench_user = bench["user"]
        if bench.get("frappe_version"):
            dep.frappe_version = str(bench["frappe_version"])[:32]
        # Installed apps stay in `discovery` (with versions); dep.apps is the install wizard's app list.


# --------------------------------------------------------------------------- running the scan


def run_scan(playbook: str, inventory: dict, private_key: str, on_line: Callable[[str], None] | None = None) -> PlaybookOutcome:
    reports: dict[str, dict] = {}

    def on_event(event: dict) -> None:
        if event.get("stdout") and on_line:
            on_line(event["stdout"])
        data = event.get("event_data", {})
        if event.get("event") == "runner_on_ok" and data.get("task") == REPORT_TASK:
            reports[data.get("host")] = (data.get("res") or {}).get("msg", {})

    outcome = ansible_run.run(playbook, inventory, private_key, on_event=on_event)
    outcome.reports = reports
    return outcome


def execute_scan(db: Session, run: Run, runner: Callable[..., PlaybookOutcome] = run_scan) -> Run:
    """The read-only scan, run as an existing setup's preflight. Commits progress as it goes."""
    dep = run.deployment
    step = RunStep(run_id=run.id, position=1, name="Scan (read-only)", status=RunStepStatus.running, started_at=utcnow())
    db.add(step)
    run.status, run.started_at = RunStatus.running, utcnow()
    db.commit()
    masker, lines = Masker(), []
    try:
        secret = ssh_keys.private_key_secret(db, dep.client_id)
        if secret is None:
            raise RuntimeError("This client has no SSH key yet. Generate one on the client page first.")
        private_key = secrets.read(db, secret, purpose=f"scan run {run.id}")
        masker.add(private_key)
        db.commit()
        playbook = get_settings().ansible_dir / "playbooks" / SCAN_PLAYBOOK
        outcome = runner(str(playbook), preflight.build_inventory(dep), private_key, on_line=lambda line: lines.append(masker(line)))
        del private_key
        for s in dep.servers:
            rep = outcome.reports.get(s.hostname)
            if rep:
                s.os_name = str(rep.get("distribution", ""))[:64] or None
                s.os_version = str(rep.get("distribution_version", ""))[:64] or None
        result = evaluate(dep, outcome)
        apply_discovery(dep, result)
        passed = result["summary"]["passed"]
        run.result = result
        run.status = RunStatus.succeeded if passed else RunStatus.failed
        run.error_summary = None if passed else f"{result['summary'][FAIL] + result['summary'][SKIP]} check(s) failed"
        step.status = RunStepStatus.succeeded if passed else RunStepStatus.failed
        step.log = masker(outcome.stdout) or "\n".join(lines)
        if dep.status in (DeploymentStatus.validated, DeploymentStatus.preflight_passed, DeploymentStatus.draft):
            dep.status = DeploymentStatus.preflight_passed if passed else DeploymentStatus.validated
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        msg = masker(str(exc)) or exc.__class__.__name__
        run.status, run.error_summary = RunStatus.failed, msg[:1000]
        step.status, step.error_message, step.log = RunStepStatus.failed, msg[:1000], "\n".join(lines)
    finally:
        run.finished_at = step.finished_at = utcnow()
        db.commit()
    return run
