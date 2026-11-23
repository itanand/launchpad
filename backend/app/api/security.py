"""Security scan API (Phase 19A). Scans are read-only, so starting one needs no approval."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deployments import get_deployment_or_404
from app.api.runs import _out
from app.core.deps import CurrentUser, DbSession
from app.models import Deployment, Run, RunKind, RunStatus
from app.schemas.run import RunOut
from app.services import audit, report, security, ssh_keys
from app.services.audit import AuditAction

router = APIRouter(tags=["security"])

_ACTIVE = (RunStatus.pending, RunStatus.running)


@router.post("/deployments/{deployment_id}/security-scan", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def start_scan(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    dep = get_deployment_or_404(db, deployment_id)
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
    deps = db.scalars(select(Deployment).options(selectinload(Deployment.client), selectinload(Deployment.runs),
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
        })
    # Worst first: lowest score, never-scanned last.
    return sorted(out, key=lambda x: (x["last_scan"] is None, (x["last_scan"] or {}).get("score") or 0, x["site_name"]))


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
