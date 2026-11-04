import json
import time
import uuid

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deployments import get_deployment_or_404
from app.core.deps import CurrentUser, DbSession
from app.db import SessionLocal
from app.models import Deployment, Run, RunKind, RunStatus, User
from app.schemas.run import RunOut, RunStepOut, RunSummary
from app.services import audit, deploy, ssh_keys
from app.services.audit import AuditAction
from app.workers import tasks

router = APIRouter(tags=["runs"])

_ACTIVE = (RunStatus.pending, RunStatus.running)


def _summary(db, run: Run) -> dict:
    requester = db.get(User, run.requested_by_id) if run.requested_by_id else None
    dep = run.deployment
    approver = db.get(User, run.approved_by_id) if run.approved_by_id else None
    return dict(
        id=run.id,
        deployment_id=run.deployment_id,
        kind=run.kind,
        status=run.status,
        requested_by_name=requester.full_name if requester else None,
        approved_by_name=approver.full_name if approver else None,
        approved_at=run.approved_at,
        plan_run_id=run.plan_run_id,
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


def _enqueue(db, run: Run) -> None:
    try:
        run.celery_task_id = tasks.enqueue_deploy(run.id)
    except Exception:  # noqa: BLE001 — broker down
        run.status = RunStatus.failed
        run.error_summary = "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=run.error_summary) from None
    db.commit()


@router.post("/deployments/{deployment_id}/plan", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def start_plan(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Dry run (ansible --check --diff). Changes nothing; its result is what gets approved."""
    dep = get_deployment_or_404(db, deployment_id)
    if dep.status not in deploy.PLANNABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Run preflight first. A plan needs a passed preflight")
    if not deploy.playbook_path(dep.tier):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"Tier {dep.tier} installs arrive in Phase 6")
    if db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.status.in_(deploy.ACTIVE), Run.kind != RunKind.preflight)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A plan or install is already running for this deployment")
    deploy.ensure_credentials(db, dep, user)
    run = deploy.create_run(db, dep, RunKind.plan, user, status=RunStatus.pending)
    audit.record(
        db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
        details={"kind": "plan", "deployment": str(dep.id), "site_name": dep.site_name}, request=request,
    )
    db.commit()
    _enqueue(db, run)
    db.refresh(run)
    return _out(db, run)


@router.post("/runs/{run_id}/approve", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def approve_plan(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """The approval gate: records who approved which plan and when, then starts the install."""
    plan = db.get(Run, run_id)
    if not plan:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    try:
        run = deploy.approve(db, plan, user)
    except deploy.ApprovalError as exc:
        code = status.HTTP_403_FORBIDDEN if "admin" in str(exc) else status.HTTP_409_CONFLICT
        raise HTTPException(code, detail=str(exc)) from None
    audit.record(
        db, AuditAction.RUN_APPROVED, actor=user, target_type="run", target_id=str(run.id),
        details={"plan": str(plan.id), "deployment": str(plan.deployment_id), "site_name": plan.deployment.site_name,
                 "production": deploy.requires_admin(plan.deployment)},
        request=request,
    )
    audit.record(
        db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
        details={"kind": "execute", "deployment": str(plan.deployment_id)}, request=request,
    )
    db.commit()
    _enqueue(db, run)
    db.refresh(run)
    return _out(db, run)


def _sse(event: str, data: dict) -> str:
    return "event: " + event + "\n" + "data: " + json.dumps(data, default=str) + "\n\n"


def run_events(run_id: uuid.UUID, poll: float = 1.0, max_seconds: float = 3 * 3600):
    """Yield SSE frames: masked log text per step as it grows, plus step/status updates."""
    sent: dict[int, int] = {}
    last_state = None
    started = time.monotonic()
    idle = 0.0
    while time.monotonic() - started < max_seconds:
        with SessionLocal() as db:
            run = db.get(Run, run_id)
            if run is None:
                yield _sse("error", {"detail": "Run not found"})
                return
            for step in run.steps:
                log = step.log or ""
                n = sent.get(step.position, 0)
                if len(log) > n:
                    yield _sse("log", {"position": step.position, "text": log[n:]})
                    sent[step.position] = len(log)
                    idle = 0.0
            state = {
                "status": run.status.value,
                "error_summary": run.error_summary,
                "steps": [{"position": s.position, "status": s.status.value, "error_message": s.error_message} for s in run.steps],
            }
            if state != last_state:
                yield _sse("state", state)
                last_state = state
            active = run.status in deploy.ACTIVE
        if not active:
            yield _sse("end", {"status": state["status"]})
            return
        time.sleep(poll)
        idle += poll
        if idle >= 15:
            yield ": keep-alive\n\n"
            idle = 0.0


@router.get("/runs/{run_id}/stream")
def stream_run(run_id: uuid.UUID, _: CurrentUser):
    return StreamingResponse(
        run_events(run_id), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
