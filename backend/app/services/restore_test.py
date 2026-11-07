"""Controlled restore test (Phase 10): prove a backup restores, without touching the live site.

Starting one is itself the approval: the user and time are recorded on the run, and production servers
need an admin, as with any other run that changes a server. There's no check-mode plan because a dry run
of an import proves nothing, so the UI states what will happen and which backup it will use before asking.

The script (ansible/roles/restore_test/files/lp_restore_test.py) reports facts; the rules are here.
"""

import json
import uuid
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Deployment, Run, RunKind, RunStatus, RunStep, RunStepStatus, Secret, User, UserRole
from app.models.base import utcnow
from app.models.frappe_monitoring import FrappeSite
from app.core.config import get_settings
from app.services import ansible_run, audit, deploy, preflight, secrets, ssh_keys, verify
from app.services.audit import AuditAction
from app.services.backups import human_bytes
from app.services.masking import Masker

REPORT_TASK = "Launchpad restore test report"
PASS, FAIL, WARN, SKIP = verify.PASS, verify.FAIL, verify.WARN, verify.SKIP
TIMEOUT = 6 * 3600
LIVE_TABLE_TOLERANCE = 0.9  # apps may have added tables since the backup was taken
LABELS = {
    "rt_backup": "Backup used", "rt_disk": "Disk space", "rt_import": "Database import", "rt_tables": "Tables restored",
    "rt_data": "Core data", "rt_public_files": "Public files", "rt_private_files": "Private files", "rt_cleanup": "Cleanup",
}


class RestoreTestError(Exception):
    pass


def _check(cid: str, status: str, detail: str) -> dict:
    return {"id": cid, "label": LABELS[cid], "status": status, "detail": detail}


def _skips(*ids: str) -> list[dict]:
    return [_check(c, SKIP, "Skipped") for c in ids]


def evaluate(report: dict) -> list[dict]:
    """Facts from the script -> pass/fail checks."""
    out = []
    backup = report.get("backup") or {}
    integrity = report.get("integrity") or {}
    if backup:
        out.append(_check("rt_backup", PASS, f"{backup.get('name')}, {human_bytes(backup.get('bytes'))}, taken {backup.get('taken_at')}"
                          + (f". {integrity.get('detail')}" if integrity.get("detail") else "")))
    refused = report.get("refused")
    rest = ("rt_import", "rt_tables", "rt_data", "rt_public_files", "rt_private_files")
    if refused:
        cid = "rt_disk" if backup and "disk" in report else "rt_backup"
        if cid == "rt_backup" and backup:
            out = []
        out.append(_check(cid, FAIL, str(refused)[:400]))
        return out + _skips(*rest)
    disk = report.get("disk") or {}
    out.append(_check("rt_disk", PASS, f"{human_bytes(disk.get('db_free_bytes'))} free on the database server, needed {human_bytes(disk.get('db_required_bytes'))}"))

    imp = report.get("import") or {}
    if not imp.get("ok"):
        out.append(_check("rt_import", FAIL, f"The import stopped: {imp.get('error') or '; '.join(report.get('errors') or []) or 'no details'}"[:500]))
        out += _skips("rt_tables", "rt_data")
    else:
        out.append(_check("rt_import", PASS, f"Imported into a scratch database in {imp.get('seconds', 0)} s"))
        r = report.get("restored") or {}
        tables, in_dump, live = int(r.get("tables") or 0), int(integrity.get("tables") or 0), report.get("live_tables")
        compare = f"{tables} tables restored, {in_dump} in the dump" + (f", {live} in the live site" if live is not None else "")
        status = PASS
        if tables == 0 or (in_dump and tables < in_dump):
            status = FAIL
        elif live and tables < live * LIVE_TABLE_TOLERANCE:
            status = WARN
        out.append(_check("rt_tables", status, compare))
        good = int(r.get("doctypes") or 0) > 0 and int(r.get("users") or 0) > 0 and bool(r.get("administrator"))
        apps = ", ".join(f"{a.get('app')} {a.get('version')}".strip() for a in (r.get("apps") or [])[:12])
        out.append(_check("rt_data", PASS if good else FAIL, f"{r.get('doctypes', 0)} DocTypes, {r.get('users', 0)} users, "
                          f"Administrator {'present' if r.get('administrator') else 'missing'}" + (f". Apps: {apps}" if apps else "")))

    files = report.get("files")
    for kind, cid, what in (("public_files", "rt_public_files", "public"), ("private_files", "rt_private_files", "private")):
        f = (files or {}).get(kind)
        if f is None:
            out += _skips(cid)
        elif f.get("status") == "ok":
            out.append(_check(cid, PASS, f"Unpacked all {f.get('files', 0)} files from {f.get('name')}"))
        elif f.get("status") == "missing":
            out.append(_check(cid, WARN, f"No {what} files backup to test"))
        elif f.get("status") == "skipped":
            out.append(_check(cid, WARN, str(f.get("detail") or "Skipped")[:300]))
        else:
            out.append(_check(cid, FAIL, f"{f.get('name')}: {f.get('detail') or 'failed'}"[:400]))

    errors = report.get("errors") or []
    cleanup = report.get("cleanup") or {}
    if cleanup.get("ok") and not errors:
        out.append(_check("rt_cleanup", PASS, "Scratch database, user and files removed"))
    elif cleanup.get("ok"):
        out.append(_check("rt_cleanup", FAIL, f"Cleaned up, but the test hit an error: {'; '.join(errors)[:400]}"))
    else:
        out.append(_check("rt_cleanup", FAIL, f"Scratch database not removed; the next test removes it. {cleanup.get('error') or ''}"[:400]))
    return out


def parse_report(msg) -> tuple[dict | None, str]:
    """(script's report, why it's missing). Ansible may hand back the JSON line as a string or a dict."""
    msg = verify._as_dict(msg)  # noqa: SLF001 — same tolerant parsing as verification
    out = msg.get("out")
    if isinstance(out, dict):
        return out, ""
    for line in reversed(str(out or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line), ""
            except ValueError:
                break
    err = str(msg.get("err") or "").strip()
    return None, (f"The test script exited {msg.get('rc')}: {err}" if err else f"The test script exited {msg.get('rc')} with no report")


# --------------------------------------------------------------------------- runs


def _known_sites(db: Session, dep: Deployment) -> set[str]:
    return {dep.site_name, *db.scalars(select(FrappeSite.site_name).where(FrappeSite.deployment_id == dep.id))}


def start(db: Session, dep: Deployment, user: User, site_name: str | None = None) -> Run:
    """Record the approval and create the run. Raises RestoreTestError. The caller audits and queues it."""
    site = site_name or dep.site_name
    if (dep.kind or "install") == "existing":
        raise RestoreTestError("Restore tests need the MariaDB root password, which Launchpad doesn't hold for existing setups. "
                               "Not available for them yet")
    if site not in _known_sites(db, dep):
        raise RestoreTestError(f"{site} isn't a site of this deployment")
    if deploy.requires_admin(dep) and user.role != UserRole.admin:
        raise RestoreTestError("This deployment has production servers. Only an admin can approve a restore test")
    if not deploy.app_servers(dep) or not any("db" in s.roles for s in dep.servers):
        raise RestoreTestError("A restore test needs an app server and a database server")
    if not db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.execute, Run.status == RunStatus.succeeded)):
        raise RestoreTestError("Nothing to test yet. Finish the install first")
    if db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.status.in_(deploy.ACTIVE), Run.kind.in_(deploy.EXCLUSIVE_KINDS))):
        raise RestoreTestError("A plan, install or restore test is already running for this deployment")
    run = Run(deployment_id=dep.id, kind=RunKind.restore_test, status=RunStatus.approved, requested_by_id=user.id,
              approved_by_id=user.id, approved_at=utcnow(), result={"site": site})
    run.steps = [RunStep(position=1, name=f"Restore test of {site}")]
    db.add(run)
    db.flush()
    return run


def _root_password(db: Session, dep: Deployment, purpose: str) -> str:
    kind, name = deploy.CREDENTIALS[0]
    secret = db.scalar(select(Secret).where(Secret.deployment_id == dep.id, Secret.kind == kind, Secret.name == name))
    if secret is None:
        raise RuntimeError("This deployment has no MariaDB root password stored")
    return secrets.read(db, secret, purpose=purpose)


def _record_on_site(db: Session, run: Run, site: str, ok: bool, backup: dict, detail: str) -> None:
    row = db.scalar(select(FrappeSite).where(FrappeSite.deployment_id == run.deployment_id, FrappeSite.site_name == site))
    if row is not None:
        row.last_restore_test = {"run_id": str(run.id), "at": utcnow().isoformat(), "ok": ok, "backup": backup.get("name"), "detail": detail[:300]}


def execute(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    dep = run.deployment
    step = run.steps[0]
    site = (run.result or {}).get("site") or dep.site_name
    masker = Masker()
    lines: list[str] = []
    reports: list = []
    primary = (deploy.app_servers(dep) or [None])[0]

    def on_event(event: dict) -> None:
        if event.get("stdout"):
            lines.append(masker(event["stdout"]))
        data = event.get("event_data", {}) or {}
        if event.get("event") == "runner_on_ok" and data.get("task") == REPORT_TASK:
            reports.append((data.get("res") or {}).get("msg", {}))

    try:
        if not (run.approved_by_id and run.approved_at):
            raise RuntimeError("Refusing to run: this restore test has no recorded approval")
        run.status, run.started_at = RunStatus.running, utcnow()
        step.status, step.started_at = RunStepStatus.running, utcnow()
        db.commit()
        key_secret = ssh_keys.private_key_secret(db, dep.client_id)
        if key_secret is None:
            raise RuntimeError("This client has no SSH key")
        private_key = secrets.read(db, key_secret, purpose=f"restore test run {run.id}")
        root_password = _root_password(db, dep, purpose=f"restore test run {run.id}")
        masker.add(private_key)
        masker.add(root_password)
        db.commit()

        base = deploy.build_extravars(dep, {"mariadb_root_password": root_password, "site_admin_password": ""})
        extravars = {"lp_site_name": site, "lp_db_host": base["lp_db_host"], "lp_db_login_scope": base["lp_db_login_scope"],
                     "lp_db_root_password": root_password, "lp_restore_token": uuid.UUID(str(run.id)).hex[:12]}
        playbook = str(get_settings().ansible_dir / "playbooks" / "restore_test.yml")
        outcome = runner(playbook, deploy.build_inventory(dep), private_key, extravars=extravars, on_event=on_event, timeout=TIMEOUT)
        del private_key, root_password

        report, why = parse_report(reports[-1]) if reports else (None, "")
        if report is None:
            detail = why or next(iter(outcome.failed.values()), "") or next(iter(outcome.unreachable.values()), "") or outcome.status
            raise RuntimeError(f"The restore test gave no report: {detail}")
        result_checks = [{**c, "detail": masker(c["detail"])} for c in evaluate(report)]
        address = preflight.ssh_address(primary) if primary else ""
        groups = [{"hostname": primary.hostname if primary else site, "address": address, "roles": list(primary.roles) if primary else [], "checks": result_checks}]
        summary = verify.summarize(groups)
        run.result = {"site": site, "servers": groups, "summary": summary}
        run.status = RunStatus.succeeded if summary["passed"] else RunStatus.failed
        failed = [c for c in result_checks if c["status"] == FAIL]
        run.error_summary = None if summary["passed"] else f"{summary[FAIL]} check(s) failed"
        step.status = RunStepStatus.succeeded if summary["passed"] else RunStepStatus.failed
        step.log = "\n".join(lines + [f"[{c['status']}] {c['label']}: {c['detail']}" for c in result_checks])
        _record_on_site(db, run, site, summary["passed"], report.get("backup") or {},
                        "; ".join(f"{c['label']}: {c['detail']}" for c in failed))
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        msg = masker(str(exc)) or exc.__class__.__name__
        run.status = RunStatus.failed
        run.error_summary = msg[:1000]
        step.status = RunStepStatus.failed
        step.error_message = msg[:1000]
        step.log = "\n".join(lines)
        _record_on_site(db, run, site, False, {}, msg)
    finally:
        step.finished_at = run.finished_at = utcnow()
        db.commit()
    return run


def record_started(db: Session, run: Run, user: User, request=None) -> None:
    dep = run.deployment
    details = {"kind": "restore_test", "deployment": str(dep.id), "site_name": (run.result or {}).get("site"),
               "production": deploy.requires_admin(dep)}
    audit.record(db, AuditAction.RUN_APPROVED, actor=user, target_type="run", target_id=str(run.id), details=details, request=request)
    audit.record(db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id), details=details, request=request)
