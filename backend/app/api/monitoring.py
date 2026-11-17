import uuid

from fastapi import APIRouter, Body, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.deps import CurrentUser, DbSession
from app.models import Deployment, Server
from app.models.monitoring import MonitoringAgent
from app.services import monitoring

router = APIRouter(tags=["monitoring"])


# --------------------------------------------------------------------------- agent endpoint (agent token only)


@router.post("/agent/report")
def agent_report(request: Request, db: DbSession, body: dict = Body(...), authorization: str | None = Header(default=None)):
    """Called by the agent on each server. Accepts only agent tokens (`lpa_...`), never user sessions."""
    agent = monitoring.authenticate(db, authorization)
    if agent is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Unknown or revoked agent token")
    try:
        result = monitoring.ingest(db, agent, body, ip=request.client.host if request.client else None)
    except monitoring.AgentError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    db.commit()
    return {**result, "server_time": monitoring.utcnow()}


# --------------------------------------------------------------------------- engineer endpoints


def _server(db, server_id: uuid.UUID) -> Server:
    s = db.get(Server, server_id)
    if not s:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Server not found")
    return s


def _agent_out(db, s: Server, agent: MonitoringAgent | None) -> dict:
    cfg = monitoring.config(db, s.deployment.client_id)
    return {
        "server_id": str(s.id), "hostname": s.hostname, "roles": list(s.roles), "environment": s.environment.value,
        "deployment_id": str(s.deployment_id), "site_name": s.deployment.site_name,
        "client_id": str(s.deployment.client_id), "client_name": s.deployment.client.name,
        "agent": None if agent is None else {
            "status": agent.status, "token_prefix": agent.token_prefix, "agent_version": agent.agent_version,
            "reported_hostname": agent.reported_hostname, "last_ip": agent.last_ip, "last_error": agent.last_error,
            "last_heartbeat_at": agent.last_heartbeat_at, "last_collection_at": agent.last_collection_at,
            "created_at": agent.created_at, "rotated_at": agent.rotated_at, "revoked_at": agent.revoked_at,
        },
        "health": monitoring.status(agent, cfg["interval_seconds"]),
        "config": cfg,
        "latest": monitoring.sample_out(monitoring.latest_sample(db, s.id)) if agent else None,
    }


@router.get("/monitoring/overview")
def overview(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    """Central dashboard: infrastructure totals, server/site/backup/worker health and active incidents."""
    from app.services import overview as svc  # noqa: PLC0415

    return svc.build(db, client_id)


@router.get("/monitoring/agents")
def list_agents(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    """Every server with its agent state, latest sample and effective monitoring configuration."""
    q = select(Server).join(Deployment).options(selectinload(Server.deployment).selectinload(Deployment.client))
    if client_id:
        q = q.where(Deployment.client_id == client_id)
    servers = db.scalars(q.order_by(Server.hostname)).all()
    agents = {a.server_id: a for a in db.scalars(select(MonitoringAgent))}
    return {"public_url": monitoring.public_url(), "servers": [_agent_out(db, s, agents.get(s.id)) for s in servers]}


@router.get("/servers/{server_id}/agent")
def get_agent(server_id: uuid.UUID, _: CurrentUser, db: DbSession):
    s = _server(db, server_id)
    return _agent_out(db, s, monitoring.agent_for(db, s.id))


@router.post("/servers/{server_id}/agent", status_code=status.HTTP_201_CREATED)
def register_agent(server_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Register (or re-register a revoked) agent. The token is never shown; Ansible installs it."""
    s = _server(db, server_id)
    agent = monitoring.register(db, s, user, request)
    db.commit()
    return _agent_out(db, s, agent)


def _existing(db, s: Server) -> MonitoringAgent:
    agent = monitoring.agent_for(db, s.id)
    if agent is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No agent registered for this server")
    return agent


@router.post("/servers/{server_id}/agent/rotate")
def rotate_agent(server_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """New token; the old one stops working now. Run a monitoring plan + approval to install it."""
    s = _server(db, server_id)
    try:
        agent = monitoring.rotate(db, _existing(db, s), user, request)
    except monitoring.AgentError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from None
    db.commit()
    return _agent_out(db, s, agent)


@router.post("/servers/{server_id}/agent/revoke")
def revoke_agent(server_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    s = _server(db, server_id)
    agent = monitoring.revoke(db, _existing(db, s), user, request)
    db.commit()
    return _agent_out(db, s, agent)


@router.get("/servers/{server_id}/metrics")
def server_metrics(server_id: uuid.UUID, _: CurrentUser, db: DbSession, range: str = "1h"):  # noqa: A002
    s = _server(db, server_id)
    try:
        return {"server_id": str(s.id), "hostname": s.hostname, "range": range, **monitoring.history(db, s.id, range)}
    except monitoring.AgentError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None


# --------------------------------------------------------------------------- Frappe-specific monitoring


@router.get("/monitoring/frappe")
def frappe_overview(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    """Per deployment: discovered sites with versions and health, plus the bench (workers, queues, jobs)."""
    from app.models.frappe_monitoring import FrappeBench, FrappeSite  # noqa: PLC0415
    from app.services import frappe_monitoring as fm  # noqa: PLC0415

    q = select(Deployment).options(selectinload(Deployment.client))
    if client_id:
        q = q.where(Deployment.client_id == client_id)
    out = []
    for dep in db.scalars(q.order_by(Deployment.site_name)):
        sites = db.scalars(select(FrappeSite).where(FrappeSite.deployment_id == dep.id).order_by(FrappeSite.site_name)).all()
        benches = db.scalars(select(FrappeBench).where(FrappeBench.deployment_id == dep.id)).all()
        if not sites and not benches:
            continue
        interval = fm.interval(db, dep.client_id)
        bench = fm.latest_bench(benches)
        out.append({
            "deployment_id": str(dep.id), "site_name": dep.site_name, "client_name": dep.client.name,
            "probe_interval_seconds": interval,
            "bench": fm.bench_out(bench) if bench else None,
            "bench_checks": fm.bench_checks(bench, interval),
            "sites": [fm.site_out(s, bench, interval) for s in sites],
        })
    return {"deployments": out}


@router.get("/servers/{server_id}/frappe")
def server_frappe(server_id: uuid.UUID, _: CurrentUser, db: DbSession):
    """The bench probed on this server: sites, workers, queues, failed/long jobs, errors, version history."""
    from app.models.frappe_monitoring import FrappeBench, FrappeSample, FrappeSite, FrappeVersionEvent  # noqa: PLC0415
    from app.services import frappe_monitoring as fm  # noqa: PLC0415

    s = _server(db, server_id)
    bench = db.scalar(select(FrappeBench).where(FrappeBench.server_id == s.id))
    interval = fm.interval(db, s.deployment.client_id)
    sites = db.scalars(select(FrappeSite).where(FrappeSite.server_id == s.id).order_by(FrappeSite.site_name)).all()
    since = monitoring.utcnow() - monitoring.timedelta(hours=24)
    samples = db.scalars(select(FrappeSample).where(FrappeSample.server_id == s.id, FrappeSample.collected_at >= since)
                         .order_by(FrappeSample.collected_at)).all()
    events = db.scalars(select(FrappeVersionEvent).where(FrappeVersionEvent.site_id.in_([x.id for x in sites]))
                        .order_by(FrappeVersionEvent.at.desc()).limit(50)).all() if sites else []
    names = {x.id: x.site_name for x in sites}
    return {
        "server_id": str(s.id), "hostname": s.hostname, "probe_interval_seconds": interval,
        "bench": fm.bench_out(bench) if bench else None, "bench_checks": fm.bench_checks(bench, interval),
        "sites": [fm.site_out(x, bench, interval) for x in sites],
        "history": [{"collected_at": x.collected_at, "queued": x.queued, "running": x.running, "failed": x.failed,
                     "workers": x.workers, "busy_workers": x.busy_workers, "long_running": x.long_running,
                     "errors_last_hour": x.errors_last_hour} for x in samples],
        "version_events": [{"site": names.get(e.site_id), "app": e.app, "old_version": e.old_version,
                            "new_version": e.new_version, "note": e.note, "at": e.at} for e in events],
    }
