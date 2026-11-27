import json
import time
import uuid

from fastapi import APIRouter, Body, HTTPException, Request, status
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deployments import get_deployment_or_404
from app.core.deps import CurrentUser, DbSession
from app.db import SessionLocal
from app.models import Deployment, Run, RunKind, RunStatus, User
from app.schemas.run import RunOut, RunStepOut, RunSummary
from app.services import audit, deploy, existing, hosting, maintenance, restore_test, ssh_keys, verify
from app.services import codecheck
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
        resumed_from_run_id=run.resumed_from_run_id,
        start_at_step=run.start_at_step,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        error_summary=run.error_summary,
        summary=(run.result or {}).get("summary"),
        site_name=dep.site_name,
        client_name=dep.client.name,
    )


def _out(db, run: Run) -> RunOut:
    return RunOut(**_summary(db, run), result=run.result, params=run.params,
                  steps=[RunStepOut.model_validate(s) for s in run.steps])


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
    eta = maintenance.eta_of(run)
    try:
        run.celery_task_id = tasks.enqueue_deploy(run.id) if eta is None else tasks.enqueue_deploy(run.id, eta=eta)
    except Exception:  # noqa: BLE001 — broker down
        run.status = RunStatus.failed
        run.error_summary = "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=run.error_summary) from None
    db.commit()


@router.post("/deployments/{deployment_id}/plan", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def start_plan(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession, scope: str | None = None):
    """Dry run (ansible --check --diff). Changes nothing; its result is what gets approved.

    scope=monitoring plans only the monitoring step (install/update the agent on installed servers)."""
    dep = get_deployment_or_404(db, deployment_id)
    if dep.status not in deploy.PLANNABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Run preflight first. A plan needs a passed preflight")
    if not deploy.playbook_path(dep.tier, dep.kind):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"Tier {dep.tier} isn't supported")
    if existing.is_existing(dep) or hosting.is_hosting(dep):
        scope = None  # an existing setup's plan is always the agent-only playbook; a hosting server's is whole
    if db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.status.in_(deploy.ACTIVE), Run.kind.in_(deploy.EXCLUSIVE_KINDS))):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A plan, install or restore test is already running for this deployment")
    try:
        start = deploy.scope_start(scope)
    except deploy.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    deploy.ensure_credentials(db, dep, user)
    run = deploy.create_run(db, dep, RunKind.plan, user, status=RunStatus.pending, start_at_step=start)
    deploy.skip_before(run, start, f"Not part of this plan's scope ({scope}).")
    audit.record(
        db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
        details={"kind": "plan", "deployment": str(dep.id), "site_name": dep.site_name, "scope": scope or "full"}, request=request,
    )
    if not (existing.is_existing(dep) or hosting.is_hosting(dep)):
        # Phase 20D: check the custom apps' code on the worker while the plan runs (never blocks the install).
        codecheck.queue_custom_apps(db, dep, dep.apps, user, run.id, request)
    db.commit()
    _enqueue(db, run)
    db.refresh(run)
    return _out(db, run)


@router.post("/runs/{run_id}/approve", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def approve_plan(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession,
                 override_window: bool = Body(default=False, embed=True)):
    """The approval gate: records who approved which plan and when, then starts the install.

    On production with client maintenance windows, the install waits for the next window unless an admin overrides."""
    plan = db.get(Run, run_id)
    if not plan:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    try:
        window = maintenance.gate(plan.deployment, user, override_window)
        run = deploy.approve(db, plan, user)
    except (deploy.ApprovalError, maintenance.WindowError) as exc:
        code = status.HTTP_403_FORBIDDEN if "admin" in str(exc) else status.HTTP_409_CONFLICT
        raise HTTPException(code, detail=str(exc)) from None
    if window:
        run.params = {**(run.params or {}), **window}
    audit.record(
        db, AuditAction.RUN_APPROVED, actor=user, target_type="run", target_id=str(run.id),
        details={"plan": str(plan.id), "deployment": str(plan.deployment_id), "site_name": plan.deployment.site_name,
                 "production": deploy.requires_admin(plan.deployment), **window},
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


@router.post("/runs/{run_id}/resume", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def resume_run(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession,
               start_at_step: int | None = Body(default=None, embed=True),
               override_window: bool = Body(default=False, embed=True)):
    """Resume a failed install from its failed step (or an earlier one). Recorded as an approval."""
    failed = db.get(Run, run_id)
    if not failed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    try:
        window = maintenance.gate(failed.deployment, user, override_window)
        run = deploy.resume(db, failed, user, start_at_step)
    except (deploy.ApprovalError, maintenance.WindowError) as exc:
        code = status.HTTP_403_FORBIDDEN if "admin" in str(exc) else status.HTTP_409_CONFLICT
        raise HTTPException(code, detail=str(exc)) from None
    if window:
        run.params = {**(run.params or {}), **window}
    details = {"resumed_from": str(failed.id), "start_at_step": run.start_at_step, "deployment": str(failed.deployment_id),
               "site_name": failed.deployment.site_name, "production": deploy.requires_admin(failed.deployment), **window}
    audit.record(db, AuditAction.RUN_APPROVED, actor=user, target_type="run", target_id=str(run.id), details=details, request=request)
    audit.record(db, AuditAction.RUN_RESUMED, actor=user, target_type="run", target_id=str(run.id), details=details, request=request)
    db.commit()
    _enqueue(db, run)
    db.refresh(run)
    return _out(db, run)


@router.post("/deployments/{deployment_id}/verify", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def start_verify(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Post-install verification. Read-only, so it needs no approval."""
    dep = get_deployment_or_404(db, deployment_id)
    if hosting.is_hosting(dep):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Hosting servers have no Frappe site to verify. Apps are health-checked on every deploy")
    if existing.is_existing(dep):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Verification logs in as Administrator, so it's only for Launchpad installs. "
                            "Existing setups are checked by the monitoring agent")
    if not db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.execute)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Nothing to verify yet. Install first")
    if db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.verify, Run.status.in_(_ACTIVE))):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A verification is already running for this deployment")
    try:
        run = verify.start(db, dep, user, request=request)
    except verify.QueueUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    db.refresh(run)
    return _out(db, run)


@router.post("/deployments/{deployment_id}/restore-tests", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def start_restore_test(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession,
                       site: str | None = Body(default=None, embed=True)):
    """Test-restore the newest backup into a scratch database. Starting it is recorded as an approval."""
    dep = get_deployment_or_404(db, deployment_id)
    if hosting.is_hosting(dep):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Hosting servers have no Frappe backups to test")
    try:
        run = restore_test.start(db, dep, user, site)
    except restore_test.RestoreTestError as exc:
        code = status.HTTP_403_FORBIDDEN if "admin" in str(exc) else status.HTTP_409_CONFLICT
        raise HTTPException(code, detail=str(exc)) from None
    restore_test.record_started(db, run, user, request)
    db.commit()
    try:
        run.celery_task_id = tasks.enqueue_restore_test(run.id)
    except Exception:  # noqa: BLE001 — broker down
        run.status = RunStatus.failed
        run.error_summary = "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=run.error_summary) from None
    db.commit()
    db.refresh(run)
    return _out(db, run)


@router.get("/runs/{run_id}/log", response_class=PlainTextResponse)
def download_log(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """The full (already masked) log of a run, as a text file."""
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    dep = run.deployment
    head = [
        f"# Launchpad {run.kind.value} run {run.id}",
        f"# Site: {dep.site_name} (client {dep.client.name}), tier {dep.tier}, {dep.frappe_version}",
        f"# Status: {run.status.value}; created {run.created_at.isoformat()}"
        + (f"; finished {run.finished_at.isoformat()}" if run.finished_at else ""),
        "# Secrets are masked before logs are stored.",
        "",
    ]
    body = []
    for st in run.steps:
        body.append(f"===== Step {st.position}: {st.name} [{st.status.value}] =====")
        body.append((st.log or "").rstrip())
        if st.error_message:
            body.append(f"!! {st.error_message}")
        body.append("")
    audit.record(db, AuditAction.RUN_LOG_DOWNLOADED, actor=user, target_type="run", target_id=str(run.id), request=request)
    db.commit()
    name = f"launchpad-{dep.site_name}-{run.kind.value}-{str(run.id)[:8]}.log"
    return PlainTextResponse("\n".join(head + body), headers={"Content-Disposition": f'attachment; filename="{name}"'})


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
def stream_run(run_id: uuid.UUID, _: CurrentUser, db: DbSession):
    if db.get(Run, run_id) is None:  # the request's session is limited to the user's clients
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    return StreamingResponse(
        run_events(run_id), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
