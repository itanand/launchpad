"""Plan (ansible --check --diff) and execute the tier playbook, with step progress and masked logs.

Flow (CLAUDE.md): preflight -> plan -> approval gate -> execute. `execute` refuses to run
unless the run carries a recorded approval (user + timestamp) of a successful plan.
"""

import ast
import difflib
import json
import secrets as pysecrets
import time
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import standards
from app.core.config import get_settings
from app.models import (
    Deployment,
    DeploymentStatus,
    Environment,
    Run,
    RunKind,
    RunStatus,
    RunStep,
    RunStepStatus,
    Secret,
    SecretKind,
    User,
    UserRole,
)
from app.models.base import utcnow
from app.services import ansible_run, preflight, secrets, ssh_keys
from app.services.masking import Masker

# Steps = playbook roles, in order. "prepare" covers fact gathering and the OS/version check.
STEPS: list[tuple[str, str]] = [
    ("prepare", "Prepare & check OS"),
    ("common", "Base system, firewall, frappe user"),
    ("mariadb", "MariaDB"),
    ("redis", "Redis"),
    ("bench", "Python, Node.js, wkhtmltopdf & bench"),
    # Production setup runs before the site: install-app needs bench's Redis queue running.
    ("supervisor", "Production services (nginx, supervisor, bench Redis)"),
    ("frappe_site", "Site & apps"),
    ("nginx_ssl", "Nginx & SSL"),
    ("report", "Installed software report"),
]
STEP_INDEX = {key: i for i, (key, _) in enumerate(STEPS)}

PLAYBOOKS = {1: "tier1.yml"}  # Tier 2/3 arrive in Phase 6.
REPORT_TASK = "Report - installed versions"

PLANNABLE = {
    DeploymentStatus.preflight_passed,
    DeploymentStatus.planned,
    DeploymentStatus.succeeded,
    DeploymentStatus.failed,
}
ACTIVE = (RunStatus.pending, RunStatus.approved, RunStatus.running)
PLAN_MAX_AGE = timedelta(hours=24)

CREDENTIALS = [
    (SecretKind.db_root_password, "mariadb_root_password"),
    (SecretKind.admin_password, "site_admin_password"),
]


class ApprovalError(Exception):
    pass


# --------------------------------------------------------------------------- inputs


def _install_order() -> list[str]:
    return list(standards.versions_common().get("app_install_order", ["erpnext", "payments", "hrms"]))


def playbook_path(tier: int) -> str | None:
    name = PLAYBOOKS.get(tier)
    return str(get_settings().ansible_dir / "playbooks" / name) if name else None


def ordered_apps(apps: list[dict]) -> list[dict]:
    """Runbook order: ERPNext -> Payments -> HR, then custom apps as entered."""
    order = list(_install_order())
    known = sorted((a for a in apps if a["name"] in order), key=lambda a: order.index(a["name"]))
    return known + [a for a in apps if a["name"] not in order]


def build_inventory(dep: Deployment) -> dict:
    hosts = preflight.build_inventory(dep)["all"]["hosts"]
    children: dict[str, dict] = {"web": {"hosts": {}}, "app": {"hosts": {}}, "db": {"hosts": {}}}
    for s in dep.servers:
        for role in s.roles:
            children[role]["hosts"][s.hostname] = {}
    return {"all": {"hosts": hosts, "children": children}}


def ensure_credentials(db: Session, dep: Deployment, actor: User | None) -> None:
    """Generate the MariaDB root and site Administrator passwords once per deployment."""
    for kind, name in CREDENTIALS:
        exists = db.scalar(select(Secret).where(Secret.deployment_id == dep.id, Secret.kind == kind, Secret.name == name))
        if not exists:
            secrets.store(
                db, client_id=dep.client_id, deployment_id=dep.id, kind=kind, name=name,
                value=pysecrets.token_urlsafe(24), actor=actor,
            )


def read_credentials(db: Session, dep: Deployment, purpose: str) -> dict[str, str]:
    out = {}
    for kind, name in CREDENTIALS:
        secret = db.scalar(select(Secret).where(Secret.deployment_id == dep.id, Secret.kind == kind, Secret.name == name))
        out[name] = secrets.read(db, secret, purpose=purpose)
    return out


def build_extravars(dep: Deployment, creds: dict[str, str]) -> dict:
    db_servers = [s for s in dep.servers if "db" in s.roles]
    app_servers = [s for s in dep.servers if "app" in s.roles]
    return {
        "lp_frappe_version": dep.frappe_version,
        "lp_site_name": dep.site_name,
        "lp_apps": ordered_apps(list(dep.apps)),
        "lp_ssl_enabled": dep.ssl_enabled,
        "lp_ssl_email": dep.ssl_email or "",
        "lp_tier": dep.tier,
        "lp_db_host": db_servers[0].private_ip if dep.tier > 1 and db_servers else "localhost",
        "lp_db_bind_address": db_servers[0].private_ip if dep.tier > 1 and db_servers else "127.0.0.1",
        "lp_app_private_ips": [s.private_ip for s in app_servers if s.private_ip] if dep.tier > 1 else [],
        "lp_db_root_password": creds["mariadb_root_password"],
        "lp_admin_password": creds["site_admin_password"],
    }


def requires_admin(dep: Deployment) -> bool:
    return any(s.environment == Environment.production for s in dep.servers)


# --------------------------------------------------------------------------- recording


def _as_list(v) -> list:
    if isinstance(v, list):
        return v
    if isinstance(v, str) and v.strip().startswith("["):
        try:
            return ast.literal_eval(v)
        except (ValueError, SyntaxError):
            return []
    return []


def parse_installed(msg: dict) -> dict:
    """Turn the report task's output into {"software": {name: version}, "apps": [...]}."""
    software: dict[str, str] = {}
    for line in _as_list(msg.get("system")) + _as_list(msg.get("user")):
        name, sep, version = str(line).partition("=")
        if sep and version.strip():
            software[name.strip()] = version.strip()
    raw = str(msg.get("apps") or "").strip()
    apps: list = []
    if raw:
        try:
            data = json.loads(raw)
            apps = data if isinstance(data, list) else [{"app": k, "version": v} for k, v in data.items()]
        except ValueError:
            apps = [{"app": line.split()[0], "version": " ".join(line.split()[1:])} for line in raw.splitlines() if line.strip()]
    return {"software": software, "apps": apps}



def _diff_text(diff) -> str:
    """Render Ansible's diff result (dict or list of dicts) as text."""
    parts = []
    for d in diff if isinstance(diff, list) else [diff]:
        if not isinstance(d, dict):
            continue
        if d.get("prepared"):
            parts.append(str(d["prepared"]))
        elif "before" in d or "after" in d:
            before, after = str(d.get("before", "")), str(d.get("after", ""))
            parts.append("".join(difflib.unified_diff(
                before.splitlines(True), after.splitlines(True),
                fromfile=str(d.get("before_header", "before")), tofile=str(d.get("after_header", "after")),
            )))
    return "\n".join(p for p in parts if p)[:4000]


class Recorder:
    """Turns ansible-runner events into RunStep progress, masked logs and task results."""

    FLUSH_SECONDS = 1.5

    def __init__(self, db: Session, run: Run, masker: Masker):
        self.db, self.run, self.mask = db, run, masker
        self.steps = {s.position: s for s in run.steps}
        self.current: RunStep | None = None
        self.tasks: list[dict] = []
        self.counts = {"changed": 0, "ok": 0, "skipped": 0, "failed": 0, "unreachable": 0}
        self.failed_step: RunStep | None = None
        self.installed: dict[str, dict] = {}
        self._last_flush = 0.0

    def _step_for(self, data: dict) -> RunStep:
        role = data.get("role") or ("report" if str(data.get("task", "")).startswith("Report") else "prepare")
        return self.steps[STEP_INDEX.get(role, 0) + 1]

    def _enter(self, step: RunStep) -> None:
        if self.current is step:
            return
        if self.current and self.current.status == RunStepStatus.running:
            self.current.status = RunStepStatus.succeeded
            self.current.finished_at = utcnow()
        self.current = step
        if step.status == RunStepStatus.pending:
            step.status = RunStepStatus.running
            step.started_at = utcnow()

    def __call__(self, event: dict) -> None:
        data = event.get("event_data", {}) or {}
        name = event.get("event", "")
        if name in ("playbook_on_task_start", "playbook_on_handler_task_start"):
            self._enter(self._step_for(data))
        step = self.current or self.steps[1]
        text = event.get("stdout") or ""
        if text:
            step.log = (step.log or "") + self.mask(text) + "\n"

        res = data.get("res") or {}
        if name == "runner_on_ok" and data.get("task") == REPORT_TASK and isinstance(res.get("msg"), dict):
            self.installed[data.get("host", "")] = parse_installed(res["msg"])
        status = {
            "runner_on_ok": "changed" if res.get("changed") else "ok",
            "runner_on_failed": "failed",
            "runner_on_skipped": "skipped",
            "runner_on_unreachable": "unreachable",
        }.get(name)
        if status:
            if status == "failed" and data.get("ignore_errors"):
                status = "ok"
            self.counts[status] += 1
            if status in ("changed", "failed", "unreachable") or (status == "skipped" and self.run.kind == RunKind.plan):
                self.tasks.append({
                    "step": data.get("role") or "prepare",
                    "task": data.get("task", ""),
                    "host": data.get("host", ""),
                    "status": status,
                    "diff": self.mask(_diff_text(res.get("diff"))) if res.get("diff") else "",
                    "message": self.mask(ansible_run.event_msg(res)) if status in ("failed", "unreachable") else "",
                })
            if status in ("failed", "unreachable"):
                step.status = RunStepStatus.failed
                step.finished_at = utcnow()
                step.error_message = self.mask(ansible_run.event_msg(res))[:2000] or f"{status} on {data.get('host')}"
                self.failed_step = self.failed_step or step

        now = time.monotonic()
        if now - self._last_flush > self.FLUSH_SECONDS:
            self.db.commit()
            self._last_flush = now

    def finish(self, ok: bool) -> None:
        now = utcnow()
        for s in self.steps.values():
            if s.status == RunStepStatus.running:
                s.status = RunStepStatus.succeeded if ok else RunStepStatus.failed
                s.finished_at = now
            elif s.status == RunStepStatus.pending and ok:
                s.status = RunStepStatus.skipped


# --------------------------------------------------------------------------- runs


def create_run(db: Session, dep: Deployment, kind: RunKind, user: User, **extra) -> Run:
    run = Run(deployment_id=dep.id, kind=kind, requested_by_id=user.id, **extra)
    run.steps = [RunStep(position=i + 1, name=label) for i, (_, label) in enumerate(STEPS)]
    db.add(run)
    db.flush()
    return run


def approve(db: Session, plan: Run, user: User) -> Run:
    """Record the approval of `plan` and create the execute run. Raises ApprovalError."""
    dep = plan.deployment
    if plan.kind != RunKind.plan or plan.status != RunStatus.succeeded:
        raise ApprovalError("Only a successful plan can be approved")
    latest = db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.plan).order_by(Run.created_at.desc()))
    if latest is None or latest.id != plan.id:
        raise ApprovalError("A newer plan exists. Review and approve that one")
    if db.scalar(select(Run).where(Run.plan_run_id == plan.id)):
        raise ApprovalError("This plan was already approved")
    finished = plan.finished_at
    if finished is not None and finished.tzinfo is None:
        finished = finished.replace(tzinfo=utcnow().tzinfo)
    if finished is None or utcnow() - finished > PLAN_MAX_AGE:
        raise ApprovalError("This plan is older than 24 hours. Run a new plan")
    if db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.status.in_(ACTIVE), Run.kind != RunKind.preflight)):
        raise ApprovalError("Another plan or install is already running for this deployment")
    if requires_admin(dep) and user.role != UserRole.admin:
        raise ApprovalError("This deployment has production servers. Only an admin can approve it")
    return create_run(
        db, dep, RunKind.execute, user,
        status=RunStatus.approved, approved_by_id=user.id, approved_at=utcnow(), plan_run_id=plan.id,
    )


def execute(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    """Run a plan (check mode) or an approved execute run. Commits progress as it goes."""
    dep = run.deployment
    is_plan = run.kind == RunKind.plan
    masker = Masker()
    recorder = Recorder(db, run, masker)

    try:
        if not is_plan and not (run.approved_by_id and run.approved_at and run.plan_run_id):
            raise RuntimeError("Refusing to execute: this run has no recorded approval")
        playbook = playbook_path(dep.tier)
        if not playbook:
            raise RuntimeError(f"Tier {dep.tier} isn't supported yet (Phase 6)")

        run.status, run.started_at = RunStatus.running, utcnow()
        if not is_plan:
            dep.status = DeploymentStatus.running
        db.commit()

        key_secret = ssh_keys.private_key_secret(db, dep.client_id)
        if key_secret is None:
            raise RuntimeError("This client has no SSH key")
        private_key = secrets.read(db, key_secret, purpose=f"{run.kind.value} run {run.id}")
        creds = read_credentials(db, dep, purpose=f"{run.kind.value} run {run.id}")
        for value in (private_key, *creds.values()):
            masker.add(value)
        db.commit()

        outcome = runner(
            playbook, build_inventory(dep), private_key,
            extravars=build_extravars(dep, creds), check=is_plan, on_event=recorder, timeout=3600,
        )
        del private_key, creds

        ok = outcome.rc == 0 and outcome.status == "successful" and not outcome.unreachable
        recorder.finish(ok)
        counts = recorder.counts
        run.result = {
            "summary": {**counts, "noop": ok and counts["changed"] == 0},
            "tasks": recorder.tasks[:500],
            "installed": recorder.installed,
        }
        run.status = RunStatus.succeeded if ok else RunStatus.failed
        if not ok:
            failed = recorder.failed_step
            where = f" at step {failed.position} ({failed.name})" if failed else ""
            detail = (failed.error_message if failed else "") or outcome.status
            run.error_summary = masker(f"Failed{where}: {detail}")[:2000]
        if is_plan:
            if ok and dep.status in PLANNABLE:
                dep.status = DeploymentStatus.planned
        else:
            dep.status = DeploymentStatus.succeeded if ok else DeploymentStatus.failed
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        msg = masker(str(exc)) or exc.__class__.__name__
        recorder.finish(False)
        run.status = RunStatus.failed
        run.error_summary = msg[:2000]
        if not is_plan and dep.status == DeploymentStatus.running:
            dep.status = DeploymentStatus.failed
        first = recorder.current or run.steps[0]
        first.status = RunStepStatus.failed
        first.error_message = first.error_message or msg[:2000]
    finally:
        run.finished_at = utcnow()
        db.commit()
    return run
