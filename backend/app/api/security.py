"""Security scan API (Phase 19A). Scans are read-only, so starting one needs no approval."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import select
from pydantic import BaseModel, Field
from sqlalchemy.orm import selectinload

from app.api.deployments import get_deployment_or_404
from app.api.runs import _out
from app.core.deps import CurrentUser, DbSession
from app.models import Deployment, Run, RunKind, RunStatus, SiteCertificate
from app.models.security import ServerSecurityState
from app.schemas.run import RunOut
from app.services import audit, existing, hosting, report, security, security_monitor, security_ops, ssh_keys
from app.services.audit import AuditAction

router = APIRouter(tags=["security"])

_ACTIVE = (RunStatus.pending, RunStatus.running)
_HOSTING = "Security scans, hardening and patches are for Frappe setups. Hosting servers get them in a later phase"


def _not_hosting(dep: Deployment) -> None:
    if hosting.is_hosting(dep):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=_HOSTING)


@router.post("/deployments/{deployment_id}/security-scan", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def start_scan(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    dep = get_deployment_or_404(db, deployment_id)
    _not_hosting(dep)
    if not dep.servers:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This deployment has no servers")
    if ssh_keys.private_key_secret(db, dep.client_id) is None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Generate the client's SSH key and add it to the servers first")
    if db.scalar(select(Run).where(Run.deployment_id == dep.id, Run.kind == RunKind.security_scan, Run.status.in_(_ACTIVE))):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A security scan is already running for this deployment")
    try:
        run = security.start(db, dep, user, request=request)
    except security.QueueUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    db.refresh(run)
    return _out(db, run)


@router.get("/security/overview")
def overview(_: CurrentUser, db: DbSession):
    """Every deployment with its latest finished security scan (score, grade, failures by severity)."""
    deps = db.scalars(select(Deployment).where(Deployment.kind != hosting.KIND).options(selectinload(Deployment.client), selectinload(Deployment.runs),
                                                 selectinload(Deployment.servers))).all()
    out = []
    for d in deps:
        scans = sorted((r for r in d.runs if r.kind == RunKind.security_scan), key=lambda r: r.created_at, reverse=True)
        done = next((r for r in scans if r.status == RunStatus.succeeded and r.result), None)
        s = (done.result or {}).get("summary", {}) if done else {}
        out.append({
            "deployment_id": str(d.id), "site_name": d.site_name, "client_name": d.client.name, "tier": d.tier,
            "kind": d.kind or "install", "production": security.is_production(d), "servers": len(d.servers),
            "last_scan": {
                "run_id": str(done.id), "finished_at": done.finished_at, "score": s.get("score"), "grade": s.get("grade"),
                "pass": s.get("pass", 0), "warn": s.get("warn", 0), "fail": s.get("fail", 0),
                "failed_by_severity": s.get("failed_by_severity", {}),
            } if done else None,
            "running": bool(scans and scans[0].status in _ACTIVE),
            "live": _live(db, d),
        })
    # Worst first: lowest score, never-scanned last.
    return sorted(out, key=lambda x: (x["last_scan"] is None, (x["last_scan"] or {}).get("score") or 0, x["site_name"]))


def _live(db, d: Deployment) -> dict:
    """From the agents' hourly facts and the daily certificate check."""
    ids = [s.id for s in d.servers]
    states = db.scalars(select(ServerSecurityState).where(ServerSecurityState.server_id.in_(ids))).all() if ids else []
    cert = db.scalar(select(SiteCertificate).where(SiteCertificate.deployment_id == d.id))
    return {"servers_reporting": len(states), "security_updates": sum(s.security_updates for s in states),
            "reboot_required": sum(1 for s in states if s.reboot_required),
            "cert_days_left": cert.days_left if cert else None}


def _scan_or_404(db, run_id: uuid.UUID) -> Run:
    run = db.get(Run, run_id)
    if not run or run.kind != RunKind.security_scan:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Security scan not found")
    if not run.result:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This scan has no results yet")
    return run


def _record(db, request, user, run: Run, fmt: str, customer: bool) -> None:
    audit.record(db, AuditAction.REPORT_DOWNLOADED, actor=user, target_type="run", target_id=str(run.id),
                 details={"report": "security_scan", "format": fmt, "customer": customer, "site_name": run.deployment.site_name},
                 request=request)
    db.commit()


@router.get("/runs/{run_id}/security-report.md")
def report_markdown(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession, customer: bool = False):
    run = _scan_or_404(db, run_id)
    _record(db, request, user, run, "md", customer)
    title, sub = security.report_title(run)
    body = report.render_markdown(title, sub, security.report_sections(run, customer))
    name = f"security-{run.deployment.site_name}-{str(run.id)[:8]}{'-customer' if customer else ''}.md"
    return PlainTextResponse(body, media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/runs/{run_id}/security-report.pdf")
def report_pdf(run_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession, customer: bool = False):
    run = _scan_or_404(db, run_id)
    _record(db, request, user, run, "pdf", customer)
    title, sub = security.report_title(run)
    name = f"security-{run.deployment.site_name}-{str(run.id)[:8]}{'-customer' if customer else ''}.pdf"
    return Response(report.render_pdf(title, sub, security.report_sections(run, customer)),
                    media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


# --------------------------------------------------------------------------- Phase 19B-D

class HardenPlanIn(BaseModel):
    tags: list[str] = Field(min_length=1, max_length=20)


class PatchPlanIn(BaseModel):
    scope: str = "security"
    allow_reboot: bool = True


class ApproveIn(BaseModel):
    window_start: datetime | None = None
    window_minutes: int | None = None
    override_window: bool = False


def _plan(db, request, user, dep, what: str, **kw):
    try:
        run = security_ops.create_plan(db, dep, user, what, **kw)
    except security_ops.OpError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from None
    audit.record(db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
                 details={"kind": run.kind.value, "deployment": str(dep.id), "site_name": dep.site_name, **(run.params or {})},
                 request=request)
    db.commit()
    try:
        security_ops.queue(db, run)
    except security_ops.OpError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    db.refresh(run)
    return _out(db, run)


@router.post("/deployments/{deployment_id}/harden-plan", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def harden_plan(deployment_id: uuid.UUID, body: HardenPlanIn, user: CurrentUser, request: Request, db: DbSession):
    """Hardening in check mode: shows what each picked fix would change. Changes nothing."""
    _not_hosting(get_deployment_or_404(db, deployment_id))
    return _plan(db, request, user, get_deployment_or_404(db, deployment_id), "harden", tags=body.tags)


@router.post("/deployments/{deployment_id}/patch-plan", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def patch_plan(deployment_id: uuid.UUID, body: PatchPlanIn, user: CurrentUser, request: Request, db: DbSession):
    """Refresh the package lists and list the updates per server. Installs nothing."""
    _not_hosting(get_deployment_or_404(db, deployment_id))
    return _plan(db, request, user, get_deployment_or_404(db, deployment_id), "patch", scope=body.scope,
                 allow_reboot=body.allow_reboot)


@router.post("/security/runs/{run_id}/approve", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def approve(run_id: uuid.UUID, body: ApproveIn, user: CurrentUser, request: Request, db: DbSession):
    """The approval gate for hardening and patches: records who approved which plan, when, and the downtime window."""
    plan = db.get(Run, run_id)
    if not plan:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Run not found")
    try:
        run = security_ops.approve(db, plan, user, body.window_start, body.window_minutes, override_window=body.override_window)
    except security_ops.OpError as exc:
        code = status.HTTP_403_FORBIDDEN if "admin" in str(exc) else status.HTTP_409_CONFLICT
        raise HTTPException(code, detail=str(exc)) from None
    dep = plan.deployment
    details = {"plan": str(plan.id), "kind": run.kind.value, "deployment": str(dep.id), "site_name": dep.site_name,
               "production": security.is_production(dep), "window_start": (run.params or {}).get("window_start"),
               "window_minutes": (run.params or {}).get("window_minutes"), "tags": (run.params or {}).get("tags")}
    audit.record(db, AuditAction.RUN_APPROVED, actor=user, target_type="run", target_id=str(run.id), details=details, request=request)
    audit.record(db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
                 details={"kind": run.kind.value, "deployment": str(dep.id)}, request=request)
    db.commit()
    try:
        security_ops.queue(db, run)
    except security_ops.OpError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    db.refresh(run)
    return _out(db, run)


@router.get("/deployments/{deployment_id}/security")
def deployment_security(deployment_id: uuid.UUID, _: CurrentUser, db: DbSession):
    """Everything the Security card needs: fixes on offer, score history, live server state, recent runs."""
    dep = get_deployment_or_404(db, deployment_id)
    tags = security_ops.available_tags(dep)
    runs = db.scalars(select(Run).where(Run.deployment_id == dep.id, Run.kind.in_(security_ops.OP_KINDS))
                      .order_by(Run.created_at.desc()).limit(20)).all()
    cert = db.scalar(select(SiteCertificate).where(SiteCertificate.deployment_id == dep.id))
    return {
        "production": security.is_production(dep),
        "existing": existing.is_existing(dep),
        "auto_updates": security_ops.auto_updates_setting(db, dep),
        "tags": [{"tag": k, **v} for k, v in tags.items()],
        "suggested": security_ops.suggested_tags(db, dep),
        "history": security_monitor.score_history(db, dep),
        "servers": security_monitor.server_states(db, dep),
        "certificate": {"days_left": cert.days_left, "checked_at": cert.checked_at, "error": cert.error} if cert else None,
        "runs": [{"id": str(r.id), "kind": r.kind.value, "status": r.status.value, "created_at": r.created_at,
                  "finished_at": r.finished_at, "params": r.params, "summary": (r.result or {}).get("summary"),
                  "approved_at": r.approved_at} for r in runs],
    }
