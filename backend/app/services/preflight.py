"""Preflight: run the read-only preflight playbook and turn its facts into pass/fail checks.

Rules live here (not in YAML) so they're unit-tested. The playbook only collects facts.
"""

import ast
import socket
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core import standards
from app.core.config import get_settings
from app.models import Deployment, DeploymentStatus, Run, RunStatus, RunStep, RunStepStatus, Server
from app.models.base import utcnow
from app.services import secrets, ssh_keys
from app.services.masking import Masker

REPORT_TASK = "Launchpad preflight report"

PASS, FAIL, WARN, SKIP = "pass", "fail", "warn", "skip"

CHECK_LABELS = {
    "ssh": "SSH reachable",
    "os": "Operating system",
    "sudo": "Passwordless sudo",
    "cpu": "CPU",
    "ram": "Memory",
    "disk": "Disk",
    "ports": "Required ports free",
    "network": "Private network",
    "dns": "DNS for site",
}


def check(cid: str, status: str, detail: str) -> dict:
    return {"id": cid, "label": CHECK_LABELS[cid], "status": status, "detail": detail}


# --------------------------------------------------------------------------- inventory


def ssh_address(server: Server) -> str:
    return server.public_ip or server.private_ip or server.hostname


def build_inventory(deployment: Deployment) -> dict:
    hosts = {}
    multi = deployment.tier in (2, 3)
    for s in deployment.servers:
        peers = [o.private_ip for o in deployment.servers if multi and o.id != s.id and o.private_ip]
        hosts[s.hostname] = {
            "ansible_host": ssh_address(s),
            "ansible_port": s.ssh_port,
            "ansible_user": s.ssh_user,
            "lp_roles": list(s.roles),
            "lp_peers": peers,
        }
    return {"all": {"hosts": hosts}}


# --------------------------------------------------------------------------- running ansible


@dataclass
class PlaybookOutcome:
    reports: dict[str, dict] = field(default_factory=dict)  # host -> report facts
    unreachable: dict[str, str] = field(default_factory=dict)  # host -> message
    failed: dict[str, str] = field(default_factory=dict)  # host -> first failure message
    stdout: str = ""
    rc: int = 0
    status: str = "successful"


def _event_msg(res: dict) -> str:
    return str(res.get("msg") or res.get("stderr") or res.get("module_stderr") or "")[:500]


def run_playbook(playbook: str, inventory: dict, private_key: str, on_line: Callable[[str], None] | None = None) -> PlaybookOutcome:
    """Run a playbook with ansible-runner. Imported lazily: ansible doesn't run on Windows."""
    import ansible_runner  # noqa: PLC0415

    settings = get_settings()
    outcome = PlaybookOutcome()
    known_hosts = settings.ssh_known_hosts_file
    known_hosts.parent.mkdir(parents=True, exist_ok=True)

    def handle(event: dict) -> bool:
        data = event.get("event_data", {})
        host = data.get("host")
        if event.get("stdout") and on_line:
            on_line(event["stdout"])
        name = event.get("event")
        res = data.get("res", {}) or {}
        if name == "runner_on_ok" and data.get("task") == REPORT_TASK:
            outcome.reports[host] = res.get("msg", {})
        elif name == "runner_on_unreachable":
            outcome.unreachable[host] = _event_msg(res)
        elif name == "runner_on_failed" and not data.get("ignore_errors"):
            outcome.failed.setdefault(host, _event_msg(res))
        return True

    with tempfile.TemporaryDirectory(prefix="lp-run-") as tmp:
        r = ansible_runner.run(
            private_data_dir=tmp,
            playbook=str(Path(playbook).resolve()),
            inventory=inventory,
            ssh_key=private_key,
            envvars={
                "ANSIBLE_HOST_KEY_CHECKING": "True",
                "ANSIBLE_SSH_ARGS": f"-o StrictHostKeyChecking=accept-new -o UserKnownHostsFile={known_hosts} "
                "-o ControlMaster=auto -o ControlPersist=60s -o ConnectTimeout=15",
                "ANSIBLE_TIMEOUT": "20",
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_RETRY_FILES_ENABLED": "False",
                "ANSIBLE_PYTHON_INTERPRETER": "auto_silent",
                "ANSIBLE_DEPRECATION_WARNINGS": "False",
            },
            event_handler=handle,
            quiet=True,
            timeout=900,
        )
        outcome.rc = r.rc
        outcome.status = r.status
        try:
            outcome.stdout = r.stdout.read()
        except Exception:  # noqa: BLE001
            outcome.stdout = ""
    return outcome


# --------------------------------------------------------------------------- evaluation


def _as_int(v: Any) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _as_bool(v: Any) -> bool:
    return v is True or str(v).strip().lower() == "true"


def _as_list(v: Any) -> list:
    if isinstance(v, list):
        return v
    if isinstance(v, str) and v.strip().startswith("["):
        try:
            return ast.literal_eval(v)
        except (ValueError, SyntaxError):
            return []
    return []


def listening_ports(lines: list[str]) -> set[int]:
    """Parse `ss -Htln` output: State Recv-Q Send-Q Local:Port Peer:Port."""
    ports = set()
    for line in lines:
        parts = line.split()
        if len(parts) >= 4:
            port = parts[3].rsplit(":", 1)[-1]
            if port.isdigit():
                ports.add(int(port))
    return ports


def required_ports(roles: list[str]) -> list[tuple[int, str]]:
    ports = []
    if "web" in roles:
        ports += [(p, "HTTP" if p == 80 else "HTTPS") for p in standards.PUBLIC_PORTS]
    if "app" in roles:
        ports.append((standards.REDIS_PORT, "Redis"))
    if "db" in roles:
        ports.append((standards.MARIADB_PORT, "MariaDB"))
    return ports


def _ssh_hint(msg: str, server: Server) -> str:
    low = msg.lower()
    if "permission denied" in low:
        return (f"Key not accepted for {server.ssh_user}. Add the client's public key to "
                f"/home/{server.ssh_user}/.ssh/authorized_keys on this server.")
    if "timed out" in low or "no route" in low:
        return (f"Couldn't connect to {ssh_address(server)}:{server.ssh_port}. Check the IP, that the server is "
                "running, and that the firewall/security group allows SSH from Launchpad.")
    if "connection refused" in low:
        return f"Port {server.ssh_port} refused the connection. Is sshd running on that port?"
    if "host key" in low:
        return "The server's host key changed since the last run. If the server was rebuilt, an admin must clear its known host entry."
    return msg or "Unreachable"


def evaluate_server(
    server: Server, report: dict | None, unreachable_msg: str | None, tier: int, frappe_version: str = "version-15"
) -> list[dict]:
    if unreachable_msg is not None or report is None:
        msg = _ssh_hint(unreachable_msg or "", server) if unreachable_msg is not None else "No facts were reported."
        checks = [check("ssh", FAIL, msg)]
        checks += [check(c, SKIP, "Skipped: SSH failed") for c in ("os", "sudo", "cpu", "ram", "disk", "ports")]
        if tier in (2, 3):
            checks.append(check("network", SKIP, "Skipped: SSH failed"))
        return checks

    checks = [check("ssh", PASS, f"Connected as {server.ssh_user}@{ssh_address(server)}:{server.ssh_port}")]

    dist, ver = str(report.get("distribution", "")), str(report.get("distribution_version", ""))
    releases = standards.supported_ubuntu(frappe_version)
    allowed = ", ".join(f"{standards.OS_DISTRIBUTION} {r}" for r in releases)
    if dist == standards.OS_DISTRIBUTION and ver in releases:
        checks.append(check("os", PASS, f"{dist} {ver}"))
    else:
        checks.append(check("os", FAIL, f"Found {dist or 'unknown'} {ver}. {frappe_version} needs {allowed}."))

    if _as_bool(report.get("sudo_ok")):
        checks.append(check("sudo", PASS, f"{server.ssh_user} can sudo without a password"))
    else:
        checks.append(check("sudo", FAIL, f"{server.ssh_user} can't sudo without a password. Add "
                             f"'{server.ssh_user} ALL=(ALL) NOPASSWD:ALL' to /etc/sudoers.d/launchpad."))

    tol = standards.MEASURED_TOLERANCE
    vcpus = _as_int(report.get("vcpus"))
    if vcpus < standards.MIN_VCPU:
        checks.append(check("cpu", FAIL, f"{vcpus} vCPU. Minimum is {standards.MIN_VCPU}."))
    elif server.vcpu and vcpus < server.vcpu:
        checks.append(check("cpu", WARN, f"{vcpus} vCPU, but the inventory says {server.vcpu}."))
    else:
        checks.append(check("cpu", PASS, f"{vcpus} vCPU"))

    mem_mb = _as_int(report.get("memtotal_mb"))
    mem_gb = mem_mb / 1024
    if mem_mb < standards.MIN_RAM_GB * 1024 * tol:
        checks.append(check("ram", FAIL, f"{mem_gb:.1f} GB RAM. Minimum is {standards.MIN_RAM_GB} GB."))
    elif server.ram_gb and mem_mb < server.ram_gb * 1024 * tol:
        checks.append(check("ram", WARN, f"{mem_gb:.1f} GB RAM, but the inventory says {server.ram_gb} GB."))
    elif mem_mb < standards.RECOMMENDED_RAM_GB * 1024 * tol:
        checks.append(check("ram", WARN, f"{mem_gb:.1f} GB RAM. Works, but {standards.RECOMMENDED_RAM_GB} GB+ is recommended."))
    else:
        checks.append(check("ram", PASS, f"{mem_gb:.1f} GB RAM"))

    disk_bytes = _as_int(report.get("root_size_bytes")) or _as_int(report.get("root_df_bytes"))
    disk_gb = disk_bytes / 1024**3
    if not disk_bytes:
        checks.append(check("disk", WARN, "Couldn't measure the size of /. Check it manually (df -h /)."))
    elif disk_gb < standards.MIN_DISK_GB * tol:
        checks.append(check("disk", FAIL, f"{disk_gb:.0f} GB on /. Minimum is {standards.MIN_DISK_GB} GB."))
    elif server.disk_gb and disk_gb < server.disk_gb * tol:
        checks.append(check("disk", WARN, f"{disk_gb:.0f} GB on /, but the inventory says {server.disk_gb} GB."))
    else:
        checks.append(check("disk", PASS, f"{disk_gb:.0f} GB on /"))

    in_use = listening_ports([str(x) for x in _as_list(report.get("listening"))])
    busy = [(p, name) for p, name in required_ports(list(server.roles)) if p in in_use]
    needed = ", ".join(str(p) for p, _ in required_ports(list(server.roles)))
    if busy:
        checks.append(check("ports", FAIL, "Already in use: " + ", ".join(f"{p} ({n})" for p, n in busy)
                             + ". Use a clean server, or stop the service using it."))
    else:
        checks.append(check("ports", PASS, f"{needed} free" if needed else "No ports required"))

    if tier in (2, 3):
        peers = _as_list(report.get("peers"))
        bad = [str(p[0]) for p in peers if isinstance(p, (list, tuple)) and len(p) == 2 and _as_bool(p[1])]
        if not peers:
            checks.append(check("network", WARN, "No other servers to check."))
        elif bad:
            checks.append(check("network", FAIL, f"Can't reach {', '.join(bad)} on the private network (TCP 22). "
                                 "Check the VPC/subnet and security groups."))
        else:
            checks.append(check("network", PASS, f"Reaches {', '.join(str(p[0]) for p in peers)} privately"))
    return checks


def resolve(name: str) -> set[str]:
    try:
        return {ai[4][0] for ai in socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)}
    except socket.gaierror:
        return set()


def dns_check(deployment: Deployment, web: Server, resolver: Callable[[str], set[str]] | None = None) -> dict:
    ips = (resolver or resolve)(deployment.site_name)
    site = deployment.site_name
    if not ips:
        status = FAIL if deployment.ssl_enabled else WARN
        extra = " Let's Encrypt needs it to issue the certificate." if deployment.ssl_enabled else ""
        return check("dns", status, f"{site} doesn't resolve yet. Add an A record pointing to {web.public_ip or 'the web server'}.{extra}")
    if not web.public_ip:
        return check("dns", WARN, f"{site} resolves to {', '.join(sorted(ips))}. The web server has no public IP to compare (load balancer?).")
    if web.public_ip in ips:
        return check("dns", PASS, f"{site} → {web.public_ip}")
    status = FAIL if deployment.ssl_enabled else WARN
    return check("dns", status, f"{site} resolves to {', '.join(sorted(ips))}, not the web server ({web.public_ip}).")


def evaluate(deployment: Deployment, outcome: PlaybookOutcome, resolver: Callable[[str], set[str]] | None = None) -> dict:
    servers_out = []
    for s in sorted(deployment.servers, key=lambda x: x.hostname):
        checks = evaluate_server(
            s, outcome.reports.get(s.hostname), outcome.unreachable.get(s.hostname), deployment.tier, deployment.frappe_version
        )
        if "web" in s.roles:
            checks.append(dns_check(deployment, s, resolver))
        servers_out.append({"hostname": s.hostname, "address": ssh_address(s), "roles": list(s.roles), "checks": checks})

    counts = {PASS: 0, FAIL: 0, WARN: 0, SKIP: 0}
    for srv in servers_out:
        for c in srv["checks"]:
            counts[c["status"]] += 1
    return {"servers": servers_out, "summary": {**counts, "passed": counts[FAIL] == 0 and counts[SKIP] == 0}}


# --------------------------------------------------------------------------- orchestration


def execute(db: Session, run: Run, runner: Callable[..., PlaybookOutcome] = run_playbook) -> Run:
    """Run preflight for `run` (already created, status pending). Commits progress as it goes."""
    deployment = run.deployment
    step = RunStep(run_id=run.id, position=1, name="Preflight checks", status=RunStepStatus.running, started_at=utcnow())
    db.add(step)
    run.status, run.started_at = RunStatus.running, utcnow()
    db.commit()

    masker = Masker()
    lines: list[str] = []

    try:
        secret = ssh_keys.private_key_secret(db, deployment.client_id)
        if secret is None:
            raise RuntimeError("This client has no SSH key yet. Generate one on the client page first.")
        private_key = secrets.read(db, secret, purpose=f"preflight run {run.id}")
        masker.add(private_key)
        db.commit()  # persist the secret-access audit entry

        playbook = get_settings().ansible_dir / "playbooks" / "preflight.yml"
        outcome = runner(str(playbook), build_inventory(deployment), private_key, on_line=lambda line: lines.append(masker(line)))
        del private_key

        result = evaluate(deployment, outcome)
        # Record what preflight learned about the OS.
        for s in deployment.servers:
            rep = outcome.reports.get(s.hostname)
            if rep:
                s.os_name = str(rep.get("distribution", ""))[:64] or None
                s.os_version = str(rep.get("distribution_version", ""))[:64] or None

        passed = result["summary"]["passed"]
        run.result = result
        run.status = RunStatus.succeeded if passed else RunStatus.failed
        run.error_summary = None if passed else f"{result['summary'][FAIL]} check(s) failed"
        step.status = RunStepStatus.succeeded if passed else RunStepStatus.failed
        step.log = masker(outcome.stdout) or "\n".join(lines)
        if deployment.status in (DeploymentStatus.validated, DeploymentStatus.preflight_passed, DeploymentStatus.draft):
            deployment.status = DeploymentStatus.preflight_passed if passed else DeploymentStatus.validated
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        msg = masker(str(exc)) or exc.__class__.__name__
        run.status = RunStatus.failed
        run.error_summary = msg[:1000]
        step.status = RunStepStatus.failed
        step.error_message = msg[:1000]
        step.log = "\n".join(lines)
    finally:
        now = utcnow()
        run.finished_at = step.finished_at = now
        db.commit()
    return run
