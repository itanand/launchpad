import uuid

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deployments import get_deployment_or_404
from app.core.deps import CurrentUser, DbSession
from app.models import Deployment, Run, RunKind, RunStatus
from app.services import audit, report
from app.services.audit import AuditAction

router = APIRouter(tags=["reports"])


def _build(db, deployment_id: uuid.UUID) -> tuple[Deployment, dict]:
    dep = get_deployment_or_404(db, deployment_id)
    try:
        return dep, report.build(db, dep)
    except report.ReportUnavailable as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from None


@router.get("/reports")
def list_reports(_: CurrentUser, db: DbSession):
    """Deployments with a successful install (so a handover report exists), newest first."""
    deps = db.scalars(select(Deployment).options(selectinload(Deployment.client), selectinload(Deployment.runs))).all()
    out = []
    for d in deps:
        installs = [r for r in d.runs if r.kind == RunKind.execute and r.status == RunStatus.succeeded]
        if not installs:
            continue
        last = max(installs, key=lambda r: r.created_at)
        verifies = sorted((r for r in d.runs if r.kind == RunKind.verify), key=lambda r: r.created_at)
        v = verifies[-1] if verifies else None
        out.append({
            "deployment_id": str(d.id), "site_name": d.site_name, "client_name": d.client.name, "tier": d.tier,
            "frappe_version": d.frappe_version, "installed_at": last.finished_at,
            "verification": v.status.value if v else None,
        })
    return sorted(out, key=lambda x: str(x["installed_at"] or ""), reverse=True)


@router.get("/deployments/{deployment_id}/report")
def get_report(deployment_id: uuid.UUID, _: CurrentUser, db: DbSession):
    _, data = _build(db, deployment_id)
    return {**data, "sections": report.sections(data)}


def _download(db, request, user, deployment_id, fmt: str):
    dep, data = _build(db, deployment_id)
    audit.record(db, AuditAction.REPORT_DOWNLOADED, actor=user, target_type="deployment", target_id=str(dep.id),
                 details={"format": fmt, "site_name": dep.site_name}, request=request)
    db.commit()
    return dep, data


@router.get("/deployments/{deployment_id}/report.md", response_class=PlainTextResponse)
def report_markdown(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    dep, data = _download(db, request, user, deployment_id, "md")
    return PlainTextResponse(report.to_markdown(data), media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="handover-{dep.site_name}.md"'})


@router.get("/deployments/{deployment_id}/report.pdf")
def report_pdf(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    dep, data = _download(db, request, user, deployment_id, "pdf")
    return Response(report.to_pdf(data), media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="handover-{dep.site_name}.pdf"'})
