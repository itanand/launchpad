import uuid

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deployments import get_deployment_or_404
from app.core.deps import CurrentUser, DbSession
from app.models import Deployment, Run, RunKind, RunStatus, User
from app.schemas.run import RunOut, RunStepOut, RunSummary
from app.services import audit, ssh_keys
from app.services.audit import AuditAction
from app.workers import tasks

router = APIRouter(tags=["runs"])

_ACTIVE = (RunStatus.pending, RunStatus.running)


def _summary(db, run: Run) -> dict:
    requester = db.get(User, run.requested_by_id) if run.requested_by_id else None
    dep = run.deployment
    return dict(
        id=run.id,
        deployment_id=run.deployment_id,
        kind=run.kind,
        status=run.status,
        requested_by_name=requester.full_name if requester else None,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        error_summary=run.error_summary,
        summary=(run.result or {}).get("summary"),
        site_name=dep.site_name,
        client_name=dep.client.name,
    )


def _out(db, run: Run) -> RunOut:
    return RunOut(**_summary(db, run), result=run.result, steps=[RunStepOut.model_validate(s) for s in run.steps])


@router.post("/deployments/{deployment_id}/preflight", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def start_preflight(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    dep = get_deployment_or_404(db, deployment_id)
    if not dep.servers:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This deployment has no servers")
    if ssh_keys.private_key_secret(db, dep.client_id) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Generate the client's SSH key and add it to the servers first")
    active = db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.preflight, Run.status.in_(_ACTIVE)))
    if active:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A preflight is already running for this deployment")

    # Preflight is read-only (fact gathering), so it comes before the approval gate.
    run = Run(deployment_id=dep.id, kind=RunKind.preflight, status=RunStatus.pending, requested_by_id=user.id)
    db.add(run)
    db.flush()
    audit.record(
        db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
        details={"kind": "preflight", "deployment": str(dep.id), "site_name": dep.site_name}, request=request,
    )
    db.commit()

    try:
        run.celery_task_id = tasks.enqueue_preflight(run.id)
    except Exception:  # noqa: BLE001 — broker down
        run.status = RunStatus.failed
        run.error_summary = "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=run.error_summary) from None
    db.commit()
    db.refresh(run)
    return _out(db, run)


@router.get("/deployments/{deployment_id}/runs", response_model=list[RunSummary])
def deployment_runs(deployment_id: uuid.UUID, _: CurrentUser, db: DbSession):
    dep = get_deployment_or_404(db, deployment_id)
    runs = db.scalars(select(Run).where(Run.deployment_id == dep.id).order_by(Run.created_at.desc()).limit(50)).all()
    return [RunSummary(**_summary(db, r)) for r in runs]


@router.get("/runs", response_model=list[RunSummary])
def list_runs(_: CurrentUser, db: DbSession):
    runs = db.scalars(
        select(Run)
        .options(selectinload(Run.deployment).selectinload(Deployment.client))
        .order_by(Run.created_at.desc())
        .limit(100)
    ).all()
    return [RunSummary(**_summary(db, r)) for r in runs]


@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: uuid.UUID, _: CurrentUser, db: DbSession):
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    return _out(db, run)
