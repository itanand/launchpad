"""Day-2 operations on a running site (Phase 16, docs/decisions.md D29).

Routine changes after go-live, through the same flow as an install:

  plan (read-only)  ->  recorded approval (admin on production, inside the client's maintenance window)  ->  execute

Operations: install an app (custom repo + branch), update one app, remove an app, add another site to the bench,
and a minor update of the whole bench (`bench update` on the same branches). Every execution backs up the affected
sites first and records each app's commit; if anything fails, the role rolls back on its own: app code back to the
recorded commits, Python requirements reinstalled, databases restored from the backup, assets rebuilt, processes
restarted. A major version upgrade is not done in place: it's a migration onto a bench of the new version, with a
trial on a non-production copy first (migration.upgrade_gate).

The playbook (ansible/playbooks/day2.yml, role day2) reports facts; the rules are here.
"""

import json
import re
import secrets as pysecrets
import socket
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import standards
from app.core.config import get_settings
from app.models import Deployment, Run, RunKind, RunStatus, RunStep, RunStepStatus, Secret, SecretKind, User, UserRole
from app.models.base import utcnow
from app.services import ansible_run, deploy, existing, hosting, maintenance, secrets, ssh_keys, verify
from app.services.masking import Masker
from app.services.security_ops import StepLog, _finish

PLAYBOOK = "day2.yml"
PLAN_TASK = "Launchpad day2 plan"
RESULT_TASK = "Launchpad day2 result"
PLAN_MAX_AGE = timedelta(hours=24)
ACTIVE = (RunStatus.pending, RunStatus.approved, RunStatus.running)
TIMEOUT = 4 * 3600

OPS = {
    "app_install": "Install an app",
    "app_update": "Update an app",
    "app_remove": "Remove an app",
    "site_add": "Add a site to the bench",
    "update": "Minor update (bench update)",
    "site_delete": "Delete a site",  # Phase 21: backup first, then bench drop-site; the folder is kept
    "backup": "Back up a site now",  # Phase 21: the backup step only
}
PLAN_STEPS = ["Read the bench, its apps and what would change (read-only)"]
STEPS = ["Backup first (databases and files) and record app commits", "Apply the change", "Migrate and rebuild",
         "Checks", "Automatic rollback (only if something failed)"]
STEP_OF = {"Backup": 1, "Change": 2, "Migrate": 3, "Check": 4, "Rollback": 5}

APP_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
REPO_URL = re.compile(r"^(https://[^\s/]+/\S+|git@[^\s:]+:\S+)$")
SITE = re.compile(r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
PROTECTED = {"frappe"}
EMAIL = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}$")
NAME_PART = re.compile(r"^[^<>{}\\\"\n\r\t]{0,80}$")
TIME_ZONE = re.compile(r"^[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}$")


class Day2Error(Exception):
    pass


# --------------------------------------------------------------------------- inputs


def sites(dep: Deployment) -> list[str]:
    return [dep.site_name, *[s["site_name"] for s in dep.extra_sites or []]]


def version_branch(dep: Deployment) -> str:
    return standards.frappe_versions().get(dep.frappe_version, {}).get("branch", dep.frappe_version)


def _check_target(db: Session, dep: Deployment) -> None:
    if hosting.is_hosting(dep):
        raise Day2Error("App hosting setups deploy apps from the Hosting page, not here")
    if existing.is_existing(dep):
        raise Day2Error("Day-2 changes are for Launchpad installs. Migrate an existing setup onto one first")
    if not db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.execute, Run.status == RunStatus.succeeded)):
        raise Day2Error("Finish the install first")
    if ssh_keys.private_key_secret(db, dep.client_id) is None:
        raise Day2Error("This client has no SSH key")


def clean_params(dep: Deployment, op: str, raw: dict) -> dict:
    """Validate an operation's inputs. Raises Day2Error."""
    if op not in OPS:
        raise Day2Error(f"Unknown operation {op!r}")
    site = (raw.get("site") or dep.site_name).strip().lower()
    if op != "site_add" and site not in sites(dep):
        raise Day2Error(f"{site} isn't a site of this bench")
    if op == "site_delete" and site == dep.site_name:
        raise Day2Error(f"{site} is the bench's first site and can't be deleted here")
    params: dict = {"op": op, "site": site}
    if op in ("app_install", "app_update", "app_remove"):
        app = (raw.get("app") or "").strip().lower()
        if not APP_NAME.match(app):
            raise Day2Error("Enter the app's name (its Python package name, e.g. erpnext or acme_custom)")
        if app in PROTECTED:
            raise Day2Error("Frappe itself is updated with a minor update, and can't be installed or removed")
        params["app"] = app
    if op == "app_install":
        repo = (raw.get("repo") or "").strip()
        branch = (raw.get("branch") or "").strip()
        if params["app"] not in standards.KNOWN_APPS and not (repo and branch):
            raise Day2Error("A custom app needs its repository URL and branch")
        if repo and not REPO_URL.match(repo):
            raise Day2Error("The repository must be an https:// or git@host:org/repo URL")
        if branch and not BRANCH.match(branch):
            raise Day2Error("That isn't a valid branch name")
        params.update(repo=repo or params["app"], branch=branch or version_branch(dep))
    if op == "app_update":
        known = {a["name"]: a for a in dep.apps or []}
        params["branch"] = (known.get(params["app"], {}).get("branch") or version_branch(dep))
    if op == "app_remove":
        params["remove_from_bench"] = bool(raw.get("remove_from_bench"))
        if params["app"] == "erpnext" and any(a["name"] == "hrms" for a in dep.apps or []):
            raise Day2Error("HR (hrms) depends on ERPNext. Remove hrms first")
    if op == "site_add":
        new = (raw.get("site_name") or "").strip().lower()
        if not SITE.match(new):
            raise Day2Error("Enter the new site's domain, e.g. hr.acme.com")
        if new in sites(dep):
            raise Day2Error(f"{new} is already a site of this bench")
        if dep.tier == 3:
            raise Day2Error("Adding a site to a Tier 3 setup needs the web proxy changed too. Not supported yet")
        apps = [a.strip().lower() for a in raw.get("apps") or [] if a and a.strip()]
        bench_apps = {a["name"] for a in dep.apps or []}
        missing = [a for a in apps if a not in bench_apps]
        if missing:
            raise Day2Error(f"Not on this bench: {', '.join(missing)}. Install them on the bench first")
        order = deploy.ordered_apps([{"name": a} for a in apps])
        params.update(site=new, site_name=new, apps=[a["name"] for a in order], ssl=bool(raw.get("ssl", dep.ssl_enabled)))
        if raw.get("first_user"):
            params["first_user"] = clean_first_user(raw["first_user"])
    return params


def clean_first_user(raw: dict) -> dict:
    """The first user of a site launched from the client portal (Phase 21)."""
    email = str(raw.get("email") or "").strip().lower()
    if not EMAIL.match(email):
        raise Day2Error("Enter the first user's email address")
    out = {"email": email}
    for k in ("first_name", "last_name"):
        v = str(raw.get(k) or "").strip()
        if not NAME_PART.match(v):
            raise Day2Error("Names can't contain < > { } quotes or line breaks")
        out[k] = v
    if not out["first_name"]:
        raise Day2Error("Enter the first user's first name")
    tz = str(raw.get("time_zone") or "").strip()
    if tz:
        from zoneinfo import ZoneInfo  # noqa: PLC0415

        try:
            if not TIME_ZONE.match(tz):
                raise ValueError
            ZoneInfo(tz)
        except (ValueError, KeyError, OSError):
            raise Day2Error(f"{tz} isn't a time zone (e.g. Asia/Kolkata)") from None
        out["time_zone"] = tz
    country = str(raw.get("country") or "").strip()
    if country:
        if not NAME_PART.match(country) or len(country) > 60:
            raise Day2Error("Enter the country's name, e.g. India")
        out["country"] = country
    return out


# --------------------------------------------------------------------------- plan


def _busy(db: Session, dep: Deployment) -> bool:
    kinds = (*deploy.EXCLUSIVE_KINDS, RunKind.day2_plan, RunKind.day2)
    return bool(db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind.in_(kinds), Run.status.in_(ACTIVE))))


def create_plan(db: Session, dep: Deployment, user: User, op: str, raw: dict) -> Run:
    _check_target(db, dep)
    params = clean_params(dep, op, raw)
    if _busy(db, dep):
        raise Day2Error("An install, change or migration is already running for this deployment")
    run = Run(deployment_id=dep.id, kind=RunKind.day2_plan, status=RunStatus.pending, requested_by_id=user.id, params=params)
    run.steps = [RunStep(position=1, name=PLAN_STEPS[0])]
    db.add(run)
    db.flush()
    return run


def _hosts(dep: Deployment) -> dict:
    """Day-2 changes run on the primary app server (the bench that owns the site); Tier 2 needs the DB host too."""
    inv = deploy.build_inventory(dep)
    return inv


def base_vars(dep: Deployment, params: dict) -> dict:
    ev = deploy.build_extravars(dep, {"mariadb_root_password": "", "site_admin_password": ""})
    return {
        "lp_day2_op": params["op"], "lp_day2": params, "lp_site_name": params["site"], "lp_sites": sites(dep),
        "lp_tier": dep.tier, "lp_db_host": ev["lp_db_host"], "lp_db_login_scope": ev["lp_db_login_scope"],
        "lp_frappe_version": dep.frappe_version, "lp_ssl_email": dep.ssl_email or "",
        "lp_day2_site_ssl": site_ssl(dep, params),
        **deploy.shared_vars(dep),
    }


def site_ssl(dep: Deployment, params: dict) -> bool:
    if params["op"] == "site_add":
        return bool(params.get("ssl"))
    extra = next((s for s in dep.extra_sites or [] if s["site_name"] == params["site"]), None)
    return bool(extra["ssl"]) if extra else bool(dep.ssl_enabled)


def _parse(v) -> dict:
    if isinstance(v, dict):
        return v
    try:
        out = json.loads(str(v or "") or "{}")
        return out if isinstance(out, dict) else {}
    except ValueError:
        return {}


def evaluate_plan(dep: Deployment, params: dict, rep: dict, resolver: Callable[[str], list[str]] | None = None) -> dict:
    """The plan's facts -> what would change, blockers, notices."""
    op = params["op"]
    facts = _parse(rep.get("facts"))
    bench_apps = {a.get("app"): a for a in facts.get("bench_apps") or []}
    site_apps = [a.get("app") for a in facts.get("apps") or []]
    remotes = rep.get("remotes") or {}
    changes: list[dict] = []
    blockers: list[str] = []
    notices: list[str] = []
    if facts.get("error") and op not in ("site_add", "site_delete"):
        blockers.append(f"The site doesn't open: {facts['error']}")
    if op == "app_install":
        app = params["app"]
        remote = remotes.get(app) or {}
        if app in site_apps:
            blockers.append(f"{app} is already installed on {params['site']}")
        if app not in bench_apps:
            if not remote.get("head"):
                blockers.append(f"Can't read branch {params['branch']} of {params['repo']}: {remote.get('error') or 'not found'}. "
                                "Private repositories need the server's access to them")
            else:
                changes.append({"what": f"Download {app} ({params['repo']} @ {params['branch']}, commit {remote['head'][:10]})"})
        changes.append({"what": f"Install {app} on {params['site']} (bench --site {params['site']} install-app {app})"})
        notices.append("The site is in maintenance mode for a few minutes while the app installs")
    elif op == "app_update":
        app = params["app"]
        remote = remotes.get(app) or {}
        if app not in bench_apps:
            blockers.append(f"{app} isn't on this bench")
        elif remote.get("error"):
            blockers.append(f"Can't fetch {app}: {remote['error']}")
        elif int(remote.get("behind") or 0) > 0:
            changes.append({"what": f"{app}: {remote['behind']} new commit(s) on {remote.get('branch') or params['branch']}",
                            "commits": (remote.get("log") or [])[:30]})
            changes.append({"what": "Migrate every site of the bench, rebuild assets, restart"})
        if remote.get("dirty"):
            blockers.append(f"{app} has local changes on the server; commit or discard them first")
    elif op == "app_remove":
        app = params["app"]
        if app not in site_apps:
            blockers.append(f"{app} isn't installed on {params['site']}")
        else:
            changes.append({"what": f"Uninstall {app} from {params['site']}: its DocTypes and their records are deleted (a backup is taken first)"})
            if params.get("remove_from_bench"):
                others = [s for s in (rep.get("site_apps") or {}) if s != params["site"] and app in (rep["site_apps"][s] or [])]
                if others:
                    blockers.append(f"{app} is also installed on {', '.join(others)}; it can't leave the bench")
                else:
                    changes.append({"what": f"Remove {app} from the bench"})
            notices.append("Users lose the app's screens and data on this site")
    elif op == "site_add":
        if facts.get("site_exists"):
            blockers.append(f"{params['site']} already exists on the bench")
        missing = [a for a in params.get("apps") or [] if a not in bench_apps]
        if missing:
            blockers.append(f"Not on this bench: {', '.join(missing)}")
        changes.append({"what": f"Create {params['site']} with {', '.join(['frappe', *params.get('apps', [])])}; nginx for the new domain"
                                + ("; Let's Encrypt certificate" if params.get("ssl") else "")})
        resolved = (resolver or _resolve)(params["site"])
        web = [s.public_ip for s in dep.servers if ("web" in s.roles or dep.tier == 1) and s.public_ip]
        if not resolved:
            (blockers if params.get("ssl") else notices).append(f"{params['site']} doesn't resolve yet. Add an A record to {', '.join(web) or 'the web server'}"
                                                                 + (" (Let's Encrypt needs it)" if params.get("ssl") else ""))
        elif web and not set(resolved) & set(web):
            (blockers if params.get("ssl") else notices).append(f"{params['site']} resolves to {', '.join(resolved)}, not {', '.join(web)}")
    elif op == "site_delete":
        if facts and not facts.get("site_exists", True):
            blockers.append(f"{params['site']} isn't on the bench any more")
        else:
            changes.append({"what": f"Back up {params['site']} with its files, then delete it: its database is dropped and "
                                    "its folder is moved to lp-deleted-sites on the server (kept until an engineer removes it)"})
            changes.append({"what": "nginx without the site; its certificate removed"})
            notices.append("Users of this site lose access to it. The other sites of the bench aren't changed")
    elif op == "backup":
        if facts and not facts.get("site_exists", True):
            blockers.append(f"{params['site']} isn't on the bench")
        else:
            changes.append({"what": f"Back up {params['site']} (database and files) into the site's private/backups"})
    elif op == "update":
        for name, r in sorted(remotes.items()):
            if r.get("error"):
                blockers.append(f"Can't fetch {name}: {r['error']}")
            elif r.get("dirty"):
                blockers.append(f"{name} has local changes on the server; commit or discard them first")
            elif int(r.get("behind") or 0) > 0:
                changes.append({"what": f"{name}: {r['behind']} new commit(s) on {r.get('branch')}", "commits": (r.get("log") or [])[:30]})
            if r.get("branch") and not re.search(r"(version-\d+|-hotfix|main|master|develop)", str(r.get("branch"))):
                notices.append(f"{name} is on branch {r['branch']}")
        if changes:
            changes.append({"what": f"bench update on the same branches: migrate {len(sites(dep))} site(s), rebuild assets, restart"})
            notices.append("Sites are in maintenance mode while bench update runs (usually 5-20 minutes)")
    free = int(facts.get("disk_free_bytes") or 0)
    if free and free < 3 * 1024**3:
        blockers.append(f"Only {free // 1024**2} MB free on the bench disk; the backup and build need at least 3 GB")
    return {"op": op, "label": OPS[op], "changes": changes, "blockers": blockers, "notices": notices,
            "bench_apps": [{"app": k, "version": v.get("version"), "branch": v.get("branch"), "commit": (v.get("commit") or "")[:10]}
                           for k, v in bench_apps.items()],
            "summary": {"changes": len(changes), "blockers": len(blockers)}, "disk_free_bytes": free or None}


def _resolve(host: str) -> list[str]:
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)})
    except OSError:
        return []


# --------------------------------------------------------------------------- approval


def approve(db: Session, plan: Run, user: User, override_window: bool = False, now: datetime | None = None) -> Run:
    now = now or utcnow()
    dep = plan.deployment
    if plan.kind != RunKind.day2_plan or plan.status != RunStatus.succeeded:
        raise Day2Error("Only a finished change plan can be approved")
    newer = db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.day2_plan, Run.created_at > plan.created_at))
    if newer:
        raise Day2Error("A newer plan exists. Review and approve that one")
    if db.scalar(select(Run).where(Run.plan_run_id == plan.id)):
        raise Day2Error("This plan was already approved")
    created = plan.created_at if plan.created_at.tzinfo else plan.created_at.replace(tzinfo=now.tzinfo)
    if now - created > PLAN_MAX_AGE:
        raise Day2Error("This plan is older than 24 hours. Run a new plan")
    result = plan.result or {}
    if result.get("blockers"):
        raise Day2Error("The plan has blockers. Fix them and plan again")
    if not result.get("changes"):
        raise Day2Error("Nothing to change")
    if _busy(db, dep):
        raise Day2Error("An install, change or migration is already running for this deployment")
    if deploy.requires_admin(dep) and user.role != UserRole.admin:
        raise Day2Error("This deployment is production. Only an admin can approve it")
    try:
        window = maintenance.gate(dep, user, override_window, now)
    except maintenance.WindowError as exc:
        raise Day2Error(str(exc)) from None
    run = Run(deployment_id=dep.id, kind=RunKind.day2, status=RunStatus.approved, requested_by_id=user.id, approved_by_id=user.id,
              approved_at=now, plan_run_id=plan.id, params={**(plan.params or {}), **window})
    run.steps = [RunStep(position=i + 1, name=n) for i, n in enumerate(STEPS)]
    db.add(run)
    db.flush()
    return run


# --------------------------------------------------------------------------- execution


def _root_password(db: Session, dep: Deployment, purpose: str) -> str:
    kind, name = deploy.CREDENTIALS[0]
    s = db.scalar(select(Secret).where(Secret.deployment_id == dep.id, Secret.kind == kind, Secret.name == name))
    if s is None:
        raise RuntimeError("This deployment has no MariaDB root password stored")
    return secrets.read(db, s, purpose=purpose)


def site_admin_secret_name(site: str) -> str:
    return f"site_admin_password:{site}"


def execute(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    dep = run.deployment
    params = dict(run.params or {})
    masker = Masker()
    first_key: str | None = None
    plan_report: dict = {}
    result: dict = {}
    try:
        is_plan = run.kind == RunKind.day2_plan
        if not is_plan:
            if run.approved_by_id is None or run.approved_at is None:
                raise RuntimeError("Refusing to run without a recorded approval")
            err = maintenance.check_at_start(run)
            if err:
                raise RuntimeError(err)
        run.status, run.started_at = RunStatus.running, utcnow()
        db.commit()
        key = ssh_keys.private_key_secret(db, dep.client_id)
        if key is None:
            raise RuntimeError("This client has no SSH key")
        purpose = f"{run.kind.value} run {run.id}"
        private_key = secrets.read(db, key, purpose=purpose)
        masker.add(private_key)
        extravars = {**base_vars(dep, params), "lp_day2_mode": "plan" if is_plan else "apply",
                     "lp_day2_token": uuid.UUID(str(run.id)).hex[:12]}
        if not is_plan:
            pw = _root_password(db, dep, purpose)
            masker.add(pw)
            extravars["lp_db_root_password"] = pw
            if params["op"] == "site_add":
                admin_pw = pysecrets.token_urlsafe(24)
                masker.add(admin_pw)
                extravars["lp_new_site_admin_password"] = admin_pw
                if params.get("first_user"):
                    # Phase 21: the key of the first user's set-password link. Emailed to them, never stored.
                    first_key = pysecrets.token_urlsafe(32)
                    masker.add(first_key)
                    extravars["lp_first_user_key"] = first_key
        db.commit()
        log = StepLog(db, run, masker, {} if is_plan else STEP_OF)
        failed_at: list[RunStep] = []

        def on_event(event: dict) -> None:
            data = event.get("event_data", {}) or {}
            if event.get("event") == "runner_on_failed" and not data.get("ignore_errors") and not failed_at:
                failed_at.append(log.current)
                log.current.error_message = masker(ansible_run.event_msg(data.get("res") or {}))[:1000]
            if event.get("event") == "playbook_on_task_start":
                log.task(str(data.get("task", "")))
            if event.get("stdout"):
                log.line(event["stdout"])
            if event.get("event") == "runner_on_ok" and data.get("task") == PLAN_TASK:
                plan_report.update((data.get("res") or {}).get("msg", {}) or {})
            if event.get("event") == "runner_on_ok" and data.get("task") == RESULT_TASK:
                result.update(verify._as_dict((data.get("res") or {}).get("msg", {})))  # noqa: SLF001
            if event.get("event") in ("runner_on_ok", "runner_on_failed"):
                log.flush()

        playbook = str(get_settings().ansible_dir / "playbooks" / PLAYBOOK)
        outcome = runner(playbook, _hosts(dep), private_key, extravars=extravars, on_event=on_event, timeout=1800 if is_plan else TIMEOUT)
        del private_key
        bad = {**outcome.unreachable, **outcome.failed}
        if is_plan:
            rep = {k: (_parse(v) if k in ("remotes", "site_apps") else v) for k, v in plan_report.items()}
            run.result = evaluate_plan(dep, params, rep)
            if bad:
                host, msg = next(iter(bad.items()))
                _finish(db, run, False, masker(f"{host}: {msg}"))
            else:
                _finish(db, run, True)
        else:
            rolled = bool(result.get("rolled_back"))
            run.result = {"op": params["op"], "label": OPS[params["op"]], "rolled_back": rolled,
                          "rollback_ok": result.get("rollback_ok"), "backup": result.get("backup"),
                          "commits_before": result.get("commits_before"), "commits_after": result.get("commits_after"),
                          "summary": {"changed": not bad, "rolled_back": rolled}}
            if bad:
                host, msg = next(iter(bad.items()))
                failed_step = failed_at[0] if failed_at else next((s for s in run.steps if s.status == RunStepStatus.running), None)
                where = f" at step {failed_step.position} ({failed_step.name})" if failed_step else ""
                tail = (" Rolled back to the state before the change." if result.get("rollback_ok")
                        else " The automatic rollback didn't finish: check the site now." if rolled else "")
                _finish(db, run, False, masker(f"Failed{where}: {host}: {msg}.{tail}"))
                if failed_step is not None:
                    failed_step.status = RunStepStatus.failed
                rb = run.steps[-1]
                if rolled:
                    rb.status = RunStepStatus.succeeded if result.get("rollback_ok") else RunStepStatus.failed
            else:
                rb = run.steps[-1]
                _finish(db, run, True)
                rb.status, rb.log = RunStepStatus.skipped, "Not needed: the change succeeded."
                _record(db, dep, params, run)
                try:
                    v = verify.start(db, dep, None)
                    run.result = {**run.result, "verify_run_id": str(v.id)}
                except verify.QueueUnavailable:
                    pass
            if params["op"] == "site_add" and not bad:
                secrets.store(db, client_id=dep.client_id, deployment_id=dep.id, kind=SecretKind.admin_password,
                              name=site_admin_secret_name(params["site"]), value=extravars["lp_new_site_admin_password"], actor=None)
            for k in ("first_user", "deleted_to"):
                if result.get(k):
                    run.result = {**run.result, k: result[k]}
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        _finish(db, run, False, masker(str(exc)) or exc.__class__.__name__)
    db.commit()
    if params.get("portal_request_id"):
        # Phase 21: a client portal request moves on (approval by its launch policy, or the outcome).
        from app.services import portal  # noqa: PLC0415

        portal.after_run(db, run, first_user_key=first_key)
    return run


def _record(db: Session, dep: Deployment, params: dict, run: Run) -> None:
    """Keep the deployment's app and site list in step with the server, so a later install includes them."""
    op = params["op"]
    apps = [dict(a) for a in dep.apps or []]
    if op == "app_install" and params["site"] == dep.site_name and not any(a["name"] == params["app"] for a in apps):
        entry = {"name": params["app"]}
        if params["app"] not in standards.KNOWN_APPS:
            entry.update(repo=params["repo"], branch=params["branch"])
        dep.apps = [*apps, entry]
    elif op == "app_install" and params["site"] != dep.site_name:  # an added site keeps its app list (Phase 21)
        dep.extra_sites = [{**s, "apps": [*s.get("apps", []), params["app"]]}
                           if s["site_name"] == params["site"] and params["app"] not in s.get("apps", []) else s
                           for s in dep.extra_sites or []]
    elif op == "app_remove" and params["site"] != dep.site_name:
        dep.extra_sites = [{**s, "apps": [a for a in s.get("apps", []) if a != params["app"]]}
                           if s["site_name"] == params["site"] else s for s in dep.extra_sites or []]
    elif op == "site_delete":
        from app.models import FrappeSite  # noqa: PLC0415

        dep.extra_sites = [s for s in dep.extra_sites or [] if s["site_name"] != params["site"]]
        for row in db.scalars(select(FrappeSite).where(FrappeSite.deployment_id == dep.id, FrappeSite.site_name == params["site"])):
            db.delete(row)
    elif op == "app_remove" and params["site"] == dep.site_name:
        dep.apps = [a for a in apps if a["name"] != params["app"]]
    elif op == "site_add":
        dep.extra_sites = [*(dep.extra_sites or []), {"site_name": params["site"], "apps": params.get("apps", []),
                                                     "ssl": bool(params.get("ssl")), "created_at": utcnow().isoformat(),
                                                     "run_id": str(run.id)}]


def queue(db: Session, run: Run) -> None:
    from app.workers import tasks  # noqa: PLC0415

    eta = maintenance.eta_of(run)
    try:
        run.celery_task_id = tasks.enqueue_day2(run.id) if eta is None else tasks.enqueue_day2(run.id, eta=eta)
    except Exception:  # noqa: BLE001 — broker down
        run.status = RunStatus.failed
        run.error_summary = "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise Day2Error(run.error_summary) from None
    db.commit()


def overview(db: Session, dep: Deployment) -> dict:
    runs = db.scalars(select(Run).where(Run.deployment_id == dep.id, Run.kind.in_((RunKind.day2_plan, RunKind.day2)))
                      .order_by(Run.created_at.desc()).limit(15)).all()
    return {
        "ops": [{"op": k, "label": v} for k, v in OPS.items()],
        "sites": sites(dep), "apps": [a["name"] for a in dep.apps or []], "known_apps": sorted(standards.KNOWN_APPS),
        "version_branch": version_branch(dep), "production": deploy.requires_admin(dep),
        "windows": maintenance.describe(dep.client), "window_applies": maintenance.applies(dep),
        "extra_sites": dep.extra_sites or [], "host_deployment_id": str(dep.host_deployment_id) if dep.host_deployment_id else None,
        "runs": [{"id": str(r.id), "kind": r.kind.value, "status": r.status.value, "op": (r.params or {}).get("op"),
                  "label": OPS.get((r.params or {}).get("op"), ""), "created_at": r.created_at, "finished_at": r.finished_at,
                  "summary": (r.result or {}).get("summary"), "error_summary": r.error_summary,
                  "waits_for_window": bool((r.params or {}).get("mw_waits")) and r.status == RunStatus.approved,
                  "window_start": (r.params or {}).get("mw_start")}
                 for r in runs],
    }



# --------------------------------------------------------------------------- a second bench on the same server


BENCH_DIR = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def create_second_bench(db: Session, host: Deployment, user: User, body: dict) -> tuple[Deployment, list[str]]:
    """A new install deployment that puts another bench next to `host`'s, on the same server (shared-server mode).

    Returns (deployment, warnings). It then goes through the normal flow: preflight, plan, approval, install.
    Raises Day2Error."""
    from app.models import DeploymentStatus, Server  # noqa: PLC0415
    from app.services import inventory  # noqa: PLC0415

    if hosting.is_hosting(host) or existing.is_existing(host):
        raise Day2Error("A second bench can go next to a Launchpad install only (client-built servers: not yet)")
    if host.host_deployment_id:
        raise Day2Error("Pick the server's first bench as the host")
    if host.tier != 1 or len(host.servers) != 1:
        raise Day2Error("A second bench needs a single-server (Tier 1) host")
    if not db.scalar(select(Run).where(Run.deployment_id == host.id, Run.kind == RunKind.execute, Run.status == RunStatus.succeeded)):
        raise Day2Error("Finish the host's install first")
    version = body.get("frappe_version") or host.frappe_version
    spec_v = standards.frappe_versions().get(version)
    if spec_v is None:
        raise Day2Error(f"Unknown Frappe version {version}")
    srv = host.servers[0]
    if srv.os_version and srv.os_version not in spec_v.get("ubuntu", []):
        raise Day2Error(f"{version} needs Ubuntu {' or '.join(spec_v['ubuntu'])}; the server runs {srv.os_version}")
    bench_dir = (body.get("bench_dir") or f"frappe-bench-{version.replace('version-', 'v')}").strip()
    if not BENCH_DIR.match(bench_dir):
        raise Day2Error("The bench directory may contain lowercase letters, digits, dots, dashes and underscores")
    host_dir = existing.bench_path(host).rsplit("/", 1)[-1]
    others = db.scalars(select(Deployment).where(Deployment.host_deployment_id == host.id)).all()
    if bench_dir in {host_dir, *(d.bench_path.rsplit("/", 1)[-1] for d in others if d.bench_path)}:
        raise Day2Error(f"{bench_dir} is already a bench on this server")

    env = srv.environment.value if hasattr(srv.environment, "value") else srv.environment
    server = {"hostname": srv.hostname, "public_ip": srv.public_ip, "private_ip": srv.private_ip, "ssh_port": srv.ssh_port,
              "ssh_user": srv.ssh_user, "roles": list(srv.roles), "vcpu": srv.vcpu, "ram_gb": srv.ram_gb, "disk_gb": srv.disk_gb,
              "environment": env}
    backup = {k: v for k, v in (host.backup_config or {}).items() if k != "s3_prefix"}
    raw = {"name": body.get("name") or f"{body.get('site_name', '')} ({bench_dir})", "site_name": body.get("site_name"),
           "frappe_version": version, "apps": body.get("apps") or [], "ssl_enabled": body.get("ssl_enabled", host.ssl_enabled),
           "ssl_email": body.get("ssl_email") or host.ssl_email, "backup": backup, "tier": 1, "servers": [server]}
    spec, result = inventory.validate_inventory(raw)
    if not result.valid or spec is None:
        raise Day2Error("; ".join(f"{e.loc}: {e.message}" for e in result.errors) or "Invalid input")
    if db.scalar(select(Deployment).where(Deployment.client_id == host.client_id, Deployment.site_name == spec.site_name)):
        raise Day2Error(f"This client already has a deployment for {spec.site_name}")

    user_name = existing.bench_user(host)
    dep = Deployment(
        client_id=host.client_id, name=spec.name, site_name=spec.site_name, frappe_version=spec.frappe_version, tier=1,
        apps=[a.model_dump(exclude_none=True) for a in spec.apps], ssl_enabled=spec.ssl_enabled, ssl_email=spec.ssl_email,
        backup_config=spec.backup.model_dump(), status=DeploymentStatus.validated, created_by_id=user.id,
        project_id=host.project_id, stage_id=host.stage_id, kind="install", host_deployment_id=host.id,
        bench_user=user_name, bench_path=f"/home/{user_name}/{bench_dir}",
    )
    dep.servers = [Server(**s.model_dump(mode="json")) for s in spec.servers]
    db.add(dep)
    db.flush()
    # The server's MariaDB root password is the host's; backups go to the same bucket with the same keys.
    kind, name = deploy.CREDENTIALS[0]
    root = db.scalar(select(Secret).where(Secret.deployment_id == host.id, Secret.kind == kind, Secret.name == name))
    if root is None:
        raise Day2Error("The host has no MariaDB root password stored")
    secrets.store(db, client_id=dep.client_id, deployment_id=dep.id, kind=kind, name=name,
                  value=secrets.read(db, root, purpose=f"second bench {dep.id} on the host's server"), actor=user)
    for kind_b, name_b, _ in deploy.BACKUP_CREDENTIALS:
        s = db.scalar(select(Secret).where(Secret.deployment_id == host.id, Secret.kind == kind_b, Secret.name == name_b))
        if s is not None:
            secrets.store(db, client_id=dep.client_id, deployment_id=dep.id, kind=kind_b, name=name_b,
                          value=secrets.read(db, s, purpose=f"second bench {dep.id} backups"), actor=user)
    warnings = [f"{w.loc}: {w.message}" for w in result.warnings]
    host_db = standards.frappe_versions().get(host.frappe_version, {}).get("mariadb", {}).get("version")
    new_db = spec_v.get("mariadb", {}).get("version")
    if host_db and new_db and host_db != new_db:
        warnings.append(f"The new bench uses the server's MariaDB {host_db} as it is; the {version} runbook asks for {new_db}. "
                        "Launchpad never upgrades a shared server's MariaDB")
    return dep, warnings
