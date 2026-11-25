"""Hardening (Phase 19B) and patch management (Phase 19C), docs/decisions.md D27.

Both follow the fixed flow: plan -> recorded approval -> execute, with live masked logs.

Hardening: `harden.yml` runs only the tags the engineer picked (each tag is one fix from the scan), first in
check mode (the plan, with diffs), then for real once approved. A fresh security scan follows every run.

Patching: the plan refreshes the package lists and records exactly which packages each server would update.
The approved run backs up the site, installs that package set (Ubuntu may have published a newer build of a
package in between; the newest is installed), reboots if needed and allowed, and checks services and the
site. Servers are patched one at a time. Production: an admin approves, with a downtime window recorded on
the approval; the run waits for the window and refuses to start after it ends. No automatic reboots outside it.
"""

import re
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import standards
from app.core.config import get_settings
from app.models import Deployment, Run, RunKind, RunStatus, RunStep, RunStepStatus, User, UserRole
from app.models.base import utcnow
from app.services import ansible_run, deploy, existing, integrations, preflight, secrets, security, ssh_keys
from app.services.masking import Masker

PLAN_MAX_AGE = timedelta(hours=24)
WINDOW_MAX_AHEAD = timedelta(days=14)
WINDOW_MIN_MINUTES, WINDOW_MAX_MINUTES = 15, 480
PLAN_KINDS = {"harden": RunKind.harden_plan, "patch": RunKind.patch_plan}
RUN_FOR_PLAN = {RunKind.harden_plan: RunKind.harden, RunKind.patch_plan: RunKind.patch}
OP_KINDS = (RunKind.harden_plan, RunKind.harden, RunKind.patch_plan, RunKind.patch)
# Changes that restart services or the server: never at the same time as an install or another change.
CHANGING = (RunKind.plan, RunKind.execute, RunKind.restore_test, RunKind.harden, RunKind.patch, RunKind.migration,
            RunKind.migration_rollback)

PLAN_TASK = "Launchpad patch plan"
RESULT_TASK = "Launchpad patch result"

# Hardening tags: what each does, and what users or services notice. existing_ok=False: never on a setup
# Launchpad didn't build (it would change the client's network layout).
TAGS: dict[str, dict] = {
    "ssh": {"label": "SSH: keys only, no root login, 4 attempts", "notice": "Password logins stop working.",
            "existing_ok": True},
    "accounts": {"label": "Lock accounts without a password", "notice": None, "existing_ok": True},
    "firewall": {"label": "Firewall: deny by default, only the ports this server needs",
                 "notice": "Ports not needed by the server's role close.", "existing_ok": False},
    "redis": {"label": "System Redis on loopback, protected mode", "notice": "Restarts redis-server.", "existing_ok": False},
    "mariadb": {"label": "MariaDB: no anonymous or remote root users; bind privately",
                "notice": "Restarts MariaDB if the binding changes (a few seconds of downtime).", "existing_ok": False},
    "fail2ban": {"label": "fail2ban with the sshd jail", "notice": None, "existing_ok": True},
    "time": {"label": "NTP time sync", "notice": None, "existing_ok": True},
    "auto_updates": {"label": "Automatic updates per policy (production off, no automatic reboot)", "notice": None,
                     "existing_ok": True},
    "files": {"label": "site_config.json 600, private files closed to other users", "notice": None, "existing_ok": True},
    "frappe_dev": {"label": "Frappe: developer mode and tests off", "notice": None, "existing_ok": True},
    "frappe_login": {"label": "Frappe: lockout after 5 failed logins, password policy, 12 h sessions",
                     "notice": "Users are logged out after 12 hours.", "existing_ok": True},
    "frappe_2fa": {"label": "Frappe: two-factor login for System Managers",
                   "notice": "System Managers set up an authenticator app at their next login.", "existing_ok": True},
    "frappe_signup": {"label": "Frappe: public signup off", "notice": "Visitors can't create accounts.", "existing_ok": True},
    "frappe_backup_encryption": {"label": "Frappe: encrypt backups",
                                 "notice": "Restores need the site's encryption key (kept in site_config.json).",
                                 "existing_ok": True},
    "nginx": {"label": "Nginx: hide version, TLS 1.2+, security headers", "notice": "nginx reloads.", "existing_ok": True},
}
# A step per area of a hardening run, from the task name prefix.
HARDEN_STEP_OF = {"SSH": 1, "Accounts": 1, "Firewall": 2, "Redis": 2, "MariaDB": 2, "fail2ban": 3, "Time": 3,
                  "Automatic updates": 3, "Files": 4, "Frappe": 4, "Nginx": 5}
HARDEN_STEPS = ["SSH and accounts", "Firewall, Redis and MariaDB", "Services and updates", "Files and Frappe settings",
                "Nginx", "Re-scan"]
PATCH_STEP_OF = {"Pre-check": 1, "Backup": 1, "Update": 2, "Reboot": 3, "Health": 4}
PATCH_STEPS = ["Pre-checks and backup", "Install updates", "Reboot if needed", "Health checks", "Verification"]
# Packages that need a reboot to take effect.
REBOOT_PACKAGES = re.compile(r"^(linux-(image|modules|headers|generic|virtual|aws|azure|gcp|oracle)|libc6|systemd|dbus|libssl3|openssl)")


class OpError(Exception):
    pass


# --------------------------------------------------------------------------- inputs


def available_tags(dep: Deployment) -> dict[str, dict]:
    if existing.is_existing(dep):
        return {k: v for k, v in TAGS.items() if v["existing_ok"]}
    return dict(TAGS)


def suggested_tags(db: Session, dep: Deployment) -> list[str]:
    """Fix tags of the findings in the latest finished scan, in catalog order."""
    scan = db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.security_scan,
                                       Run.status == RunStatus.succeeded).order_by(Run.created_at.desc()))
    if not scan or not scan.result:
        return []
    found = {c.get("fix_tag") for g in scan.result.get("servers", []) for c in g["checks"]
             if c["status"] in ("fail", "warn") and c.get("fix_tag")}
    allowed = available_tags(dep)
    return [t for t in TAGS if t in found and t in allowed]


def auto_updates_setting(db: Session, dep: Deployment) -> str:
    raw = (integrations.value(db, "SECURITY_AUTO_UPDATES", dep.client_id) or "on").strip().lower()
    return raw if raw in ("on", "off") else "on"


def mariadb_config_file(dep: Deployment, server) -> str:
    """bind-address lives in a different file per Frappe version/Ubuntu release (versions.yml)."""
    spec = standards.frappe_versions().get(dep.frappe_version, {})
    cfg = dict(spec.get("mariadb", {}))
    cfg.update((spec.get("os_overrides", {}).get(server.os_version or "", {}) or {}).get("mariadb", {}))
    return cfg.get("config_file", "")


def harden_inventory(dep: Deployment) -> dict:
    inv = deploy.build_inventory(dep)
    for s in dep.servers:
        inv["all"]["hosts"][s.hostname]["lp_mariadb_config"] = mariadb_config_file(dep, s) if not existing.is_existing(dep) else ""
    return inv


def harden_vars(db: Session, dep: Deployment) -> dict:
    apps = deploy.app_servers(dep)
    return {
        "lp_site_name": dep.site_name,
        "lp_tier": dep.tier,
        "lp_production": security.is_production(dep),
        "lp_auto_updates": auto_updates_setting(db, dep),
        "lp_app_private_ips": [s.private_ip for s in apps if s.private_ip] if dep.tier > 1 else [],
        "lp_monitoring_allow_from": deploy.monitoring_ips(dep),
        "lp_bench_user": existing.bench_user(dep),
        "lp_bench_path": existing.bench_path(dep),
        "lp_ssl_enabled": dep.ssl_enabled,
    }


def patch_inventory(dep: Deployment) -> dict:
    """Hosts in patch order: web, then app servers (secondary first, primary last), then the database."""
    inv = deploy.build_inventory(dep)
    hosts = inv["all"]["hosts"]
    apps = deploy.app_servers(dep)

    def rank(s) -> tuple:
        if "db" in s.roles and len(s.roles) == 1:
            return (3, s.hostname)
        if "app" in s.roles:
            return (2 if apps and s.id == apps[0].id else 1, s.hostname)
        return (0, s.hostname)

    ordered = {s.hostname: hosts[s.hostname] for s in sorted(dep.servers, key=rank)}
    inv["all"]["hosts"] = ordered
    return inv


# --------------------------------------------------------------------------- plans


def _busy(db: Session, dep: Deployment, kinds) -> bool:
    return bool(db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind.in_(kinds), Run.status.in_(deploy.ACTIVE))))


def create_plan(db: Session, dep: Deployment, user: User, what: str, *, tags: list[str] | None = None,
                scope: str = "security", allow_reboot: bool = True) -> Run:
    if not dep.servers:
        raise OpError("This deployment has no servers")
    if ssh_keys.private_key_secret(db, dep.client_id) is None:
        raise OpError("Generate the client's SSH key and add it to the servers first")
    if _busy(db, dep, (*CHANGING, PLAN_KINDS[what])):
        raise OpError("An install, change or plan is already running for this deployment")
    if what == "harden":
        allowed = available_tags(dep)
        tags = [t for t in TAGS if t in set(tags or [])]
        if not tags:
            raise OpError("Pick at least one fix")
        bad = sorted(set(tags) - set(allowed))
        if bad:
            raise OpError(f"Not allowed on an existing setup (it would change the client's network layout): {', '.join(bad)}")
        params = {"tags": tags}
        steps = ["Plan (check mode, nothing changes)"]
    else:
        if scope not in ("security", "all"):
            raise OpError("Scope must be security or all")
        params = {"scope": scope, "allow_reboot": bool(allow_reboot)}
        steps = ["Refresh package lists and list updates"]
    run = Run(deployment_id=dep.id, kind=PLAN_KINDS[what], status=RunStatus.pending, requested_by_id=user.id, params=params)
    run.steps = [RunStep(position=i + 1, name=n) for i, n in enumerate(steps)]
    db.add(run)
    db.flush()
    return run


# --------------------------------------------------------------------------- approval


def parse_window(params: dict, now: datetime) -> tuple[datetime | None, int | None]:
    start, minutes = params.get("window_start"), params.get("window_minutes")
    if not start:
        return None, None
    start_dt = start if isinstance(start, datetime) else datetime.fromisoformat(str(start).replace("Z", "+00:00"))
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=now.tzinfo)
    return start_dt, int(minutes or 0)


def expected_minutes(plan: Run) -> int:
    """Rough downtime estimate shown on the plan: 10 min for the backup, 5 per server updating, 5 per reboot."""
    servers = (plan.result or {}).get("servers", [])
    upd = sum(1 for s in servers if s.get("packages"))
    reboots = sum(1 for s in servers if s.get("reboot_expected") or s.get("reboot_pending"))
    allow = (plan.params or {}).get("allow_reboot", True)
    return 10 + 5 * upd + (5 * reboots if allow else 0)


def approve(db: Session, plan: Run, user: User, window_start: datetime | None = None, window_minutes: int | None = None,
            now: datetime | None = None, override_window: bool = False) -> Run:
    now = now or utcnow()
    dep = plan.deployment
    if plan.kind not in RUN_FOR_PLAN:
        raise OpError("Only a hardening or patch plan can be approved here")
    if plan.status != RunStatus.succeeded:
        raise OpError("Only a successful plan can be approved")
    newer = db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == plan.kind, Run.created_at > plan.created_at))
    if newer:
        raise OpError("A newer plan exists. Review and approve that one")
    if db.scalar(select(Run).where(Run.plan_run_id == plan.id)):
        raise OpError("This plan was already approved")
    created = plan.created_at if plan.created_at.tzinfo else plan.created_at.replace(tzinfo=now.tzinfo)
    if now - created > PLAN_MAX_AGE:
        raise OpError("This plan is older than 24 hours. Run a new plan")
    if _busy(db, dep, CHANGING):
        raise OpError("An install or another change is already running for this deployment")
    production = security.is_production(dep)
    if production and user.role != UserRole.admin:
        raise OpError("This deployment is production. Only an admin can approve it")
    summary = (plan.result or {}).get("summary", {})
    if plan.kind == RunKind.patch_plan and not summary.get("packages"):
        raise OpError("Nothing to update in this plan")
    if plan.kind == RunKind.harden_plan and not summary.get("tasks"):
        raise OpError("This plan has nothing to apply")

    params = dict(plan.params or {})
    if window_start is not None:
        if window_start.tzinfo is None:
            window_start = window_start.replace(tzinfo=now.tzinfo)
        if not window_minutes or not WINDOW_MIN_MINUTES <= window_minutes <= WINDOW_MAX_MINUTES:
            raise OpError(f"The downtime window must be {WINDOW_MIN_MINUTES}-{WINDOW_MAX_MINUTES} minutes")
        if window_start + timedelta(minutes=window_minutes) <= now:
            raise OpError("That downtime window has already ended")
        if window_start > now + WINDOW_MAX_AHEAD:
            raise OpError("The downtime window must start within 14 days")
        need = expected_minutes(plan) if plan.kind == RunKind.patch_plan else 10
        if window_minutes < need:
            raise OpError(f"The window is shorter than the expected {need} minutes")
        params.update(window_start=window_start.isoformat(), window_minutes=window_minutes)
    elif production and plan.kind == RunKind.patch_plan:
        raise OpError("Production patches need a scheduled downtime window (D27)")
    elif plan.kind == RunKind.harden_plan:
        # Hardening on production without its own window follows the client's maintenance windows (D29).
        from app.services import maintenance  # noqa: PLC0415

        try:
            params.update(maintenance.gate(dep, user, override_window, now))
        except maintenance.WindowError as exc:
            raise OpError(str(exc)) from None

    kind = RUN_FOR_PLAN[plan.kind]
    if kind == RunKind.patch:
        params["packages"] = {s["hostname"]: [p["name"] for p in s.get("packages", [])] for s in plan.result.get("servers", [])}
        names = PATCH_STEPS
    else:
        names = [n for n in HARDEN_STEPS]
    run = Run(deployment_id=dep.id, kind=kind, status=RunStatus.approved, requested_by_id=user.id, approved_by_id=user.id,
              approved_at=now, plan_run_id=plan.id, params=params)
    run.steps = [RunStep(position=i + 1, name=n) for i, n in enumerate(names)]
    db.add(run)
    db.flush()
    return run


# --------------------------------------------------------------------------- execution


def _start(db: Session, run: Run) -> tuple[str, Masker]:
    masker = Masker()
    run.status, run.started_at = RunStatus.running, utcnow()
    db.commit()
    key = ssh_keys.private_key_secret(db, run.deployment.client_id)
    if key is None:
        raise RuntimeError("This client has no SSH key")
    private_key = secrets.read(db, key, purpose=f"security {run.kind.value} {run.id}")
    masker.add(private_key)
    db.commit()
    return private_key, masker


def _finish(db: Session, run: Run, ok: bool, error: str | None = None) -> None:
    run.status = RunStatus.succeeded if ok else RunStatus.failed
    run.error_summary = None if ok else (error or "Failed")[:1000]
    now = utcnow()
    for st in run.steps:
        if st.status == RunStepStatus.running:
            st.status = RunStepStatus.succeeded if ok else RunStepStatus.failed
            st.finished_at = now
            if not ok and error:
                st.error_message = error[:1000]
        elif st.status == RunStepStatus.pending:
            st.status = RunStepStatus.skipped
            st.finished_at = now
    run.finished_at = now


class StepLog:
    """Routes masked ansible output to the run step that matches the task's name prefix."""

    def __init__(self, db: Session, run: Run, masker: Masker, step_of: dict[str, int]):
        self.db, self.run, self.masker, self.step_of = db, run, masker, step_of
        self.current = run.steps[0]
        self._mark(self.current)

    def _mark(self, step: RunStep) -> None:
        if step.status == RunStepStatus.pending:
            step.status, step.started_at = RunStepStatus.running, utcnow()

    def task(self, name: str) -> None:
        for prefix, pos in self.step_of.items():
            if name.startswith(prefix) and pos <= len(self.run.steps):
                step = self.run.steps[pos - 1]
                if step is not self.current:
                    if step.position > self.current.position and self.current.status == RunStepStatus.running:
                        self.current.status, self.current.finished_at = RunStepStatus.succeeded, utcnow()
                    self.current = step
                    self._mark(step)
                return

    def line(self, text: str) -> None:
        self.current.log = (self.current.log or "") + self.masker(text) + "\n"

    def flush(self) -> None:
        self.db.commit()


def _collect_changes(event: dict, out: list[dict], masker: Masker) -> None:
    data = event.get("event_data", {}) or {}
    res = data.get("res") or {}
    if event.get("event") == "runner_on_ok" and res.get("changed"):
        diffs = res.get("diff")
        text = ""
        for d in diffs if isinstance(diffs, list) else ([diffs] if diffs else []):
            text += deploy._diff_text(d)  # noqa: SLF001 — same diff rendering as install plans
        out.append({"host": data.get("host"), "task": data.get("task"), "diff": masker(text)[:4000]})


def execute_harden(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    dep = run.deployment
    check = run.kind == RunKind.harden_plan
    tags = list((run.params or {}).get("tags") or [])
    if not check:
        tags = list((run.params or {}).get("tags") or (db.get(Run, run.plan_run_id).params or {}).get("tags", []))
    try:
        if not check and (run.approved_by_id is None or run.approved_at is None):
            raise RuntimeError("Refusing to run without a recorded approval")
        if not check:
            from app.services import maintenance  # noqa: PLC0415

            window_error = maintenance.check_at_start(run)
            if window_error:
                raise RuntimeError(window_error)
        private_key, masker = _start(db, run)
        log = StepLog(db, run, masker, {} if check else HARDEN_STEP_OF)
        changes: list[dict] = []

        def on_event(event: dict) -> None:
            data = event.get("event_data", {}) or {}
            if event.get("event") == "playbook_on_task_start":
                log.task(str(data.get("task", "")))
            if event.get("stdout"):
                log.line(event["stdout"])
            _collect_changes(event, changes, masker)
            if event.get("event") in ("runner_on_ok", "runner_on_failed"):
                log.flush()

        playbook = str(get_settings().ansible_dir / "playbooks" / "harden.yml")
        extravars = harden_vars(db, dep)
        outcome = runner(playbook, harden_inventory(dep), private_key, extravars=extravars, check=check,
                         tags=tags, on_event=on_event, timeout=1800)
        del private_key
        failed = {**outcome.unreachable, **outcome.failed}
        hosts = {s.hostname for s in dep.servers}
        tasks = [c for c in changes if c["host"] in hosts]
        run.result = {"tags": tags, "changes": tasks, "summary": {"tasks": len(tasks), "servers": len({c["host"] for c in tasks})},
                      "notices": [TAGS[t]["notice"] for t in tags if TAGS.get(t, {}).get("notice")]}
        if failed:
            host, msg = next(iter(failed.items()))
            _finish(db, run, False, masker(f"{host}: {msg}"))
        else:
            if not check:
                rescan = run.steps[-1]
                rescan.status, rescan.started_at = RunStepStatus.running, utcnow()
                try:
                    scan = security.start(db, dep, None)
                    # Reassign: start() commits, and SQLAlchemy doesn't track in-place JSON edits.
                    run.result = {**run.result, "rescan_run_id": str(scan.id)}
                    rescan.log = f"Security scan {scan.id} queued to confirm the fixes."
                except security.QueueUnavailable:
                    rescan.log = "Couldn't queue the confirming scan. Run a security scan from the deployment page."
            _finish(db, run, True)
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        _finish(db, run, False, str(exc) or exc.__class__.__name__)
    db.commit()
    return run


def parse_upgradable(lines: list[str]) -> list[dict]:
    """`apt list --upgradable` lines -> packages (same format as the scan's fact script)."""
    out = []
    for line in lines:
        m = re.match(r"^([^/\s]+)/(\S+)\s+(\S+)\s+\S+\s+\[upgradable from:\s*([^\]]+)\]", str(line).strip())
        if m:
            out.append({"name": m.group(1), "security": "-security" in m.group(2), "version": m.group(3), "from": m.group(4).strip()})
    return out


def execute_patch_plan(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    dep = run.deployment
    scope = (run.params or {}).get("scope", "security")
    reports: dict[str, dict] = {}
    try:
        private_key, masker = _start(db, run)
        log = StepLog(db, run, masker, {})

        def on_event(event: dict) -> None:
            if event.get("stdout"):
                log.line(event["stdout"])
            data = event.get("event_data", {}) or {}
            if event.get("event") == "runner_on_ok" and data.get("task") == PLAN_TASK:
                reports[data.get("host")] = (data.get("res") or {}).get("msg", {})

        playbook = str(get_settings().ansible_dir / "playbooks" / "patch.yml")
        outcome = runner(playbook, patch_inventory(dep), private_key, extravars={"lp_patch_mode": "plan"},
                         on_event=on_event, timeout=900)
        del private_key
        servers = []
        for s in patch_inventory(dep)["all"]["hosts"]:
            rep = reports.get(s) or {}
            lines = rep.get("upgradable") or []
            pkgs = parse_upgradable(lines if isinstance(lines, list) else str(lines).splitlines())
            if scope == "security":
                pkgs = [p for p in pkgs if p["security"]]
            servers.append({
                "hostname": s, "reachable": s not in outcome.unreachable, "error": outcome.unreachable.get(s) or outcome.failed.get(s),
                "packages": pkgs, "security": sum(p["security"] for p in pkgs),
                "reboot_expected": any(REBOOT_PACKAGES.match(p["name"]) for p in pkgs),
                "reboot_pending": bool(rep.get("reboot_required")),
            })
        total = sum(len(s["packages"]) for s in servers)
        run.result = {"scope": scope, "servers": servers, "summary": {
            "packages": total, "security": sum(s["security"] for s in servers),
            "servers_to_update": sum(1 for s in servers if s["packages"]),
            "reboot": any(s["reboot_expected"] or s["reboot_pending"] for s in servers)}}
        run.result = {**run.result, "summary": {**run.result["summary"], "expected_minutes": expected_minutes(run)}}
        bad = {**outcome.unreachable, **outcome.failed}
        if bad:
            host, msg = next(iter(bad.items()))
            _finish(db, run, False, masker(f"{host}: {msg}"))
        else:
            _finish(db, run, True)
    except Exception as exc:  # noqa: BLE001
        _finish(db, run, False, str(exc) or exc.__class__.__name__)
    db.commit()
    return run


def window_state(run: Run, now: datetime) -> str:
    """'none' (no window), 'early', 'open' or 'closed'."""
    start, minutes = parse_window(run.params or {}, now)
    if start is None:
        return "none"
    if now < start:
        return "early"
    return "open" if now < start + timedelta(minutes=minutes) else "closed"


def execute_patch(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run,
                  now: datetime | None = None) -> Run:
    dep = run.deployment
    params = run.params or {}
    reports: dict[str, dict] = {}
    try:
        if run.approved_by_id is None or run.approved_at is None:
            raise RuntimeError("Refusing to run without a recorded approval")
        state = window_state(run, now or utcnow())
        if state == "early":
            raise RuntimeError("The downtime window hasn't started; the run is scheduled for its start")
        if state == "closed":
            raise RuntimeError("The downtime window ended before the run could start. Plan and approve a new window")
        if security.is_production(dep) and state == "none":
            raise RuntimeError("Production patches need a downtime window (D27)")
        private_key, masker = _start(db, run)
        log = StepLog(db, run, masker, PATCH_STEP_OF)

        def on_event(event: dict) -> None:
            data = event.get("event_data", {}) or {}
            if event.get("event") == "playbook_on_task_start":
                log.task(str(data.get("task", "")))
            if event.get("stdout"):
                log.line(event["stdout"])
            if event.get("event") == "runner_on_ok" and data.get("task") == RESULT_TASK:
                reports[data.get("host")] = (data.get("res") or {}).get("msg", {})
            if event.get("event") in ("runner_on_ok", "runner_on_failed"):
                log.flush()

        start, minutes = parse_window(params, now or utcnow())
        extravars = {
            "lp_patch_mode": "apply",
            "lp_patch_packages": params.get("packages", {}),
            "lp_allow_reboot": bool(params.get("allow_reboot", True)),
            "lp_site_name": dep.site_name,
            "lp_bench_user": existing.bench_user(dep),
            "lp_bench_path": existing.bench_path(dep),
            "lp_ssl_enabled": dep.ssl_enabled,
            "lp_tier": dep.tier,
            "lp_backup_first": True,
        }
        timeout = int(minutes * 60) if minutes else 3600
        outcome = runner(str(get_settings().ansible_dir / "playbooks" / "patch.yml"), patch_inventory(dep), private_key,
                         extravars=extravars, on_event=on_event, timeout=max(timeout, 600))
        del private_key
        run.result = {"servers": [{"hostname": h, **r} for h, r in reports.items()], "window": {
            "start": start.isoformat() if start else None, "minutes": minutes}}
        bad = {**outcome.unreachable, **outcome.failed}
        if bad:
            host, msg = next(iter(bad.items()))
            _finish(db, run, False, masker(f"{host}: {msg}") + ". Servers after it were not patched.")
        else:
            verify_step = run.steps[-1]
            verify_step.status, verify_step.started_at = RunStepStatus.running, utcnow()
            if not existing.is_existing(dep):
                from app.services import verify  # noqa: PLC0415

                try:
                    v = verify.start(db, dep, None)
                    run.result = {**run.result, "verify_run_id": str(v.id)}
                    verify_step.log = f"Post-install verification {v.id} queued."
                except verify.QueueUnavailable:
                    verify_step.log = "Couldn't queue the verification. Run it from the deployment page."
            else:
                verify_step.log = "Existing setup: the health checks above and the monitoring agent cover it."
            _finish(db, run, True)
    except Exception as exc:  # noqa: BLE001
        _finish(db, run, False, str(exc) or exc.__class__.__name__)
    db.commit()
    return run


def execute(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    if run.kind in (RunKind.harden_plan, RunKind.harden):
        return execute_harden(db, run, runner)
    if run.kind == RunKind.patch_plan:
        return execute_patch_plan(db, run, runner)
    if run.kind == RunKind.patch:
        return execute_patch(db, run, runner)
    raise ValueError(f"Not a security run: {run.kind}")


def queue(db: Session, run: Run) -> None:
    """Queue a run. An approved patch with a future window is queued for the window's start."""
    from app.workers import tasks  # noqa: PLC0415

    from app.services import maintenance  # noqa: PLC0415

    eta = maintenance.eta_of(run)
    if run.kind == RunKind.patch:
        start, _ = parse_window(run.params or {}, utcnow())
        if start and start > utcnow():
            eta = start
    try:
        run.celery_task_id = tasks.enqueue_security_op(run.id, eta)
    except Exception:  # noqa: BLE001 — broker down
        run.status = RunStatus.failed
        run.error_summary = "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise OpError(run.error_summary) from None
    db.commit()


def server_label(dep: Deployment, hostname: str) -> str:
    s = next((x for x in dep.servers if x.hostname == hostname), None)
    return f"{hostname} ({preflight.ssh_address(s)})" if s else hostname
