"""App hosting API (Phase 18). See app/services/hosting.py for the rules."""

import json
import socket
import uuid

from fastapi import APIRouter, Header, HTTPException, Request, status
from sqlalchemy import select

from app.api.clients import get_client_or_404
from app.api.projects import _check_stage, stage_environment
from app.api.runs import _out
from app.core.deps import CurrentUser, DbSession
from app.models import Deployment, DeploymentStatus, Run, RunKind, RunStatus, Server, User, UserRole
from app.models.hosting import HostingApp, HostingAppState, HostingRelease
from app.schemas.hosting import ActionIn, AddonIn, AppIn, AppUpdate, DeployIn, EnvIn, HostingSetupIn, PreviewIn
from app.schemas.run import RunOut
from app.services import audit, deploy, hosting, monitoring
from app.services.audit import AuditAction

router = APIRouter(prefix="/hosting", tags=["hosting"])


def _err(exc: Exception, code: int = status.HTTP_409_CONFLICT) -> HTTPException:
    text = str(exc)
    if "Only an admin" in text:
        code = status.HTTP_403_FORBIDDEN
    return HTTPException(code, detail=text)


def _setup(db, setup_id: uuid.UUID) -> Deployment:
    dep = db.get(Deployment, setup_id)
    if dep is None or not hosting.is_hosting(dep):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Hosting setup not found")
    return dep


def _app(db, app_id: uuid.UUID) -> HostingApp:
    app = db.get(HostingApp, app_id)
    if app is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="App not found")
    return app


def _email(db, user_id) -> str | None:
    u = db.get(User, user_id) if user_id else None
    return u.email if u else None


def _server_out(s: Server) -> dict:
    return {"id": str(s.id), "hostname": s.hostname, "public_ip": s.public_ip, "private_ip": s.private_ip,
            "ssh_port": s.ssh_port, "ssh_user": s.ssh_user, "roles": list(s.roles), "environment": s.environment.value,
            "vcpu": s.vcpu, "ram_gb": s.ram_gb, "disk_gb": s.disk_gb, "monthly_cost_usd": s.monthly_cost_usd}


def _state(db, app: HostingApp) -> dict | None:
    return hosting.state_out(db.scalar(select(HostingAppState).where(HostingAppState.app_id == app.id)))


def _app_summary(db, app: HostingApp) -> dict:
    current = db.get(HostingRelease, app.current_release_id) if app.current_release_id else None
    return {
        "id": str(app.id), "name": app.name, "platform": app.platform, "status": app.status,
        "domains": list(app.domains or []), "branch": app.branch, "server_id": str(app.server_id),
        "server": app.server.hostname, "parent_app_id": str(app.parent_app_id) if app.parent_app_id else None,
        "preview_key": app.preview_key,
        "current_release": {"id": str(current.id), "image_tag": current.image_tag, "commit_sha": current.commit_sha,
                            "live_at": current.live_at} if current else None,
        "state": _state(db, app),
    }


def _setup_out(db, dep: Deployment, with_apps: bool = False) -> dict:
    out = {
        "id": str(dep.id), "name": dep.name, "client_id": str(dep.client_id), "client_name": dep.client.name,
        "project_id": str(dep.project_id) if dep.project_id else None, "project_name": dep.project.name if dep.project else None,
        "stage_id": str(dep.stage_id) if dep.stage_id else None, "stage_name": dep.stage.name if dep.stage else None,
        "production": hosting.is_production(dep), "status": dep.status.value, "ready": hosting.server_ready(db, dep),
        "acme_email": dep.ssl_email, "created_at": dep.created_at,
        "servers": [_server_out(s) for s in sorted(dep.servers, key=lambda s: s.hostname)],
        **hosting.counts(db, dep.id),
    }
    if with_apps:
        apps = db.scalars(select(HostingApp).where(HostingApp.deployment_id == dep.id, HostingApp.status != "removed")
                          .order_by(HostingApp.name)).all()
        out["apps"] = [_app_summary(db, a) for a in apps]
    return out


# --------------------------------------------------------------------------- setups (hosting servers)


@router.get("/meta")
def meta(_: CurrentUser):
    return hosting.presets_out()


@router.get("/setups")
def list_setups(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    return [_setup_out(db, d) for d in hosting.setups(db) if client_id is None or d.client_id == client_id]


@router.post("/setups", status_code=status.HTTP_201_CREATED)
def create_setup(body: HostingSetupIn, user: CurrentUser, request: Request, db: DbSession):
    """Register hosting servers for a client/project/stage. Nothing runs on them until Prepare is approved."""
    client = get_client_or_404(db, body.client_id)
    project, stage = _check_stage(db, client.id, body.project_id, body.stage_id)
    if db.scalar(select(Deployment).where(Deployment.client_id == client.id, Deployment.kind == hosting.KIND,
                                          Deployment.name == body.name)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{client.name} already has a hosting setup called {body.name}")
    env = stage_environment(stage)
    dep = Deployment(client_id=client.id, kind=hosting.KIND, project_id=project.id, stage_id=stage.id if stage else None,
                     name=body.name, site_name=body.name, frappe_version="hosting", tier=1, apps=[], ssl_enabled=False,
                     ssl_email=body.acme_email or None, backup_config={}, status=DeploymentStatus.validated,
                     created_by_id=user.id)
    dep.servers = [Server(**{k: v for k, v in s.model_dump(mode="json").items()}, environment=env) for s in body.servers]
    db.add(dep)
    db.flush()
    audit.record(db, AuditAction.HOSTING_SETUP_CREATED, actor=user, target_type="deployment", target_id=str(dep.id),
                 details={"client": client.code, "project": project.name, "stage": stage.name if stage else None,
                          "servers": [s.hostname for s in dep.servers]}, request=request)
    db.commit()
    db.refresh(dep)
    return _setup_out(db, dep, with_apps=True)


@router.get("/setups/{setup_id}")
def get_setup(setup_id: uuid.UUID, _: CurrentUser, db: DbSession):
    return _setup_out(db, _setup(db, setup_id), with_apps=True)


@router.delete("/setups/{setup_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_setup(setup_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Forget a hosting setup. Refused while it has apps (remove them first). Changes nothing on the servers."""
    dep = _setup(db, setup_id)
    if hosting.live_apps(db, deployment_id=dep.id):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Remove the apps on this setup first")
    if hosting.is_production(dep) and user.role != UserRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can delete a production hosting setup")
    audit.record(db, AuditAction.HOSTING_SETUP_DELETED, actor=user, target_type="deployment", target_id=str(dep.id),
                 details={"name": dep.name}, request=request)
    db.delete(dep)
    db.commit()


# --------------------------------------------------------------------------- apps


def _dns(domains: list[str], server: Server) -> list[dict]:
    """Where each domain points now. Caddy can only get a certificate once it points at the server."""
    out = []
    for d in domains:
        try:
            ips = sorted({ai[4][0] for ai in socket.getaddrinfo(d, None, proto=socket.IPPROTO_TCP)})
        except (socket.gaierror, UnicodeError, OSError):
            ips = []
        ok = bool(server.public_ip) and server.public_ip in ips
        out.append({"domain": d, "resolves_to": ips, "ok": ok,
                    "hint": None if ok else f"Add an A record for {d} pointing to {server.public_ip or 'the server'}."})
    return out


def _app_out(db, app: HostingApp) -> dict:
    dep = app.deployment
    url = monitoring.public_url()
    releases = []
    for r in app.releases[:30]:
        releases.append({"id": str(r.id), "kind": r.kind, "status": r.status, "branch": r.branch, "commit_sha": r.commit_sha,
                         "image_tag": r.image_tag, "trigger": r.trigger, "requested_by": _email(db, r.requested_by_id),
                         "run_id": str(r.run_id) if r.run_id else None, "created_at": r.created_at, "live_at": r.live_at,
                         "error": r.error, "current": r.id == app.current_release_id})
    kept = set(hosting.kept_images(app))
    for r in releases:
        r["can_rollback"] = r["image_tag"] in kept and not r["current"] and r["status"] in ("live", "superseded")
    runs = [r for r in db.scalars(select(Run).where(Run.deployment_id == dep.id, Run.kind.in_((RunKind.app_deploy, RunKind.app_action)))
                                  .order_by(Run.created_at.desc()).limit(200))
            if (r.params or {}).get("app_id") == str(app.id)][:20]
    previews = db.scalars(select(HostingApp).where(HostingApp.parent_app_id == app.id, HostingApp.status != "removed")).all()
    return {
        **_app_summary(db, app),
        "setup_id": str(dep.id), "setup_name": dep.name, "client_id": str(app.client_id), "client_name": dep.client.name,
        "stage_name": dep.stage.name if dep.stage else None, "production": hosting.is_production(dep),
        "repo_url": app.repo_url, "root_dir": app.root_dir, "install_command": app.install_command,
        "build_command": app.build_command, "start_command": app.start_command, "output_dir": app.output_dir,
        "runtime_version": app.runtime_version, "container_port": app.container_port, "host_port": app.host_port,
        "active_slot": app.active_slot, "cpu_limit": app.cpu_limit, "memory_mb": app.memory_mb, "health_path": app.health_path,
        "auto_deploy": app.auto_deploy, "previews_enabled": app.previews_enabled, "preview_domain": app.preview_domain,
        "code_checks": app.code_checks, "dast_enabled": app.dast_enabled,
        "resolved": hosting.resolved(app),
        "env": hosting.env_meta(db, app), "env_inherited": bool(app.parent_app_id and not app.env_meta),
        "releases": releases,
        "runs": [{"id": str(r.id), "kind": r.kind.value, "action": (r.params or {}).get("action"), "status": r.status.value,
                  "created_at": r.created_at, "requested_by": _email(db, r.requested_by_id) or ((r.params or {}).get("trigger") == "webhook" and "webhook") or None,
                  "error_summary": r.error_summary} for r in runs],
        "addons": [{"id": str(a.id), "kind": a.kind, "status": a.status,
                    "env": "DATABASE_URL" if a.kind == "postgres" else "REDIS_URL"} for a in app.addons],
        "previews": [_app_summary(db, p) for p in previews],
        "needs_deploy_key": hosting.needs_deploy_key(app.repo_url),
        "deploy_public_key": dep.client.git_deploy_public_key,
        "webhook": {"url": f"{url}/api/hosting/webhooks/{app.id}" if url else None, "configured": hosting.has_webhook(db, app)},
        "keep_images": hosting.keep_count(),
    }


@router.post("/setups/{setup_id}/apps", status_code=status.HTTP_201_CREATED)
def create_app(setup_id: uuid.UUID, body: AppIn, user: CurrentUser, request: Request, db: DbSession):
    dep = _setup(db, setup_id)
    data = body.model_dump()
    problems = hosting.validate_app(db, dep, data)
    if problems:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="; ".join(problems))
    server = db.get(Server, body.server_id)
    try:
        port = hosting.allocate_port(db, server.id)
    except hosting.HostingError as exc:
        raise _err(exc) from None
    app = HostingApp(client_id=dep.client_id, deployment_id=dep.id, server_id=server.id, host_port=port, env_meta=[],
                     status="new", created_by_id=user.id, container_port=0)
    hosting.apply_fields(app, data)
    db.add(app)
    db.flush()
    if hosting.needs_deploy_key(app.repo_url):
        hosting.ensure_deploy_key(db, dep.client, user)
    audit.record(db, AuditAction.HOSTING_APP_CREATED, actor=user, target_type="hosting_app", target_id=str(app.id),
                 details={"name": app.name, "platform": app.platform, "repo": app.repo_url, "branch": app.branch,
                          "domains": app.domains, "server": server.hostname}, request=request)
    db.commit()
    db.refresh(app)
    return {**_app_out(db, app), "dns": _dns(app.domains, server)}


@router.get("/apps/{app_id}")
def get_app(app_id: uuid.UUID, _: CurrentUser, db: DbSession):
    return _app_out(db, _app(db, app_id))


@router.put("/apps/{app_id}")
def update_app(app_id: uuid.UUID, body: AppUpdate, user: CurrentUser, request: Request, db: DbSession):
    """Change settings. They take effect at the next deploy."""
    app = _app(db, app_id)
    if app.status == "removed":
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This app was removed")
    if hosting.is_production(app.deployment) and user.role != UserRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="This is a production stage. Only an admin can change app settings")
    data = body.model_dump()
    if data["name"] != app.name and (app.active_slot is not None or app.releases):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="An app can't be renamed after its first deploy")
    if data.get("server_id") not in (None, app.server_id):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="An app can't move to another server. Create it there instead")
    data["server_id"] = app.server_id
    problems = [p for p in hosting.validate_app(db, app.deployment, data, app)]
    if problems:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="; ".join(problems))
    before = {f: getattr(app, f) for f in ("repo_url", "branch", "platform", "domains", "start_command", "build_command")}
    hosting.apply_fields(app, data)
    if hosting.needs_deploy_key(app.repo_url):
        hosting.ensure_deploy_key(db, app.deployment.client, user)
    audit.record(db, AuditAction.HOSTING_APP_UPDATED, actor=user, target_type="hosting_app", target_id=str(app.id),
                 details={"name": app.name, "before": before}, request=request)
    db.commit()
    db.refresh(app)
    return {**_app_out(db, app), "dns": _dns(app.domains, app.server)}


@router.put("/apps/{app_id}/env")
def set_env(app_id: uuid.UUID, body: EnvIn, user: CurrentUser, request: Request, db: DbSession):
    """Replace the variables. Values are write-only: the answer has names and build-time flags only."""
    app = _app(db, app_id)
    if hosting.is_production(app.deployment) and user.role != UserRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="This is a production stage. Only an admin can change variables")
    try:
        meta = hosting.set_env(db, app, [e.model_dump() for e in body.entries], body.dotenv, user)
    except hosting.HostingError as exc:
        raise _err(exc, status.HTTP_422_UNPROCESSABLE_ENTITY) from None
    audit.record(db, AuditAction.HOSTING_ENV_UPDATED, actor=user, target_type="hosting_app", target_id=str(app.id),
                 details={"name": app.name, "keys": [m["key"] for m in meta]}, request=request)
    db.commit()
    return {"env": meta}


def _start(db, run: Run) -> RunOut:
    if run.status == RunStatus.approved:
        try:
            hosting.enqueue(db, run)
        except hosting.QueueUnavailable as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    db.refresh(run)
    return _out(db, run)


@router.post("/apps/{app_id}/deploy", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def deploy_app(app_id: uuid.UUID, body: DeployIn, user: CurrentUser, request: Request, db: DbSession):
    app = _app(db, app_id)
    try:
        run = hosting.create_deploy(db, app, user, branch=body.branch)
    except hosting.HostingError as exc:
        raise _err(exc) from None
    audit.record(db, AuditAction.HOSTING_DEPLOY_REQUESTED, actor=user, target_type="run", target_id=str(run.id),
                 details={"app": app.name, "branch": run.params["branch"], "waits_for_approval": run.status == RunStatus.awaiting_approval},
                 request=request)
    db.commit()
    return _start(db, run)


@router.post("/apps/{app_id}/rollback/{release_id}", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def rollback(app_id: uuid.UUID, release_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    app = _app(db, app_id)
    target = db.get(HostingRelease, release_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Release not found")
    try:
        run = hosting.create_deploy(db, app, user, rollback_to=target)
    except hosting.HostingError as exc:
        raise _err(exc) from None
    audit.record(db, AuditAction.HOSTING_DEPLOY_REQUESTED, actor=user, target_type="run", target_id=str(run.id),
                 details={"app": app.name, "rollback_to": target.image_tag}, request=request)
    db.commit()
    return _start(db, run)


def _app_run(db, run_id: uuid.UUID) -> Run:
    run = db.get(Run, run_id)
    if run is None or run.kind not in (RunKind.app_deploy, RunKind.app_action):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    return run


@router.post("/runs/{run_id}/approve", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def approve(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    run = _app_run(db, run_id)
    try:
        hosting.approve(db, run, user)
    except hosting.HostingError as exc:
        raise _err(exc) from None
    audit.record(db, AuditAction.HOSTING_DEPLOY_APPROVED, actor=user, target_type="run", target_id=str(run.id),
                 details={"app_id": run.params.get("app_id")}, request=request)
    db.commit()
    return _start(db, run)


@router.post("/runs/{run_id}/cancel", response_model=RunOut)
def cancel(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    run = _app_run(db, run_id)
    try:
        hosting.cancel(db, run, user)
    except hosting.HostingError as exc:
        raise _err(exc) from None
    audit.record(db, AuditAction.HOSTING_DEPLOY_CANCELLED, actor=user, target_type="run", target_id=str(run.id),
                 details={"app_id": run.params.get("app_id")}, request=request)
    db.commit()
    db.refresh(run)
    return _out(db, run)


@router.post("/apps/{app_id}/actions", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def action(app_id: uuid.UUID, body: ActionIn, user: CurrentUser, request: Request, db: DbSession):
    app = _app(db, app_id)
    if body.action == "remove" and body.confirm != app.name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Type the app's name ({app.name}) to confirm")
    if body.action == "remove" and db.scalar(select(HostingApp.id).where(HostingApp.parent_app_id == app.id,
                                                                         HostingApp.status != "removed").limit(1)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Remove the app's previews first")
    try:
        run = hosting.create_action(db, app, user, body.action, lines=body.lines, remove_data=body.remove_data)
    except hosting.HostingError as exc:
        raise _err(exc) from None
    audit.record(db, AuditAction.HOSTING_ACTION, actor=user, target_type="run", target_id=str(run.id),
                 details={"app": app.name, "action": body.action, "remove_data": body.remove_data}, request=request)
    db.commit()
    return _start(db, run)


@router.post("/apps/{app_id}/addons", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def add_addon(app_id: uuid.UUID, body: AddonIn, user: CurrentUser, request: Request, db: DbSession):
    app = _app(db, app_id)
    try:
        run = hosting.add_addon(db, app, body.kind, user)
    except hosting.HostingError as exc:
        raise _err(exc) from None
    audit.record(db, AuditAction.HOSTING_ACTION, actor=user, target_type="run", target_id=str(run.id),
                 details={"app": app.name, "action": "addon", "kind": body.kind}, request=request)
    db.commit()
    return _start(db, run)


@router.post("/apps/{app_id}/previews", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def preview_branch(app_id: uuid.UUID, body: PreviewIn, user: CurrentUser, request: Request, db: DbSession):
    """Deploy a branch as a preview on <br-branch>-<app>.<preview domain>."""
    app = _app(db, app_id)
    try:
        preview = hosting.ensure_preview(db, app, hosting.preview_key_for("br", body.branch), body.branch, user)
        run = hosting.create_deploy(db, preview, user)
    except hosting.HostingError as exc:
        raise _err(exc) from None
    audit.record(db, AuditAction.HOSTING_DEPLOY_REQUESTED, actor=user, target_type="run", target_id=str(run.id),
                 details={"app": app.name, "preview": preview.name, "branch": body.branch}, request=request)
    db.commit()
    return _start(db, run)


@router.post("/apps/{app_id}/webhook")
def create_webhook(app_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession, rotate: bool = False):
    """Create (or rotate) the app's webhook secret. The secret is shown only in this answer."""
    app = _app(db, app_id)
    if not monitoring.public_url():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Set LAUNCHPAD_PUBLIC_URL first: GitHub/GitLab must reach Launchpad")
    value, created = hosting.webhook_secret(db, app, user, rotate=rotate)
    if not created:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A webhook secret exists. Rotate it to get a new one")
    audit.record(db, AuditAction.HOSTING_WEBHOOK, actor=user, target_type="hosting_app", target_id=str(app.id),
                 details={"name": app.name, "rotated": rotate}, request=request)
    db.commit()
    return {"url": f"{monitoring.public_url()}/api/hosting/webhooks/{app.id}", "secret": value}


@router.post("/clients/{client_id}/deploy-key")
def deploy_key(client_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    client = get_client_or_404(db, client_id)
    public = hosting.ensure_deploy_key(db, client, user)
    audit.record(db, AuditAction.HOSTING_KEY_CREATED, actor=user, target_type="client", target_id=str(client.id),
                 details={"client": client.code}, request=request)
    db.commit()
    return {"public_key": public}


@router.get("/overview")
def overview(_: CurrentUser, db: DbSession):
    """Every live app with its health (monitoring dashboard, 18D)."""
    apps = db.scalars(select(HostingApp).where(HostingApp.status != "removed").order_by(HostingApp.name)).all()
    out = []
    for a in apps:
        s = _app_summary(db, a)
        out.append({**s, "client_name": a.deployment.client.name, "setup_id": str(a.deployment_id),
                    "setup_name": a.deployment.name, "production": hosting.is_production(a.deployment)})
    return out


# --------------------------------------------------------------------------- webhook (GitHub / GitLab, no login)


@router.post("/webhooks/{app_id}")
async def webhook(app_id: uuid.UUID, request: Request, db: DbSession,
                  x_github_event: str | None = Header(default=None), x_hub_signature_256: str | None = Header(default=None),
                  x_gitlab_token: str | None = Header(default=None), x_gitlab_event: str | None = Header(default=None)):
    """Push -> deploy (if auto-deploy is on); pull/merge request -> preview. Verified with the app's secret.
    Production deploys started here still wait for an admin's approval."""
    body = await request.body()
    app = db.get(HostingApp, app_id)
    secret = hosting.webhook_value(db, app) if app is not None and app.status != "removed" else None
    if secret is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Unknown webhook")
    if x_github_event:
        provider, event, ok = "github", x_github_event, hosting.verify_github(secret, body, x_hub_signature_256)
    elif x_gitlab_event:
        provider, event, ok = "gitlab", x_gitlab_event, hosting.verify_gitlab(secret, x_gitlab_token)
    else:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Not a GitHub or GitLab webhook")
    if not ok:
        db.commit()  # keep the secret-access audit entry
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Bad signature")
    if provider == "github" and event == "ping":
        db.commit()
        return {"result": "pong"}
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Body isn't JSON") from None
    ev = hosting.parse_event(provider, event, payload if isinstance(payload, dict) else {})
    if ev is None:
        db.commit()
        return {"result": "ignored"}
    try:
        out = hosting.handle_event(db, app, ev)
    except hosting.HostingError as exc:
        db.rollback()
        return {"result": f"not deployed: {exc}"}
    audit.record(db, AuditAction.HOSTING_WEBHOOK, actor_email=f"webhook:{provider}", target_type="hosting_app",
                 target_id=str(app.id), details={"event": ev, **out}, request=request)
    db.commit()
    if out.get("run_id"):
        run = db.get(Run, uuid.UUID(out["run_id"]))
        if run is not None and run.status == RunStatus.approved:
            try:
                hosting.enqueue(db, run)
            except hosting.QueueUnavailable:
                out["result"] = "queue unavailable"
    return out
