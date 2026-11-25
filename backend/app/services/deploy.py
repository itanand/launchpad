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
from app.services import ansible_run, existing, hints, hosting, preflight, secrets, ssh_keys
from app.services.masking import Masker

# Steps = playbook roles, in order. "prepare" covers fact gathering and the OS/version check.
STEPS: list[tuple[str, str]] = [
    ("prepare", "Prepare & check OS"),
    ("common", "Base system, firewall, frappe user"),
    ("mariadb", "MariaDB"),
    ("redis", "Redis"),
    ("bench", "Python, Node.js, wkhtmltopdf & bench"),
    ("shared_files", "Shared files (NFS, Tier 3 with several app servers)"),
    # Production setup runs before the site: install-app needs bench's Redis queue running.
    ("supervisor", "Production services (nginx, supervisor, bench Redis)"),
    ("frappe_site", "Site & apps"),
    ("nginx_ssl", "Nginx & SSL"),
    ("backups", "Backups (S3) + test backup"),
    ("hardening", "Security hardening (SSH, fail2ban, updates policy, files, nginx)"),
    ("monitoring", "Monitoring (node_exporter, sysstat)"),
    ("report", "Installed software report"),
]
STEP_INDEX = {key: i for i, (key, _) in enumerate(STEPS)}
# Steps that always run (untagged pre/post tasks), even when resuming from a later step.
ALWAYS_STEPS = {"prepare", "report"}
# Roles that report progress under another step (Tier 2/3 variants of a step).
ROLE_STEP = {"mariadb_client": "mariadb", "web_proxy": "nginx_ssl"}

PLAYBOOKS = {1: "tier1.yml", 2: "tier2.yml", 3: "tier3.yml"}
REPORT_TASK = "Report - installed versions"

PLANNABLE = {
    DeploymentStatus.preflight_passed,
    DeploymentStatus.planned,
    DeploymentStatus.succeeded,
    DeploymentStatus.failed,
}
ACTIVE = (RunStatus.pending, RunStatus.approved, RunStatus.running)
# An install can restart MariaDB or nginx, so it never overlaps a plan, another install or a restore test.
EXCLUSIVE_KINDS = (RunKind.plan, RunKind.execute, RunKind.restore_test, RunKind.harden, RunKind.patch,
                   RunKind.migration, RunKind.migration_rollback)
PLAN_MAX_AGE = timedelta(hours=24)

CREDENTIALS = [
    (SecretKind.db_root_password, "mariadb_root_password"),
    (SecretKind.admin_password, "site_admin_password"),
]
# Optional: entered in the wizard (Phase 2) when backups go to S3.
BACKUP_CREDENTIALS = [
    (SecretKind.s3_access_key, "backup_s3_access_key_id", "lp_backup_access_key_id"),
    (SecretKind.s3_secret_key, "backup_s3_secret_access_key", "lp_backup_secret_access_key"),
]


class ApprovalError(Exception):
    pass


# --------------------------------------------------------------------------- inputs


def _install_order() -> list[str]:
    return list(standards.versions_common().get("app_install_order", ["erpnext", "payments", "hrms"]))


def playbook_path(tier: int, kind: str | None = None) -> str | None:
    """The tier's install playbook, the agent-only playbook for an existing setup, or the hosting server playbook."""
    if kind == hosting.KIND:
        name = hosting.PLAYBOOK
    else:
        name = existing.AGENT_PLAYBOOK if kind == existing.KIND else PLAYBOOKS.get(tier)
    return str(get_settings().ansible_dir / "playbooks" / name) if name else None


def steps_for(dep: Deployment) -> list[tuple[str, str]]:
    """Run steps: the full install, the agent-only steps for an existing setup, or a hosting server's steps."""
    if hosting.is_hosting(dep):
        return hosting.STEPS
    return existing.STEPS if existing.is_existing(dep) else STEPS


def step_index(dep: Deployment) -> dict[str, int]:
    return {key: i for i, (key, _) in enumerate(steps_for(dep))}


def ordered_apps(apps: list[dict]) -> list[dict]:
    """Runbook order: ERPNext -> Payments -> HR, then custom apps as entered."""
    order = list(_install_order())
    known = sorted((a for a in apps if a["name"] in order), key=lambda a: order.index(a["name"]))
    return known + [a for a in apps if a["name"] not in order]


def app_servers(dep: Deployment) -> list:
    """App servers in a stable order. The first is the primary (scheduler, bench Redis, NFS)."""
    return sorted((s for s in dep.servers if "app" in s.roles), key=lambda s: s.hostname)


def build_inventory(dep: Deployment) -> dict:
    hosts = preflight.build_inventory(dep)["all"]["hosts"]
    apps = app_servers(dep)
    primary = apps[0].hostname if apps else None
    children: dict[str, dict] = {"web": {"hosts": {}}, "app": {"hosts": {}}, "db": {"hosts": {}}}
    for s in dep.servers:
        hosts[s.hostname]["lp_primary_app"] = s.hostname == primary
        hosts[s.hostname]["lp_private_ip"] = s.private_ip or ""
        for role in s.roles:
            children[role]["hosts"][s.hostname] = {}
    return {"all": {"hosts": hosts, "children": children}}


def ensure_credentials(db: Session, dep: Deployment, actor: User | None) -> None:
    """Generate the MariaDB root and site Administrator passwords once per deployment.

    Never for an existing setup: its passwords belong to the client and Launchpad doesn't need them.
    Never for a hosting server: it has no MariaDB or Frappe site."""
    if existing.is_existing(dep) or hosting.is_hosting(dep):
        return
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
    for kind, name, _ in BACKUP_CREDENTIALS:
        secret = db.scalar(select(Secret).where(Secret.deployment_id == dep.id, Secret.kind == kind))
        out[name] = secrets.read(db, secret, purpose=purpose) if secret else ""
    return out


def backup_vars(dep: Deployment) -> dict:
    """Backup settings for the backups role. The S3 prefix defaults to <client code>/<site>."""
    cfg = dict(dep.backup_config or {})
    base = (cfg.get("s3_prefix") or "").strip("/")
    default = f"{dep.client.code}/{dep.site_name}"
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "frequency": cfg.get("frequency", "daily"),
        "hour": standards.BACKUP_HOUR,
        "minute": standards.BACKUP_MINUTE,
        "retention_days": int(cfg.get("retention_days", 30)),
        "local_retention_days": int(cfg.get("local_retention_days", 7)),
        "s3_bucket": cfg.get("s3_bucket") or "",
        "s3_region": cfg.get("s3_region") or "",
        "s3_endpoint_url": cfg.get("s3_endpoint_url") or "",
        "s3_prefix": f"{base}/{default}" if base else default,
    }


def build_extravars(dep: Deployment, creds: dict[str, str]) -> dict:
    db_servers = [s for s in dep.servers if "db" in s.roles]
    apps = app_servers(dep)
    web_ips = [s.private_ip for s in dep.servers if "web" in s.roles and s.private_ip and dep.tier == 3]
    app_ips = [s.private_ip for s in apps if s.private_ip] if dep.tier > 1 else []
    shared = dep.tier == 3 and len(apps) > 1
    scheme = "https" if dep.ssl_enabled else "http"
    return {
        "lp_site_url": f"{scheme}://{dep.site_name}",
        # Host the site's DB user may connect from: the app server, or any host when several
        # app servers share the site (MariaDB is still bound to the private IP and firewalled
        # to the app servers only).
        "lp_db_login_scope": (app_ips[0] if len(app_ips) == 1 else "%") if dep.tier > 1 else "localhost",
        "lp_shared_files": shared,
        "lp_primary_app_ip": (apps[0].private_ip or "") if apps else "",
        "lp_secondary_app_ips": [s.private_ip for s in apps[1:] if s.private_ip] if shared else [],
        "lp_web_private_ips": web_ips,
        "lp_frappe_version": dep.frappe_version,
        "lp_site_name": dep.site_name,
        "lp_apps": ordered_apps(list(dep.apps)),
        "lp_ssl_enabled": dep.ssl_enabled,
        "lp_ssl_email": dep.ssl_email or "",
        "lp_tier": dep.tier,
        "lp_db_host": db_servers[0].private_ip if dep.tier > 1 and db_servers else "localhost",
        "lp_db_bind_address": db_servers[0].private_ip if dep.tier > 1 and db_servers else "127.0.0.1",
        "lp_app_private_ips": app_ips,
        "lp_db_root_password": creds["mariadb_root_password"],
        "lp_admin_password": creds["site_admin_password"],
        "lp_backup": backup_vars(dep),
        "lp_monitoring_allow_from": monitoring_ips(dep),
        # Phase 19B hardening role (production: no automatic updates, D27).
        "lp_production": requires_admin(dep),
        "lp_auto_updates": _auto_updates(dep),
        **{var: creds.get(name, "") for _, name, var in BACKUP_CREDENTIALS},
        **shared_vars(dep),
    }


def shared_vars(dep: Deployment) -> dict:
    """A second bench on a shared server (Phase 16): its own bench directory; MariaDB and Node defaults untouched."""
    if not dep.host_deployment_id or not dep.bench_path:
        return {}
    return {"lp_shared_server": True, "lp_bench_dir": dep.bench_path.rstrip("/").rsplit("/", 1)[-1]}


def _auto_updates(dep: Deployment) -> str:
    from sqlalchemy.orm import object_session  # noqa: PLC0415

    from app.services import integrations  # noqa: PLC0415

    db = object_session(dep)
    raw = (integrations.value(db, "SECURITY_AUTO_UPDATES", dep.client_id) if db else get_settings().security_auto_updates) or "on"
    return raw if raw in ("on", "off") else "on"


def monitoring_ips(dep: Deployment) -> list[str]:
    """MONITORING_SCRAPE_IPS for this deployment's client (client, else all clients, else .env)."""
    from sqlalchemy.orm import object_session  # noqa: PLC0415

    from app.services import integrations  # noqa: PLC0415

    db = object_session(dep)
    raw = integrations.value(db, "MONITORING_SCRAPE_IPS", dep.client_id) if db else get_settings().monitoring_scrape_ips
    return [ip.strip() for ip in (raw or "").split(",") if ip.strip()]


def requires_admin(dep: Deployment) -> bool:
    """Production servers, or a project stage marked production, need an admin to approve runs."""
    if dep.stage is not None and dep.stage.is_production:
        return True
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
        self.index = step_index(run.deployment)
        self.current: RunStep | None = None
        self.tasks: list[dict] = []
        self.counts = {"changed": 0, "ok": 0, "skipped": 0, "failed": 0, "unreachable": 0}
        self.failed_step: RunStep | None = None
        self.installed: dict[str, dict] = {}
        self._last_flush = 0.0

    def _step_for(self, data: dict) -> RunStep:
        role = data.get("role") or ("report" if str(data.get("task", "")).startswith("Report") else "prepare")
        role = ROLE_STEP.get(role, role)
        return self.steps[self.index.get(role, 0) + 1]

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
                    "step": ROLE_STEP.get(data.get("role"), data.get("role")) or "prepare",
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
    run.steps = [RunStep(position=i + 1, name=label) for i, (_, label) in enumerate(steps_for(dep))]
    db.add(run)
    db.flush()
    return run


def resume_tags(start_at_step: int | None, steps: list[tuple[str, str]] | None = None) -> list[str] | None:
    """Ansible tags for a run that starts at `start_at_step` (1-based). None = the whole playbook."""
    if not start_at_step or start_at_step <= 1 or steps is existing.STEPS or steps is hosting.STEPS:
        return None  # the agent-only playbook is small and untagged: it always runs whole
    return [key for key, _ in (steps or STEPS)[start_at_step - 1 :] if key not in ALWAYS_STEPS]


def failure_details(step: RunStep | None, error: str | None) -> dict:
    """What the UI shows for a failed run: the step, a log excerpt and a suggested fix."""
    log_tail = hints.excerpt(step.log if step else "")
    return {
        "step": step.position if step else None,
        "step_name": step.name if step else None,
        "excerpt": log_tail,
        "hint": hints.suggest(step.error_message if step else None, error, log_tail),
    }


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
    if db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.status.in_(ACTIVE), Run.kind.in_(EXCLUSIVE_KINDS))):
        raise ApprovalError("Another plan or install is already running for this deployment")
    if requires_admin(dep) and user.role != UserRole.admin:
        raise ApprovalError("This deployment has production servers. Only an admin can approve it")
    run = create_run(
        db, dep, RunKind.execute, user,
        status=RunStatus.approved, approved_by_id=user.id, approved_at=utcnow(), plan_run_id=plan.id,
        start_at_step=plan.start_at_step,
    )
    skip_before(run, plan.start_at_step, "Not part of this plan's scope.")
    return run


SCOPES = {"monitoring": "monitoring"}  # scope name -> first step it runs (later steps run too)


def scope_start(scope: str | None) -> int | None:
    """Step to start at for a scoped plan, e.g. "monitoring" = install/update only the monitoring agent."""
    if not scope:
        return None
    if scope not in SCOPES:
        raise ApprovalError(f"Unknown scope {scope}")
    return STEP_INDEX[SCOPES[scope]] + 1


def skip_before(run: Run, start: int | None, note: str) -> None:
    if not start:
        return
    steps = steps_for(run.deployment) if run.deployment is not None else STEPS
    for st in run.steps:
        if st.position < start and steps[st.position - 1][0] not in ALWAYS_STEPS:
            st.status = RunStepStatus.skipped
            st.log = note + "\n"


def resume(db: Session, failed: Run, user: User, start_at_step: int | None = None) -> Run:
    """Approve a new install that continues `failed` from its failed step. Raises ApprovalError.

    Resuming is itself an approval: the user and time are recorded on the new run, which
    keeps the original plan link. Steps before the start are skipped; every step is
    idempotent, so starting earlier than the failed step is also safe.
    """
    dep = failed.deployment
    if failed.kind != RunKind.execute or failed.status != RunStatus.failed:
        raise ApprovalError("Only a failed install can be resumed")
    latest = db.scalar(
        select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.execute).order_by(Run.created_at.desc())
    )
    if latest is None or latest.id != failed.id:
        raise ApprovalError("A newer install exists for this deployment. Resume that one")
    if db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.status.in_(ACTIVE), Run.kind.in_(EXCLUSIVE_KINDS))):
        raise ApprovalError("Another plan or install is already running for this deployment")
    if requires_admin(dep) and user.role != UserRole.admin:
        raise ApprovalError("This deployment has production servers. Only an admin can approve it")
    failed_step = next((st for st in failed.steps if st.status == RunStepStatus.failed), None)
    start = start_at_step or (failed_step.position if failed_step else 1)
    steps = steps_for(dep)
    if existing.is_existing(dep) or hosting.is_hosting(dep):
        start = 1  # the agent-only and hosting playbooks are small and always run whole
    if not 1 <= start <= len(steps):
        raise ApprovalError(f"Pick a step between 1 and {len(steps)}")
    if failed_step and start > failed_step.position:
        raise ApprovalError("You can't skip the failed step. Resume from it or from an earlier step")
    run = create_run(
        db, dep, RunKind.execute, user,
        status=RunStatus.approved, approved_by_id=user.id, approved_at=utcnow(), plan_run_id=failed.plan_run_id,
        resumed_from_run_id=failed.id, start_at_step=start,
    )
    for st in run.steps:
        if st.position < start and steps[st.position - 1][0] not in ALWAYS_STEPS:
            st.status = RunStepStatus.skipped
            st.log = f"Skipped: this step finished in the run being resumed ({failed.id}).\n"
    return run


def execute(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    """Run a plan (check mode) or an approved execute run. Commits progress as it goes."""
    dep = run.deployment
    is_plan = run.kind == RunKind.plan
    masker = Masker()
    recorder = Recorder(db, run, masker)

    try:
        if not is_plan and not (run.approved_by_id and run.approved_at and run.plan_run_id):
            raise RuntimeError("Refusing to execute: this run has no recorded approval")
        if not is_plan:
            from app.services import maintenance  # noqa: PLC0415 — maintenance imports this module

            window_error = maintenance.check_at_start(run)
            if window_error:
                raise RuntimeError(window_error)
        is_existing = existing.is_existing(dep)
        is_hosting = hosting.is_hosting(dep)
        playbook = playbook_path(dep.tier, dep.kind)
        if not playbook:
            raise RuntimeError(f"Tier {dep.tier} isn't supported")

        run.status, run.started_at = RunStatus.running, utcnow()
        if not is_plan:
            dep.status = DeploymentStatus.running
        db.commit()

        key_secret = ssh_keys.private_key_secret(db, dep.client_id)
        if key_secret is None:
            raise RuntimeError("This client has no SSH key")
        private_key = secrets.read(db, key_secret, purpose=f"{run.kind.value} run {run.id}")
        # Existing setups: no Launchpad-held passwords exist or are needed (agent-only playbook).
        creds = {} if (is_existing or is_hosting) else read_credentials(db, dep, purpose=f"{run.kind.value} run {run.id}")
        for value in (private_key, *creds.values()):
            masker.add(value)
        db.commit()

        from app.services import monitoring  # noqa: PLC0415

        agent_extra, agent_hosts = monitoring.install_vars(db, dep, masker)
        inventory = build_inventory(dep)
        for host, hv in agent_hosts.items():
            inventory["all"]["hosts"][host].update(hv)
        db.commit()
        if is_hosting:
            base_vars = hosting.extravars(dep)
        else:
            base_vars = existing.extravars(dep) if is_existing else build_extravars(dep, creds)
        outcome = runner(
            playbook, inventory, private_key,
            extravars={**base_vars, **agent_extra}, check=is_plan, on_event=recorder, timeout=3600,
            tags=resume_tags(run.start_at_step, steps_for(dep)),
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
            run.result["failure"] = failure_details(failed or recorder.current, run.error_summary)
        if is_plan:
            if ok and dep.status in PLANNABLE:
                dep.status = DeploymentStatus.planned
        else:
            dep.status = DeploymentStatus.succeeded if ok else DeploymentStatus.failed
            if ok and not is_existing and not is_hosting:  # verification logs in as Administrator: installs only
                run.status, run.finished_at = RunStatus.succeeded, utcnow()
                db.commit()
                _start_verification(db, run)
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
        run.result = {
            "summary": {**recorder.counts, "noop": False}, "tasks": recorder.tasks[:500], "installed": recorder.installed,
            **(run.result or {}), "failure": failure_details(first, msg),
        }
    finally:
        run.finished_at = utcnow()
        db.commit()
    return run


def _start_verification(db: Session, run: Run) -> None:
    """Flow step 6: verify right after a successful install. Never fails the install itself."""
    from app.services import verify  # noqa: PLC0415 (verify imports this module)

    try:
        requester = db.get(User, run.approved_by_id or run.requested_by_id) if (run.approved_by_id or run.requested_by_id) else None
        verify.start(db, run.deployment, requester)
    except Exception:  # noqa: BLE001 — verification can always be started again from the UI
        db.rollback()
