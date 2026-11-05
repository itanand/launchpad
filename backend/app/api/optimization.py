import uuid

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.api.clients import get_client_or_404
from app.api.deployments import get_deployment_or_404
from app.core.deps import CurrentUser, DbSession
from app.models import Run, RunKind, RunStatus, Server
from app.services import audit, optimize, ssh_keys
from app.services.audit import AuditAction
from app.services.pricing.providers import FETCHERS
from app.workers import tasks

router = APIRouter(tags=["optimization"])


class Hosting(BaseModel):
    provider: str | None = None
    region: str | None = Field(default=None, max_length=64)
    instance_type: str | None = Field(default=None, max_length=64)
    monthly_cost_usd: float | None = Field(default=None, ge=0, le=1_000_000)

    @field_validator("provider")
    @classmethod
    def _provider(cls, v):
        if v and v not in FETCHERS and v != "other":
            raise ValueError(f"provider must be one of: {', '.join(FETCHERS)}, other")
        return v or None


@router.patch("/servers/{server_id}/hosting")
def set_hosting(server_id: uuid.UUID, body: Hosting, user: CurrentUser, request: Request, db: DbSession):
    s = db.get(Server, server_id)
    if not s:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Server not found")
    for k, v in body.model_dump().items():
        setattr(s, k, v or None)
    audit.record(db, AuditAction.SERVER_UPDATED, actor=user, target_type="server", target_id=str(s.id),
                 details={"hostname": s.hostname, **body.model_dump()}, request=request)
    db.commit()
    return {"id": str(s.id), **body.model_dump()}


@router.post("/deployments/{deployment_id}/usage", status_code=status.HTTP_202_ACCEPTED)
def start_usage(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Collect usage from the servers. Read-only (sysstat history, node_exporter, df): no approval needed."""
    dep = get_deployment_or_404(db, deployment_id)
    if ssh_keys.private_key_secret(db, dep.client_id) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This client has no SSH key")
    if db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.usage,
                                   Run.status.in_((RunStatus.pending, RunStatus.running)))):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Usage is already being collected for this deployment")
    run = optimize.create_run(db, dep, user)
    audit.record(db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
                 details={"kind": "usage", "deployment": str(dep.id), "site_name": dep.site_name}, request=request)
    db.commit()
    try:
        run.celery_task_id = tasks.enqueue_usage(run.id)
    except Exception:  # noqa: BLE001 — broker down
        run.status, run.error_summary = RunStatus.failed, "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=run.error_summary) from None
    db.commit()
    return {"id": str(run.id), "status": run.status.value}


@router.get("/clients/{client_id}/optimization")
def optimization(client_id: uuid.UUID, _: CurrentUser, db: DbSession):
    client = get_client_or_404(db, client_id)
    return {"client": {"id": str(client.id), "name": client.name, "code": client.code}, **optimize.client_report(db, client.id)}


@router.get("/clients/{client_id}/optimization.md", response_class=PlainTextResponse)
def optimization_md(client_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    client = get_client_or_404(db, client_id)
    audit.record(db, AuditAction.REPORT_DOWNLOADED, actor=user, target_type="client", target_id=str(client.id),
                 details={"report": "optimization", "format": "md"}, request=request)
    db.commit()
    return PlainTextResponse(optimize.to_markdown(optimize.client_report(db, client.id), client.name),
                             media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="optimization-{client.code}.md"'})
