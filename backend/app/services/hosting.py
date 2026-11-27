"""App hosting, Vercel-style (Phase 18). See docs/decisions.md D26.

- A hosting setup is a Deployment with kind "hosting": its servers have only the role `hosting` and are prepared
  by playbooks/hosting.yml (Docker, Caddy, firewall, agent) through the normal plan -> approval -> execute.
- Apps run on one hosting server each, as containers built on that server from tested Dockerfile templates per
  platform (roles/hosting_app). The user's commands are written into files that run inside the container only.
- Deploys are blue/green: two loopback ports per app; the new container must pass its health check before Caddy
  switches to it, so a failed deploy leaves the previous release serving.
- Production stages: deploys and rollbacks wait for an admin's approval; restart/stop/start/remove need an admin.
  Other stages deploy straight away (the requester is recorded as the approver).
- Environment variables: names and build-time flags on the app, values in one encrypted Secret per app. Values are
  never returned to the frontend and are masked in every log line.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets as pysecrets
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import standards
from app.core.config import get_settings
from app.models import (
    Client,
    Deployment,
    DeploymentStatus,
    Run,
    RunKind,
    RunStatus,
    RunStep,
    RunStepStatus,
    Secret,
    SecretKind,
    Server,
    User,
    UserRole,
)
from app.models.base import utcnow
from app.models.hosting import HostingAddon, HostingApp, HostingAppState, HostingRelease
from app.services import ansible_run, codecheck, secrets, ssh_keys
from app.services.masking import Masker

KIND = "hosting"
PLAYBOOK = "hosting.yml"
APP_PLAYBOOK = "hosting_app.yml"

# Steps of a hosting server's plan/prepare run (playbooks/hosting.yml; role name = step key).
STEPS: list[tuple[str, str]] = [
    ("prepare", "Check the server (Ubuntu, hosting only, no Frappe bench)"),
    ("hosting_server", "Docker, Caddy, firewall, image cleanup, add-on backups"),
    ("monitoring", "Launchpad agent"),
]

DEPLOY_STEPS: list[tuple[str, str]] = [
    ("addons", "Add-ons"),
    ("clone", "Get the code"),
    ("checks", "Code checks: secrets, code, dependencies (never blocking)"),
    ("build", "Build the image"),
    ("image_checks", "Image scan and SBOM (never blocking)"),
    ("start", "Start the new container"),
    ("health", "Health check"),
    ("switch", "Switch traffic (Caddy)"),
    ("cleanup", "Stop the old container, keep the last images"),
]
# Ansible task-name prefix -> step key (roles/hosting_app/tasks/deploy.yml).
DEPLOY_PREFIX = {"Add-ons": "addons", "Clone": "clone", "Checks": "checks", "Launchpad code checks": "checks",
                 "Build": "build", "Image checks": "image_checks", "Launchpad image checks": "image_checks",
                 "Start": "start", "Health": "health",
                 "Switch": "switch", "Cleanup": "cleanup", "Launchpad app result": "cleanup"}
ACTION_LABELS = {"restart": "Restart the app", "stop": "Stop the app", "start": "Start the app",
                 "logs": "Read the app's log", "remove": "Remove the app", "addons": "Start the add-ons",
                 "dast": "Passive security scan of the live URL (OWASP ZAP baseline)"}
# Phase 20D: the role's check results (task name -> kind).
CHECK_TASKS = {"Launchpad code checks": "code", "Launchpad image checks": "image", "Launchpad dast checks": "dast"}
RESULT_TASK = "Launchpad app result"
LOGS_TASK = "Launchpad app logs"

ACTIVE = (RunStatus.pending, RunStatus.awaiting_approval, RunStatus.approved, RunStatus.running)
ADDON_KINDS = ("postgres", "redis")

NODE_INSTALL = ("if [ -f pnpm-lock.yaml ]; then corepack enable && pnpm install --frozen-lockfile; "
                "elif [ -f yarn.lock ]; then corepack enable && yarn install --frozen-lockfile; "
                "elif [ -f package-lock.json ]; then npm ci; else npm install; fi")
PY_INSTALL = ("if [ -f requirements.txt ]; then pip install -r requirements.txt; "
              "elif [ -f pyproject.toml ]; then pip install .; fi")

# Platform presets: defaults the form shows and the deploy uses when a field is blank.
PRESETS: dict[str, dict[str, Any]] = {
    "static": {"label": "Static HTML", "runtime": "node", "port": 8080, "install": None, "build": None, "start": None,
               "output": "", "needs_start": False,
               "help": "Plain HTML/CSS/JS served by nginx. Give a build command (and output folder) if it needs one."},
    "react": {"label": "React / Vite (static)", "runtime": "node", "port": 8080, "install": NODE_INSTALL,
              "build": "npm run build", "start": None, "output": "dist", "needs_start": False,
              "help": "Built to static files (output folder dist, or build for Create React App) and served by nginx "
                      "with single-page-app routing."},
    "nextjs": {"label": "Next.js", "runtime": "node", "port": 3000, "install": NODE_INSTALL, "build": "npm run build",
               "start": 'node_modules/.bin/next start -p "$PORT"', "output": None, "needs_start": False,
               "help": "Runs `next start`. NEXT_PUBLIC_* variables must be marked build-time."},
    "node": {"label": "Node.js", "runtime": "node", "port": 3000, "install": NODE_INSTALL, "build": None,
             "start": "npm start", "output": None, "needs_start": False,
             "help": "Any Node.js server. It must listen on $PORT (or the internal port set here)."},
    "python": {"label": "Python (FastAPI / Flask / Django)", "runtime": "python", "port": 8000, "install": PY_INSTALL,
               "build": None, "start": None, "output": None, "needs_start": True,
               "help": 'e.g. uvicorn main:app --host 0.0.0.0 --port "$PORT", or gunicorn app:app -b 0.0.0.0:"$PORT"'},
    "dockerfile": {"label": "Custom Dockerfile", "runtime": None, "port": 8000, "install": None, "build": None,
                   "start": None, "output": None, "needs_start": False,
                   "help": "Builds the Dockerfile in the root directory. Build-time variables arrive as build args "
                           "(declare them with ARG)."},
}


def _uuid(v):
    """IDs kept in run.params are strings; db.get needs a UUID. None stays None (db.get(..., None) is refused)."""
    import uuid  # noqa: PLC0415

    try:
        return uuid.UUID(str(v)) if v else uuid.UUID(int=0)
    except ValueError:
        return uuid.UUID(int=0)


class HostingError(Exception):
    pass


class QueueUnavailable(Exception):
    pass


# --------------------------------------------------------------------------- settings


def cfg() -> dict:
    return standards._versions_file().get("hosting", {})  # noqa: SLF001


def is_hosting(dep: Deployment | None) -> bool:
    return dep is not None and (dep.kind or "install") == KIND


def is_production(dep: Deployment) -> bool:
    from app.services import deploy  # noqa: PLC0415

    return deploy.requires_admin(dep)


def extravars(dep: Deployment) -> dict:
    """Variables for playbooks/hosting.yml besides the agent's own. No secrets."""
    email = (dep.ssl_email or "").strip() or get_settings().first_admin_email or "admin@example.com"
    return {"lp_acme_email": email, "lp_production": is_production(dep)}


def runtime_image(platform: str, version: str | None) -> str | None:
    images = cfg().get("images", {})
    runtime = PRESETS[platform]["runtime"]
    if runtime is None:
        return None
    version = version or images.get(f"{runtime}_default")
    return images[runtime].format(version=version)


def presets_out() -> dict:
    images = cfg().get("images", {})
    return {
        "platforms": [{"key": k, **{f: v[f] for f in ("label", "port", "install", "build", "start", "output", "needs_start", "help", "runtime")}}
                      for k, v in PRESETS.items()],
        "node_versions": images.get("node_allowed", []), "node_default": images.get("node_default"),
        "python_versions": images.get("python_allowed", []), "python_default": images.get("python_default"),
    }


# --------------------------------------------------------------------------- validation


def server_ready(db: Session, dep: Deployment) -> bool:
    """A hosting server is prepared once a prepare run (execute) succeeded."""
    return db.scalar(select(Run.id).where(Run.deployment_id == dep.id, Run.kind == RunKind.execute,
                                          Run.status == RunStatus.succeeded).limit(1)) is not None


def live_apps(db: Session, every_client: bool = False, **where) -> list[HostingApp]:
    q = select(HostingApp).where(HostingApp.status != "removed")
    for k, v in where.items():
        q = q.where(getattr(HostingApp, k) == v)
    # every_client: domain clash checks must see apps of clients the engineer isn't assigned to (Phase 17).
    return list(db.scalars(q, execution_options={"skip_client_scope": True} if every_client else {}))


def allocate_port(db: Session, server_id, exclude_app_id=None) -> int:
    """The lowest free pair of loopback ports on the server (blue/green)."""
    ports = cfg().get("ports", {})
    base, top = int(ports.get("app_base", 20000)), int(ports.get("app_max", 29999))
    used = {a.host_port for a in live_apps(db, server_id=server_id) if a.id != exclude_app_id}
    for p in range(base, top, 2):
        if p not in used:
            return p
    raise HostingError("No free ports left on this server")


def validate_app(db: Session, dep: Deployment, data: dict, app: HostingApp | None = None) -> list[str]:
    """Cross-record checks. Returns problems (empty = fine)."""
    problems = []
    preset = PRESETS[data["platform"]]
    server = db.get(Server, data["server_id"]) if data.get("server_id") else (app.server if app else None)
    if server is None or server.deployment_id != dep.id:
        problems.append("Pick one of this hosting setup's servers")
    elif not server_ready(db, dep):
        problems.append("The hosting server isn't prepared yet: run Prepare (plan -> approve) first")
    if app is None and server is not None:
        if any(a.name == data["name"] for a in live_apps(db, server_id=server.id)):
            problems.append(f"An app called {data['name']} already exists on {server.hostname}")
    if preset["needs_start"] and not data.get("start_command"):
        problems.append(f"{preset['label']} needs a start command, e.g. {preset['help'].split('e.g. ')[-1]}")
    if data["platform"] in ("react",) and data.get("output_dir") == "":
        problems.append("React needs the build output folder (dist for Vite, build for Create React App)")
    runtime = preset["runtime"]
    if data.get("runtime_version") and runtime:
        allowed = cfg().get("images", {}).get(f"{runtime}_allowed", [])
        if data["runtime_version"] not in allowed:
            problems.append(f"{runtime.capitalize()} {data['runtime_version']} isn't offered; pick one of {', '.join(allowed)}")
    taken = {}
    for other in live_apps(db, every_client=True):
        if app is not None and other.id == app.id:
            continue
        for d in other.domains or []:
            taken[d] = other.name
    for d in data["domains"]:
        if d in taken:
            problems.append(f"{d} is already used by the app {taken[d]}")
    frappe_sites = set(db.scalars(select(Deployment.site_name).where(Deployment.kind != KIND),
                                  execution_options={"skip_client_scope": True}))
    for d in data["domains"]:
        if d in frappe_sites:
            problems.append(f"{d} is a Frappe site managed by Launchpad")
    return problems


def apply_fields(app: HostingApp, data: dict) -> None:
    preset = PRESETS[data["platform"]]
    for f in ("name", "repo_url", "branch", "platform", "root_dir", "install_command", "build_command", "start_command",
              "output_dir", "runtime_version", "domains", "cpu_limit", "memory_mb", "health_path", "auto_deploy",
              "previews_enabled", "preview_domain", "code_checks", "dast_enabled"):
        if f in data:
            setattr(app, f, data[f])
    app.container_port = data.get("container_port") or preset["port"]


def resolved(app: HostingApp) -> dict:
    """The app's commands with the platform defaults filled in."""
    p = PRESETS[app.platform]
    install = app.install_command or p["install"]
    build = app.build_command or p["build"]
    if app.platform == "static" and app.build_command and not app.install_command:
        install = NODE_INSTALL
    output = app.output_dir if app.output_dir not in (None, "") else p["output"]
    return {"install_command": install, "build_command": build, "start_command": app.start_command or p["start"],
            "output_dir": output or ""}


# --------------------------------------------------------------------------- secrets


def env_secret_name(app_id) -> str:
    return f"app_env:{app_id}"


def _secret(db: Session, client_id, name: str) -> Secret | None:
    return db.scalar(select(Secret).where(Secret.client_id == client_id, Secret.kind == SecretKind.other, Secret.name == name))


def read_env(db: Session, app: HostingApp, purpose: str) -> dict[str, str]:
    """Stored values; a preview with no variables of its own uses its parent's."""
    s = _secret(db, app.client_id, env_secret_name(app.id))
    if s is None and app.parent_app_id:
        parent = db.get(HostingApp, app.parent_app_id)
        return read_env(db, parent, purpose) if parent else {}
    if s is None:
        return {}
    try:
        data = json.loads(secrets.read(db, s, purpose=purpose))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except ValueError:
        return {}


def env_meta(db: Session, app: HostingApp) -> list[dict]:
    if not app.env_meta and app.parent_app_id:
        parent = db.get(HostingApp, app.parent_app_id)
        return list(parent.env_meta or []) if parent else []
    return list(app.env_meta or [])


_DOTENV = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_dotenv(text: str) -> dict[str, str]:
    """KEY=value lines; quotes stripped; # comments and blank lines skipped. Raises HostingError on bad lines."""
    out: dict[str, str] = {}
    for n, line in enumerate((text or "").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _DOTENV.match(line)
        if not m:
            raise HostingError(f".env line {n} isn't KEY=value")
        key, value = m.group(1), m.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        out[key] = value
    return out


def set_env(db: Session, app: HostingApp, entries: list[dict], dotenv: str | None, actor: User | None) -> list[dict]:
    """Replace the app's variables. An entry without a value keeps the stored value; keys not listed are removed.
    Pasted .env lines are added (or replace) after the entries; names ending in a NEXT_PUBLIC_/VITE_/REACT_APP_
    prefix default to build-time."""
    from app.schemas.hosting import ENV_KEY, RESERVED_KEYS  # noqa: PLC0415

    current = read_env(db, app, purpose=f"edit variables of app {app.name}") if app.env_meta else {}
    values: dict[str, str] = {}
    flags: dict[str, bool] = {}
    for e in entries:
        if e.get("value") is None:
            if e["key"] not in current:
                raise HostingError(f"{e['key']} has no value")
            values[e["key"]] = current[e["key"]]
        else:
            values[e["key"]] = e["value"]
        flags[e["key"]] = bool(e.get("build_time"))
    for k, v in parse_dotenv(dotenv or "").items():
        if not ENV_KEY.match(k) or k.upper() in RESERVED_KEYS:
            raise HostingError(f"{k} can't be used as a variable name")
        values[k] = v
        flags.setdefault(k, k.startswith(("NEXT_PUBLIC_", "VITE_", "REACT_APP_")))
    secrets.store(db, client_id=app.client_id, deployment_id=app.deployment_id, kind=SecretKind.other,
                  name=env_secret_name(app.id), value=json.dumps(values), actor=actor)
    app.env_meta = [{"key": k, "build_time": flags[k]} for k in sorted(values)]
    return app.env_meta


def ensure_deploy_key(db: Session, client: Client, actor: User | None) -> str:
    """The client's read-only git deploy key (one per client). Returns the public line."""
    if client.git_deploy_public_key and _secret(db, client.id, "git_deploy_key"):
        return client.git_deploy_public_key
    private, public = ssh_keys.generate_keypair(f"launchpad-deploy-{client.code}")
    secrets.store(db, client_id=client.id, kind=SecretKind.other, name="git_deploy_key", value=private, actor=actor)
    client.git_deploy_public_key = public
    return public


def needs_deploy_key(repo_url: str) -> bool:
    return not repo_url.startswith("https://")


def webhook_secret(db: Session, app: HostingApp, actor: User | None, rotate: bool = False) -> tuple[str, bool]:
    """(secret, created_now). The value is shown once, when created or rotated."""
    name = f"app_webhook:{app.id}"
    s = _secret(db, app.client_id, name)
    if s and not rotate:
        return "", False
    value = pysecrets.token_urlsafe(32)
    secrets.store(db, client_id=app.client_id, deployment_id=app.deployment_id, kind=SecretKind.other, name=name,
                  value=value, actor=actor)
    return value, True


def has_webhook(db: Session, app: HostingApp) -> bool:
    return _secret(db, app.client_id, f"app_webhook:{app.id}") is not None


# --------------------------------------------------------------------------- runs


def _active_run(db: Session, app: HostingApp) -> Run | None:
    for r in db.scalars(select(Run).where(Run.deployment_id == app.deployment_id, Run.kind.in_((RunKind.app_deploy, RunKind.app_action)),
                                          Run.status.in_(ACTIVE))):
        if (r.params or {}).get("app_id") == str(app.id) and r.status != RunStatus.awaiting_approval:
            return r
    return None


def _server_busy(db: Session, dep: Deployment) -> bool:
    return db.scalar(select(Run.id).where(Run.deployment_id == dep.id, Run.kind.in_((RunKind.plan, RunKind.execute)),
                                          Run.status.in_((RunStatus.pending, RunStatus.approved, RunStatus.running))).limit(1)) is not None


def _steps(run: Run, steps: list[tuple[str, str]]) -> None:
    run.steps = [RunStep(position=i + 1, name=label) for i, (_, label) in enumerate(steps)]


def image_tag(release: HostingRelease) -> str:
    return f"r{utcnow():%Y%m%d%H%M%S}-{str(release.id)[:8]}"


def create_deploy(db: Session, app: HostingApp, user: User | None, *, branch: str | None = None,
                  rollback_to: HostingRelease | None = None, trigger: str = "user") -> Run:
    """A deploy (or rollback) run. Production waits for an admin's approval; elsewhere it's approved at once."""
    dep = app.deployment
    if app.status == "removed":
        raise HostingError("This app was removed")
    if not server_ready(db, dep):
        raise HostingError("The hosting server isn't prepared yet")
    if _server_busy(db, dep):
        raise HostingError("The hosting server is being prepared. Deploy when that run has finished")
    if _active_run(db, app):
        raise HostingError("Another deploy or action is running for this app")
    if rollback_to is not None:
        if rollback_to.app_id != app.id or rollback_to.status not in ("live", "superseded") or rollback_to.kind not in ("deploy", "rollback"):
            raise HostingError("Only a release that was live can be rolled back to")
        if rollback_to.image_tag not in kept_images(app):
            raise HostingError(f"Only the last {keep_count()} releases are kept on the server")
        if app.current_release_id == rollback_to.id:
            raise HostingError("That release is already live")
    production = is_production(dep)
    release = HostingRelease(app_id=app.id, kind="rollback" if rollback_to else "deploy",
                             branch=rollback_to.branch if rollback_to else (branch or app.branch),
                             commit_sha=rollback_to.commit_sha if rollback_to else None,
                             image_tag="pending", rollback_of_id=rollback_to.id if rollback_to else None,
                             trigger=trigger, requested_by_id=user.id if user else None,
                             status="awaiting_approval" if production else "queued")
    db.add(release)
    db.flush()
    release.image_tag = rollback_to.image_tag if rollback_to else image_tag(release)
    run = Run(deployment_id=dep.id, kind=RunKind.app_deploy, requested_by_id=user.id if user else None,
              params={"app_id": str(app.id), "release_id": str(release.id), "action": "rollback" if rollback_to else "deploy",
                      "trigger": trigger, "branch": release.branch})
    _steps(run, DEPLOY_STEPS)
    if production:
        run.status = RunStatus.awaiting_approval
    else:
        # Non-production: the request is the approval (recorded user and time; "webhook" for pushes).
        run.status, run.approved_at = RunStatus.approved, utcnow()
        run.approved_by_id = user.id if user else None
    db.add(run)
    db.flush()
    release.run_id = run.id
    if rollback_to:
        for st in run.steps[1:3]:
            st.status, st.log = RunStepStatus.skipped, f"Rollback: reuses the image of release {rollback_to.image_tag}.\n"
    return run


def approve(db: Session, run: Run, user: User) -> Run:
    if run.kind != RunKind.app_deploy or run.status != RunStatus.awaiting_approval:
        raise HostingError("Only a deploy waiting for approval can be approved")
    if is_production(run.deployment) and user.role != UserRole.admin:
        raise HostingError("This is a production stage. Only an admin can approve deploys")
    app = db.get(HostingApp, _uuid((run.params or {}).get("app_id")))
    if app is None or app.status == "removed":
        raise HostingError("The app no longer exists")
    newer = [r for r in db.scalars(select(Run).where(Run.deployment_id == run.deployment_id, Run.kind == RunKind.app_deploy,
                                                      Run.created_at > run.created_at))
             if (r.params or {}).get("app_id") == str(app.id)]
    if newer:
        raise HostingError("A newer deploy of this app exists. Approve that one")
    if _active_run(db, app):
        raise HostingError("Another deploy or action is running for this app")
    run.status, run.approved_by_id, run.approved_at = RunStatus.approved, user.id, utcnow()
    release = db.get(HostingRelease, _uuid(run.params.get("release_id")))
    if release:
        release.status = "queued"
    return run


def cancel(db: Session, run: Run, user: User) -> Run:
    if run.status != RunStatus.awaiting_approval:
        raise HostingError("Only a deploy waiting for approval can be cancelled")
    run.status, run.finished_at, run.error_summary = RunStatus.cancelled, utcnow(), f"Cancelled by {user.email}"
    release = db.get(HostingRelease, _uuid((run.params or {}).get("release_id")))
    if release:
        release.status = "cancelled"
    return run


def create_action(db: Session, app: HostingApp, user: User, action: str, *, lines: int = 200, remove_data: bool = False) -> Run:
    """restart / stop / start / logs / remove / addons. Production: admin only (the request is the approval)."""
    dep = app.deployment
    if app.status == "removed":
        raise HostingError("This app was removed")
    if action != "logs" and is_production(dep) and user.role != UserRole.admin:
        raise HostingError("This is a production stage. Only an admin can do that")
    if action in ("restart", "stop", "start", "logs") and app.active_slot is None:
        raise HostingError("The app hasn't been deployed yet")
    if not server_ready(db, dep):
        raise HostingError("The hosting server isn't prepared yet")
    if _active_run(db, app):
        raise HostingError("Another deploy or action is running for this app")
    run = Run(deployment_id=dep.id, kind=RunKind.app_action, requested_by_id=user.id, status=RunStatus.approved,
              approved_by_id=user.id, approved_at=utcnow(),
              params={"app_id": str(app.id), "action": action, "lines": lines, "remove_data": remove_data})
    _steps(run, [("action", ACTION_LABELS[action])])
    db.add(run)
    db.flush()
    return run


def keep_count() -> int:
    return int(cfg().get("keep_images", 5))


def kept_images(app: HostingApp) -> list[str]:
    """Image tags of the last N releases that were live (the server keeps these for rollback)."""
    tags: list[str] = []
    for r in sorted(app.releases, key=lambda r: r.created_at, reverse=True):
        if r.status in ("live", "superseded") and r.image_tag not in tags:
            tags.append(r.image_tag)
    return tags[: keep_count()]


def addon_vars(db: Session, app: HostingApp, purpose: str) -> tuple[list[dict], dict[str, str]]:
    """([{kind, image, password}], env vars the app gets: DATABASE_URL / REDIS_URL)."""
    images = cfg().get("images", {})
    out, env = [], {}
    for a in app.addons:
        s = _secret(db, app.client_id, f"addon:{a.id}")
        if s is None:
            continue
        pw = secrets.read(db, s, purpose=purpose)
        out.append({"kind": a.kind, "image": images[a.kind], "password": pw})
        host = f"lp-{app.name}-{a.kind}"
        if a.kind == "postgres":
            env["DATABASE_URL"] = f"postgresql://app:{pw}@{host}:5432/app"
        else:
            env["REDIS_URL"] = f"redis://:{pw}@{host}:6379/0"
    return out, env


def add_addon(db: Session, app: HostingApp, kind: str, user: User) -> Run:
    if kind not in ADDON_KINDS:
        raise HostingError("Add-ons are postgres or redis")
    if any(a.kind == kind for a in app.addons):
        raise HostingError(f"This app already has {kind}")
    if app.parent_app_id:
        raise HostingError("Previews use no add-ons of their own")
    if is_production(app.deployment) and user.role != UserRole.admin:
        raise HostingError("This is a production stage. Only an admin can do that")
    addon = HostingAddon(app_id=app.id, kind=kind)
    db.add(addon)
    db.flush()
    secrets.store(db, client_id=app.client_id, deployment_id=app.deployment_id, kind=SecretKind.other,
                  name=f"addon:{addon.id}", value=pysecrets.token_hex(24), actor=user)
    db.refresh(app)
    return create_action(db, app, user, "addons")


def app_vars(app: HostingApp, release: HostingRelease | None, action: str) -> dict:
    r = resolved(app)
    images = cfg().get("images", {})
    slot = 0 if app.active_slot is None else (1 - app.active_slot)
    keep = kept_images(app)
    return {
        "name": app.name, "repo": app.repo_url, "branch": release.branch if release else app.branch,
        "platform": app.platform, "root_dir": app.root_dir or "",
        **r,
        "image": runtime_image(app.platform, app.runtime_version) or "", "static_image": images.get("static", ""),
        "container_port": app.container_port, "ports": [app.host_port, app.host_port + 1],
        "slot": slot, "live_slot": app.active_slot,
        "image_tag": release.image_tag if release else "", "rollback": action == "rollback",
        "keep_images": keep[: max(0, keep_count() - 1)],
        "domains": list(app.domains or []), "cpus": app.cpu_limit, "memory_mb": app.memory_mb,
        "health_path": app.health_path or "/",
    }


def inventory_for(server: Server) -> dict:
    from app.services import preflight  # noqa: PLC0415

    return {"all": {"hosts": {server.hostname: {
        "ansible_host": preflight.ssh_address(server), "ansible_port": server.ssh_port, "ansible_user": server.ssh_user,
        "ansible_python_interpreter": "/usr/bin/python3", "lp_roles": list(server.roles)}}}}


class StepLog:
    """Routes masked output to the step matching the task-name prefix; remembers the result tasks."""

    def __init__(self, db: Session, run: Run, masker: Masker, keys: list[str], prefix: dict[str, str]):
        self.db, self.run, self.masker, self.prefix = db, run, masker, prefix
        self.index = {k: i for i, k in enumerate(keys)}
        self.current = next((s for s in run.steps if s.status == RunStepStatus.pending), run.steps[0])
        self._mark(self.current)
        self.result: dict = {}
        self.logs: list[str] = []
        self.checks: dict[str, dict] = {}
        self.failed_msg: str | None = None

    def _mark(self, step: RunStep) -> None:
        if step.status == RunStepStatus.pending:
            step.status, step.started_at = RunStepStatus.running, utcnow()

    def task(self, name: str) -> None:
        for p, key in self.prefix.items():
            if name.startswith(p) and key in self.index:
                step = self.run.steps[self.index[key]]
                if step is not self.current and step.position > self.current.position:
                    if self.current.status == RunStepStatus.running:
                        self.current.status, self.current.finished_at = RunStepStatus.succeeded, utcnow()
                    self.current = step
                    self._mark(step)
                return

    def __call__(self, event: dict) -> None:
        data = event.get("event_data", {}) or {}
        name = event.get("event")
        task = str(data.get("task", ""))
        if name == "playbook_on_task_start":
            self.task(task)
        if event.get("stdout"):
            self.current.log = (self.current.log or "") + self.masker(event["stdout"]) + "\n"
        res = data.get("res") or {}
        if name == "runner_on_ok" and task == RESULT_TASK and isinstance(res.get("msg"), dict):
            self.result = res["msg"]
        if name == "runner_on_ok" and task in CHECK_TASKS and isinstance(res.get("msg"), dict):
            self.checks[CHECK_TASKS[task]] = res["msg"]
        if name == "runner_on_ok" and task == LOGS_TASK and isinstance(res.get("msg"), dict):
            self.logs = [self.masker(str(x)) for x in (res["msg"].get("lines") or [])][-2000:]
        if name == "runner_on_failed" and not data.get("ignore_errors"):
            self.failed_msg = self.masker(ansible_run.event_msg(res)) or "failed"
            self.current.error_message = self.failed_msg[:2000]
        self.db.commit()

    def finish(self, ok: bool) -> None:
        for st in self.run.steps:
            if st.status == RunStepStatus.running:
                st.status = RunStepStatus.succeeded if ok else RunStepStatus.failed
                st.finished_at = utcnow()
            elif st.status == RunStepStatus.pending:
                st.status = RunStepStatus.succeeded if ok and st.position < self.current.position else RunStepStatus.skipped
                if st.status == RunStepStatus.skipped and not st.log:
                    st.log = "Not needed for this run.\n" if ok else "Not run: an earlier step failed.\n"


def execute(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    """Run an app deploy/rollback or action. Commits progress as it goes."""
    params = dict(run.params or {})
    action = params.get("action", "deploy")
    app = db.get(HostingApp, _uuid(params.get("app_id")))
    release = db.get(HostingRelease, _uuid(params.get("release_id")))
    masker = Masker()
    is_deploy = run.kind == RunKind.app_deploy
    log = StepLog(db, run, masker, [k for k, _ in DEPLOY_STEPS] if is_deploy else ["action"],
                  DEPLOY_PREFIX if is_deploy else {})
    try:
        if app is None:
            raise RuntimeError("The app no longer exists")
        if run.approved_at is None or (run.approved_by_id is None and params.get("trigger") not in ("webhook", "auto")):
            raise RuntimeError("Refusing to run without a recorded approval")
        if params.get("trigger") in ("webhook", "auto") and run.approved_by_id is None and is_production(app.deployment):
            raise RuntimeError("Refusing to run: production deploys and scans need an admin's approval")
        run.status, run.started_at = RunStatus.running, utcnow()
        if release:
            release.status = "building"
        if is_deploy:
            app.status = "deploying"
        db.commit()

        purpose = f"{run.kind.value} run {run.id}"
        key_secret = ssh_keys.private_key_secret(db, app.client_id)
        if key_secret is None:
            raise RuntimeError("This client has no SSH key")
        private_key = secrets.read(db, key_secret, purpose=purpose)
        masker.add(private_key)
        extra: dict[str, Any] = {"lp_app_action": "deploy" if action in ("deploy", "rollback") else action,
                                 "lp_app": app_vars(app, release, action), "lp_logs_lines": int(params.get("lines", 200)),
                                 "lp_remove_data": bool(params.get("remove_data")), "lp_git_key": "",
                                 "lp_app_env_runtime": {}, "lp_app_env_build": {}, "lp_addons": [],
                                 "lp_checks": _checks_vars(app, action),
                                 "lp_dast_url": params.get("url") or codecheck.dast_url(app) or ""}
        if action == "dast" and not extra["lp_dast_url"]:
            raise RuntimeError("The app has no domain to scan")
        if action in ("deploy", "rollback", "addons"):
            addons, addon_env = addon_vars(db, app, purpose)
            for a in addons:
                masker.add(a["password"])
            extra["lp_addons"] = addons
        if action in ("deploy", "rollback"):
            env = read_env(db, app, purpose)
            for v in env.values():
                masker.add(v)
            build_keys = {m["key"] for m in env_meta(db, app) if m.get("build_time")}
            extra["lp_app_env_build"] = {k: v for k, v in env.items() if k in build_keys}
            extra["lp_app_env_runtime"] = {**addon_env, **{k: v for k, v in env.items() if k not in build_keys}}
            for v in addon_env.values():
                masker.add(v)
            if action == "deploy" and needs_deploy_key(app.repo_url):
                s = _secret(db, app.client_id, "git_deploy_key")
                if s is None:
                    raise RuntimeError("This repo needs the client's deploy key. Create it on the app page and add it to the repo")
                extra["lp_git_key"] = secrets.read(db, s, purpose=purpose)
                masker.add(extra["lp_git_key"])
        db.commit()
        playbook = str(get_settings().ansible_dir / "playbooks" / APP_PLAYBOOK)
        outcome = runner(playbook, inventory_for(app.server), private_key, extravars=extra, on_event=log, timeout=3600)
        del private_key, extra

        ok = outcome.rc == 0 and outcome.status == "successful" and not outcome.unreachable and not outcome.failed
        log.finish(ok)
        run.result = {"action": action, "app": app.name}
        if not ok:
            detail = log.failed_msg or next(iter(outcome.unreachable.values()), None) or next(iter(outcome.failed.values()), None) or outcome.status
            run.error_summary = masker(f"Failed at {log.current.name}: {detail}")[:2000]
        _after(db, run, app, release, action, ok, log)
        _after_checks(db, run, app, release, action, ok, log, masker)
        run.status = RunStatus.succeeded if ok else RunStatus.failed
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        msg = masker(str(exc)) or exc.__class__.__name__
        log.finish(False)
        log.current.status = RunStepStatus.failed
        log.current.error_message = log.current.error_message or msg[:2000]
        run.status, run.error_summary = RunStatus.failed, msg[:2000]
        if release and release.status in ("building", "queued"):
            release.status, release.error = "failed", msg[:2000]
        if app is not None and app.status == "deploying":
            app.status = "live" if app.active_slot is not None else "failed"
    finally:
        run.finished_at = utcnow()
        db.commit()
    if run.status == RunStatus.succeeded and action == "deploy" and app is not None:
        _auto_dast(db, app)
    return run


def _auto_dast(db: Session, app: HostingApp) -> None:
    """Phase 20D: after a successful non-production deploy, a passive DAST scan when the app has it on. Queued only
    once the deploy is committed as finished (else the scan would wait on, or race, the deploy). Never fails the deploy."""
    if not (app.dast_enabled and get_settings().shield_code_checks) or is_production(app.deployment) or not codecheck.dast_url(app):
        return
    try:
        queue_dast(db, app, None)
        db.commit()
    except Exception:  # noqa: BLE001 - the deploy succeeded; a missing scan shows as "not run"
        db.rollback()


def _after(db: Session, run: Run, app: HostingApp, release: HostingRelease | None, action: str, ok: bool, log: StepLog) -> None:
    if action in ("deploy", "rollback"):
        if ok and release is not None:
            for r in app.releases:
                if r.status == "live" and r.id != release.id:
                    r.status = "superseded"
            release.status, release.live_at = "live", utcnow()
            sha = str(log.result.get("commit") or "")
            if sha:
                release.commit_sha = sha[:64]
            app.active_slot = int(log.result.get("slot", 0 if app.active_slot is None else 1 - app.active_slot))
            app.current_release_id, app.status = release.id, "live"
            run.result.update({"release": release.image_tag, "commit": release.commit_sha, "slot": app.active_slot})
        else:
            if release is not None:
                release.status, release.error = "failed", run.error_summary
            app.status = "live" if app.active_slot is not None else "failed"
    elif action == "logs":
        run.result["lines"] = log.logs
    elif ok and action == "stop":
        app.status = "stopped"
    elif ok and action in ("start", "restart"):
        app.status = "live"
    elif ok and action == "remove":
        app.status, app.active_slot = "removed", None
        state = db.scalar(select(HostingAppState).where(HostingAppState.app_id == app.id))
        if state:
            db.delete(state)
    elif action == "addons":
        for a in app.addons:
            a.status = "running" if ok else "failed"


def _checks_vars(app: HostingApp, action: str) -> dict:
    v = codecheck.hosting_vars(app)
    if action == "dast":
        v["images"] = {**v["images"], "zap": v["zap"]}
    return v


def _after_checks(db: Session, run: Run, app: HostingApp, release: HostingRelease | None, action: str, ok: bool,
                  log: StepLog, masker: Masker) -> None:
    """Phase 20D: store the check results (even when the deploy failed later) and report them to the repo. Never
    changes the deploy's outcome."""
    if action == "dast":
        log.checks.setdefault("dast", {"error": "The scan didn't report (see the log)"})
        log.checks["url"] = (run.params or {}).get("url") or codecheck.dast_url(app) or ""
    if not log.checks:
        return
    stored = codecheck.store_hosting(db, run, app, release, log.checks, masker)
    # Reassign (not mutate): storing the checks flushed run.result, and an in-place change after that is lost.
    result = {**(run.result or {}),
              "checks": {c.kind: {"id": str(c.id), **codecheck.summarize(c.findings or [])} for c in stored}}
    code = next((c for c in stored if c.kind == "code"), None)
    if code is not None and release is not None and release.commit_sha:
        try:
            result["commit_status"] = codecheck.post_commit_status(db, app, release.commit_sha,
                                                                   codecheck.summarize(code.findings or []))
        except Exception as exc:  # noqa: BLE001
            result["commit_status"] = f"not sent ({exc.__class__.__name__})"
    run.result = result


def queue_dast(db: Session, app: HostingApp, user: User | None) -> Run:
    """A passive DAST run. Non-production: automatic (trigger auto). Production: only with an admin, whose request is
    the recorded approval."""
    prod = is_production(app.deployment)
    if prod and (user is None or user.role != UserRole.admin):
        raise HostingError("This is a production stage. Only an admin can approve a DAST scan of it")
    if not codecheck.dast_url(app):
        raise HostingError("The app has no domain to scan")
    if app.active_slot is None:
        raise HostingError("The app hasn't been deployed yet")
    if _active_run(db, app):
        raise HostingError("Another deploy or action is running for this app")
    run = Run(deployment_id=app.deployment_id, kind=RunKind.app_action, requested_by_id=user.id if user else None,
              status=RunStatus.approved, approved_by_id=user.id if user else None, approved_at=utcnow(),
              params={"app_id": str(app.id), "action": "dast", "url": codecheck.dast_url(app),
                      "trigger": "user" if user else "auto"})
    _steps(run, [("action", ACTION_LABELS["dast"])])
    db.add(run)
    db.commit()  # the worker must find the run
    enqueue(db, run)
    return run


def enqueue(db: Session, run: Run) -> None:
    from app.workers import tasks  # noqa: PLC0415

    try:
        run.celery_task_id = tasks.enqueue_hosting(run.id)
    except Exception as exc:  # noqa: BLE001
        run.status, run.error_summary, run.finished_at = RunStatus.failed, "The job queue isn't reachable", utcnow()
        db.commit()
        raise QueueUnavailable("The job queue isn't reachable. Try again in a minute") from exc
    db.commit()


# --------------------------------------------------------------------------- previews and webhooks (18D)

_SLUG = re.compile(r"[^a-z0-9-]+")


def preview_key_for(kind: str, ref: str) -> str:
    """pr-12, or br-<branch slug> (max 20 characters)."""
    if kind == "pr":
        return f"pr-{int(ref)}"
    slug = _SLUG.sub("-", ref.lower()).strip("-")[:17].strip("-") or "branch"
    return f"br-{slug}"


def ensure_preview(db: Session, parent: HostingApp, key: str, branch: str, user: User | None) -> HostingApp:
    if not parent.previews_enabled or not parent.preview_domain:
        raise HostingError("Previews aren't turned on for this app")
    if is_production(parent.deployment):
        raise HostingError("Previews run on non-production stages only. Turn them on for the app's Staging copy")
    existing = db.scalar(select(HostingApp).where(HostingApp.parent_app_id == parent.id, HostingApp.preview_key == key,
                                                  HostingApp.status != "removed"))
    if existing:
        existing.branch = branch
        return existing
    name = f"{parent.name[: 39 - len(key) - 1]}-{key}".strip("-")[:40]
    domain = f"{key}-{parent.name}"[:63].strip("-") + f".{parent.preview_domain}"
    preview = HostingApp(client_id=parent.client_id, deployment_id=parent.deployment_id, server_id=parent.server_id,
                         parent_app_id=parent.id, preview_key=key, name=name, repo_url=parent.repo_url, branch=branch,
                         platform=parent.platform, root_dir=parent.root_dir, install_command=parent.install_command,
                         build_command=parent.build_command, start_command=parent.start_command,
                         output_dir=parent.output_dir, runtime_version=parent.runtime_version,
                         container_port=parent.container_port, host_port=allocate_port(db, parent.server_id),
                         domains=[domain], cpu_limit=min(parent.cpu_limit, 1.0), memory_mb=min(parent.memory_mb, 512),
                         health_path=parent.health_path, env_meta=[], status="new", auto_deploy=True,
                         code_checks=parent.code_checks, dast_enabled=parent.dast_enabled,
                         created_by_id=user.id if user else None)
    db.add(preview)
    db.flush()
    return preview


def verify_github(secret: str, body: bytes, signature: str | None) -> bool:
    if not signature or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_gitlab(secret: str, token: str | None) -> bool:
    return bool(token) and hmac.compare_digest(secret, token)


def webhook_value(db: Session, app: HostingApp) -> str | None:
    s = _secret(db, app.client_id, f"app_webhook:{app.id}")
    return secrets.read(db, s, purpose=f"webhook for app {app.name}") if s else None


def parse_event(provider: str, event: str, payload: dict) -> dict | None:
    """Normalise a GitHub/GitLab event to {type: push|pr_open|pr_close, branch, number}. None = ignored."""
    if provider == "github":
        if event == "push":
            ref = str(payload.get("ref", ""))
            if not ref.startswith("refs/heads/") or payload.get("deleted"):
                return None
            return {"type": "push", "branch": ref[len("refs/heads/"):], "commit": payload.get("after")}
        if event == "pull_request":
            pr = payload.get("pull_request") or {}
            num, branch = payload.get("number") or pr.get("number"), (pr.get("head") or {}).get("ref")
            act = payload.get("action")
            if act in ("opened", "reopened", "synchronize") and num and branch:
                return {"type": "pr_open", "branch": branch, "number": int(num)}
            if act == "closed" and num:
                return {"type": "pr_close", "number": int(num)}
        return None
    if provider == "gitlab":
        kind = payload.get("object_kind")
        if kind == "push":
            ref = str(payload.get("ref", ""))
            if not ref.startswith("refs/heads/") or payload.get("after", "").strip("0") == "":
                return None
            return {"type": "push", "branch": ref[len("refs/heads/"):], "commit": payload.get("after")}
        if kind == "merge_request":
            attrs = payload.get("object_attributes") or {}
            num, branch, act = attrs.get("iid"), attrs.get("source_branch"), attrs.get("action")
            if act in ("open", "reopen", "update") and num and branch:
                return {"type": "pr_open", "branch": branch, "number": int(num)}
            if act in ("close", "merge") and num:
                return {"type": "pr_close", "number": int(num)}
    return None


def handle_event(db: Session, app: HostingApp, ev: dict) -> dict:
    """What a verified webhook does. Returns {"result": ..., "run_id": ...} (runs still need enqueueing)."""
    if ev["type"] == "push":
        if ev["branch"] != app.branch:
            return {"result": "ignored: not the app's branch"}
        if not app.auto_deploy:
            return {"result": "ignored: auto-deploy is off"}
        run = create_deploy(db, app, None, trigger="webhook")
        return {"result": "awaiting approval" if run.status == RunStatus.awaiting_approval else "deploying", "run_id": str(run.id)}
    if not app.previews_enabled:
        return {"result": "ignored: previews are off"}
    key = preview_key_for("pr", str(ev["number"]))
    if ev["type"] == "pr_open":
        preview = ensure_preview(db, app, key, ev["branch"], None)
        run = create_deploy(db, preview, None, trigger="webhook")
        return {"result": "preview deploying", "run_id": str(run.id), "preview": preview.domains[0]}
    preview = db.scalar(select(HostingApp).where(HostingApp.parent_app_id == app.id, HostingApp.preview_key == key,
                                                 HostingApp.status != "removed"))
    if preview is None:
        return {"result": "ignored: no preview"}
    if preview.active_slot is None and not preview.releases:
        preview.status = "removed"
        return {"result": "preview removed"}
    run = Run(deployment_id=preview.deployment_id, kind=RunKind.app_action, status=RunStatus.approved, approved_at=utcnow(),
              params={"app_id": str(preview.id), "action": "remove", "trigger": "webhook", "remove_data": True})
    _steps(run, [("action", ACTION_LABELS["remove"])])
    db.add(run)
    db.flush()
    return {"result": "removing preview", "run_id": str(run.id)}


# --------------------------------------------------------------------------- monitoring (18D)


def ingest_facts(db: Session, server: Server, facts: dict) -> int:
    """Store the hosting server's app facts. Returns the number of apps updated."""
    from datetime import datetime  # noqa: PLC0415

    try:
        collected = datetime.fromisoformat(str(facts.get("collected_at")))
    except ValueError:
        collected = utcnow()
    if collected.tzinfo is None:
        collected = collected.replace(tzinfo=utcnow().tzinfo)
    apps = {a.name: a for a in live_apps(db, server_id=server.id)}
    n = 0
    for row in (facts.get("apps") or [])[:500]:
        if not isinstance(row, dict) or row.get("name") not in apps:
            continue
        app = apps[row["name"]]
        state = db.scalar(select(HostingAppState).where(HostingAppState.app_id == app.id))
        if state is None:
            state = HostingAppState(app_id=app.id, collected_at=collected)
            db.add(state)

        def num(v, cast=float):
            try:
                return cast(v) if v is not None else None
            except (TypeError, ValueError):
                return None

        state.collected_at = collected
        state.running = bool(row.get("running"))
        state.healthy = None if row.get("healthy") is None else bool(row.get("healthy"))
        state.http_status = num(row.get("http_status"), int)
        state.cpu_pct, state.mem_mb = num(row.get("cpu_pct")), num(row.get("mem_mb"))
        state.restarts = num(row.get("restarts"), int)
        state.detail = (str(row.get("detail"))[:500] if row.get("detail") else None)
        n += 1
    return n


def state_out(state: HostingAppState | None) -> dict | None:
    if state is None:
        return None
    return {"collected_at": state.collected_at, "running": state.running, "healthy": state.healthy,
            "http_status": state.http_status, "cpu_pct": state.cpu_pct, "mem_mb": state.mem_mb,
            "restarts": state.restarts, "detail": state.detail}


def setups(db: Session) -> list[Deployment]:
    return list(db.scalars(select(Deployment).where(Deployment.kind == KIND).order_by(Deployment.created_at.desc())))


def counts(db: Session, dep_id) -> dict:
    total = db.scalar(select(func.count()).select_from(HostingApp).where(HostingApp.deployment_id == dep_id,
                                                                        HostingApp.status != "removed",
                                                                        HostingApp.parent_app_id.is_(None))) or 0
    return {"apps": total}


def ready_status(dep: Deployment) -> bool:
    return dep.status == DeploymentStatus.succeeded
