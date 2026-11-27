"""Day-2 operations (Phase 16): app install/update/remove, add a site, minor update, a second bench on the server.

Every change: plan (read-only) -> recorded approval (admin on production, inside the client's maintenance window unless
an admin overrides) -> execute with a backup first and an automatic rollback on failure."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.api.deployments import get_deployment_or_404, to_out
from app.api.runs import _out
from app.core.deps import CurrentUser, DbSession
from app.models import Run
from app.schemas.run import RunOut
from app.services import audit, day2, deploy
from app.services import codecheck
from app.services.audit import AuditAction

router = APIRouter(tags=["day2"])


class PlanIn(BaseModel):
    op: str = Field(max_length=32)
    site: str | None = Field(default=None, max_length=253)
    app: str | None = Field(default=None, max_length=64)
    repo: str | None = Field(default=None, max_length=500)
    branch: str | None = Field(default=None, max_length=100)
    remove_from_bench: bool = False
    site_name: str | None = Field(default=None, max_length=253)
    apps: list[str] = Field(default_factory=list, max_length=20)
    ssl: bool | None = None


class ApproveIn(BaseModel):
    override_window: bool = False


class SecondBenchIn(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    site_name: str = Field(max_length=253)
    frappe_version: str | None = Field(default=None, max_length=32)
    apps: list[dict] = Field(default_factory=list, max_length=20)
    ssl_enabled: bool | None = None
    ssl_email: str | None = Field(default=None, max_length=255)
    bench_dir: str | None = Field(default=None, max_length=64)


def _conflict(exc: Exception) -> HTTPException:
    code = status.HTTP_403_FORBIDDEN if "Only an admin" in str(exc) else status.HTTP_409_CONFLICT
    return HTTPException(code, detail=str(exc))


@router.get("/deployments/{deployment_id}/day2")
def overview(deployment_id: uuid.UUID, _: CurrentUser, db: DbSession):
    return day2.overview(db, get_deployment_or_404(db, deployment_id))


@router.post("/deployments/{deployment_id}/day2-plan", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def plan(deployment_id: uuid.UUID, body: PlanIn, user: CurrentUser, request: Request, db: DbSession):
    """Read-only plan of a change: what's there now and what the change would bring in."""
    dep = get_deployment_or_404(db, deployment_id)
    raw = body.model_dump(exclude_none=True)
    try:
        run = day2.create_plan(db, dep, user, raw.pop("op"), raw)
    except day2.Day2Error as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY if "Enter" in str(exc) or "isn't" in str(exc) else status.HTTP_409_CONFLICT,
                            detail=str(exc)) from None
    audit.record(db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
                 details={"kind": run.kind.value, "deployment": str(dep.id), "site_name": dep.site_name, **(run.params or {})},
                 request=request)
    p = run.params or {}
    if p.get("repo") and p.get("app"):
        # Phase 20D: check a custom app's code on the worker before it's installed or updated (never blocks).
        codecheck.queue_custom_apps(db, dep, [{"name": p["app"], "repo": p["repo"], "branch": p.get("branch")}], user,
                                    run.id, request)
    db.commit()
    try:
        day2.queue(db, run)
    except day2.Day2Error as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    db.refresh(run)
    return _out(db, run)


@router.post("/day2/runs/{run_id}/approve", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def approve(run_id: uuid.UUID, body: ApproveIn, user: CurrentUser, request: Request, db: DbSession):
    """The approval gate: who approved which plan, when, and the maintenance window (or an admin's override)."""
    plan_run = db.get(Run, run_id)
    if plan_run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    try:
        run = day2.approve(db, plan_run, user, override_window=body.override_window)
    except day2.Day2Error as exc:
        raise _conflict(exc) from None
    dep = plan_run.deployment
    params = run.params or {}
    audit.record(db, AuditAction.RUN_APPROVED, actor=user, target_type="run", target_id=str(run.id),
                 details={"plan": str(plan_run.id), "kind": run.kind.value, "deployment": str(dep.id), "site_name": dep.site_name,
                          "production": deploy.requires_admin(dep), "op": params.get("op"),
                          **{k: v for k, v in params.items() if k.startswith("mw_")}},
                 request=request)
    audit.record(db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
                 details={"kind": run.kind.value, "deployment": str(dep.id), "op": params.get("op")}, request=request)
    db.commit()
    try:
        day2.queue(db, run)
    except day2.Day2Error as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    db.refresh(run)
    return _out(db, run)


@router.post("/deployments/{deployment_id}/second-bench", status_code=status.HTTP_201_CREATED)
def second_bench(deployment_id: uuid.UUID, body: SecondBenchIn, user: CurrentUser, request: Request, db: DbSession):
    """A new deployment for another bench on this deployment's server. It then follows preflight -> plan -> approval."""
    host = get_deployment_or_404(db, deployment_id)
    try:
        dep, warnings = day2.create_second_bench(db, host, user, body.model_dump(exclude_none=True))
    except day2.Day2Error as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    audit.record(db, AuditAction.DEPLOYMENT_CREATED, actor=user, target_type="deployment", target_id=str(dep.id),
                 details={"client": host.client.code, "site_name": dep.site_name, "tier": 1, "servers": 1,
                          "second_bench_of": str(host.id), "bench_path": dep.bench_path}, request=request)
    db.commit()
    db.refresh(dep)
    return {"deployment": to_out(db, dep), "warnings": warnings}
