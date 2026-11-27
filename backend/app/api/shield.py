"""Shield (Phase 20): security centre API. See docs/decisions.md D30 and D32.

Per-client access (Phase 17) applies to everything here: an engineer only sees and scans their assigned clients.
"""

import json
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.clients import get_client_or_404
from app.api.deployments import get_deployment_or_404
from app.api.hosting import _app
from app.api.runs import _out
from app.core.deps import AdminUser, CurrentUser, DbSession
from app.models import CodeCheck, ExposureScan, FindingSuppression, ScanTarget, SecretKind, UserRole
from app.schemas.run import RunOut
from app.services import audit, codecheck, exposure, hosting, netlookup, report, secrets, shield
from app.services.audit import AuditAction

router = APIRouter(prefix="/shield", tags=["shield"])
apps_router = APIRouter(tags=["shield"])


class TargetIn(BaseModel):
    address: str = Field(min_length=3, max_length=255)
    label: str | None = Field(default=None, max_length=255)
    reference: str = Field(min_length=5, max_length=500)
    expected_ports: list[int] | None = Field(default=None, max_length=50)


class ScheduleIn(BaseModel):
    frequency: Literal["off", "daily", "weekly", "monthly"]
    profile: Literal["top100", "top1000", "full"] = "top1000"


class ScanIn(BaseModel):
    address: str = Field(min_length=3, max_length=255)
    profile: Literal["top100", "top1000", "full"] = "top1000"


class SuppressIn(BaseModel):
    fingerprint: str = Field(min_length=4, max_length=64)
    reason: str = Field(min_length=5, max_length=1000)
    days: int = Field(default=90, ge=1, le=365)
    all_subjects: bool = False


class TokenIn(BaseModel):
    token: str = Field(min_length=8, max_length=500)


def _bad(exc: Exception, code=status.HTTP_409_CONFLICT) -> HTTPException:
    return HTTPException(code, detail=str(exc))


# --------------------------------------------------------------------------- overview, lookup, sign-ins


@router.get("/overview")
def overview(_: CurrentUser, db: DbSession):
    return shield.overview(db)


@router.get("/options")
def options(_: CurrentUser):
    return {"profiles": {k: v["label"] for k, v in exposure.PROFILES.items()}, "frequencies": list(exposure.FREQUENCIES),
            "scanners": codecheck.scanner_images()}


@router.get("/lookup")
def lookup(user: CurrentUser, request: Request, db: DbSession, q: str = Query(min_length=2, max_length=255)):
    """Passive lookup of an IP or hostname: DNS, local GeoIP/ASN, provider, and the servers it belongs to."""
    try:
        out = netlookup.lookup(db, q)
    except ValueError as exc:
        raise _bad(exc, status.HTTP_422_UNPROCESSABLE_ENTITY) from None
    audit.record(db, AuditAction.SHIELD_LOOKUP, actor=user, details={"query": out["query"]}, request=request)
    db.commit()
    return out


@router.get("/sign-ins")
def sign_ins(user: CurrentUser, db: DbSession, limit: int = Query(100, ge=1, le=500)):
    return shield.sign_in_activity(db, user, limit)


# --------------------------------------------------------------------------- exposure: scope, schedule, scans


@router.get("/clients/{client_id}/exposure")
def client_exposure(client_id: uuid.UUID, _: CurrentUser, db: DbSession):
    client = get_client_or_404(db, client_id)
    sch = exposure.schedule_for(db, client.id)
    scans = db.scalars(select(ExposureScan).where(ExposureScan.client_id == client.id)
                       .order_by(ExposureScan.created_at.desc()).limit(50)).all()
    return {"client_id": str(client.id), "client_name": client.name, "targets": exposure.targets_of(db, client),
            "schedule": {"frequency": sch.frequency if sch else "off", "profile": sch.profile if sch else "top1000",
                         "next_run_at": sch.next_run_at.isoformat() if sch and sch.next_run_at else None,
                         "last_run_at": sch.last_run_at.isoformat() if sch and sch.last_run_at else None},
            "scans": [exposure.scan_out(s) for s in scans]}


@router.post("/clients/{client_id}/targets", status_code=status.HTTP_201_CREATED)
def add_target(client_id: uuid.UUID, body: TargetIn, admin: AdminUser, request: Request, db: DbSession):
    """Add an address to the client's scan scope (admins), with the recorded authorisation."""
    client = get_client_or_404(db, client_id)
    try:
        t = exposure.add_target(db, client, admin, body.address, body.label, body.reference, body.expected_ports, request)
    except ValueError as exc:
        raise _bad(exc, status.HTTP_422_UNPROCESSABLE_ENTITY) from None
    except exposure.ScopeError as exc:
        raise _bad(exc, status.HTTP_422_UNPROCESSABLE_ENTITY) from None
    db.commit()
    return {"id": str(t.id), "address": t.address}


@router.delete("/targets/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_target(target_id: uuid.UUID, admin: AdminUser, request: Request, db: DbSession):
    t = db.get(ScanTarget, target_id)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Scan scope entry not found")
    audit.record(db, AuditAction.SHIELD_SCOPE_REMOVED, actor=admin, target_type="client", target_id=str(t.client_id),
                 details={"address": t.address}, request=request)
    db.delete(t)
    db.commit()


@router.put("/clients/{client_id}/schedule")
def set_schedule(client_id: uuid.UUID, body: ScheduleIn, user: CurrentUser, request: Request, db: DbSession):
    client = get_client_or_404(db, client_id)
    try:
        sch = exposure.set_schedule(db, client, user, body.frequency, body.profile, request)
    except exposure.ExposureError as exc:
        raise _bad(exc, status.HTTP_422_UNPROCESSABLE_ENTITY) from None
    db.commit()
    return {"frequency": sch.frequency, "profile": sch.profile,
            "next_run_at": sch.next_run_at.isoformat() if sch.next_run_at else None}


@router.post("/clients/{client_id}/scans", status_code=status.HTTP_202_ACCEPTED)
def start_scan(client_id: uuid.UUID, body: ScanIn, user: CurrentUser, request: Request, db: DbSession):
    client = get_client_or_404(db, client_id)
    try:
        scan = exposure.start(db, client, body.address, body.profile, user, request=request)
    except exposure.ScopeError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
    except exposure.ExposureError as exc:
        raise _bad(exc, status.HTTP_429_TOO_MANY_REQUESTS if "per hour" in str(exc) else status.HTTP_409_CONFLICT) from None
    db.commit()
    try:
        exposure.enqueue(db, scan)
    except exposure.ExposureError as exc:
        raise _bad(exc, status.HTTP_503_SERVICE_UNAVAILABLE) from None
    return exposure.scan_out(scan)


@router.get("/scans")
def list_scans(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None, limit: int = Query(100, ge=1, le=500)):
    q = select(ExposureScan).order_by(ExposureScan.created_at.desc()).limit(limit)
    if client_id:
        q = q.where(ExposureScan.client_id == client_id)
    return [exposure.scan_out(s) for s in db.scalars(q)]


@router.get("/scans/{scan_id}")
def get_scan(scan_id: uuid.UUID, _: CurrentUser, db: DbSession):
    s = db.get(ExposureScan, scan_id)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Scan not found")
    client = get_client_or_404(db, s.client_id)
    history = db.scalars(select(ExposureScan).where(ExposureScan.client_id == s.client_id, ExposureScan.ip == s.ip)
                         .order_by(ExposureScan.created_at.desc()).limit(20)).all()
    return {**exposure.scan_out(s, detail=True), "client_name": client.name,
            "history": [exposure.scan_out(h) for h in history]}


# --------------------------------------------------------------------------- code checks


@router.get("/code-checks")
def list_checks(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None, kind: str | None = None,
                app_id: uuid.UUID | None = None, latest: bool = True, limit: int = Query(200, ge=1, le=1000)):
    if latest:
        rows = codecheck.latest(db, client_id)
    else:
        q = select(CodeCheck).order_by(CodeCheck.created_at.desc()).limit(limit)
        if client_id:
            q = q.where(CodeCheck.client_id == client_id)
        rows = list(db.scalars(q))
    rows = [c for c in rows if (not kind or c.kind == kind) and (not app_id or c.app_id == app_id)][:limit]
    return [codecheck.check_out(db, c) for c in rows]


def _check(db, check_id: uuid.UUID) -> CodeCheck:
    c = db.get(CodeCheck, check_id)
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Check not found")
    return c


@router.get("/code-checks/{check_id}")
def get_check(check_id: uuid.UUID, _: CurrentUser, db: DbSession):
    c = _check(db, check_id)
    history = db.scalars(select(CodeCheck).where(CodeCheck.subject_key == c.subject_key)
                         .order_by(CodeCheck.created_at.desc()).limit(20)).all()
    return {**codecheck.check_out(db, c, detail=True), "history": [codecheck.check_out(db, h) for h in history]}


@router.get("/code-checks/{check_id}/sbom.json")
def sbom(check_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    c = _check(db, check_id)
    if c.sbom is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="This check has no SBOM")
    audit.record(db, AuditAction.REPORT_DOWNLOADED, actor=user, target_type="code_check", target_id=str(c.id),
                 details={"report": "sbom", "subject": c.subject}, request=request)
    db.commit()
    return Response(json.dumps(codecheck.cyclonedx(c), indent=2), media_type="application/vnd.cyclonedx+json",
                    headers={"Content-Disposition": f'attachment; filename="sbom-{str(c.id)[:8]}.cdx.json"'})


@router.post("/code-checks/{check_id}/suppress", status_code=status.HTTP_201_CREATED)
def suppress(check_id: uuid.UUID, body: SuppressIn, user: CurrentUser, request: Request, db: DbSession):
    c = _check(db, check_id)
    try:
        s = codecheck.suppress(db, c, body.fingerprint, body.reason, body.days, user, body.all_subjects, request)
    except codecheck.CodeCheckError as exc:
        raise _bad(exc, status.HTTP_422_UNPROCESSABLE_ENTITY) from None
    db.commit()
    return {"id": str(s.id), "expires_at": s.expires_at.isoformat()}


@router.delete("/suppressions/{suppression_id}", status_code=status.HTTP_204_NO_CONTENT)
def unsuppress(suppression_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    s = db.get(FindingSuppression, suppression_id)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Suppression not found")
    audit.record(db, AuditAction.SHIELD_SUPPRESSION_REMOVED, actor=user, target_type="client", target_id=str(s.client_id),
                 details={"fingerprint": s.fingerprint, "title": s.title}, request=request)
    db.delete(s)
    db.commit()


@router.post("/deployments/{deployment_id}/frappe-checks", status_code=status.HTTP_202_ACCEPTED)
def frappe_checks(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Check the deployment's custom Frappe apps now (worker clone, deleted afterwards)."""
    dep = get_deployment_or_404(db, deployment_id)
    apps = codecheck.custom_apps(dep.apps)
    if not apps:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This deployment has no custom apps from a git repository")
    n = codecheck.queue_custom_apps(db, dep, apps, user, None, request)
    db.commit()
    if not n:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="The job queue isn't reachable. Try again in a minute")
    return {"queued": n}


@router.get("/clients/{client_id}/status-token")
def status_token(client_id: uuid.UUID, _: CurrentUser, db: DbSession):
    client = get_client_or_404(db, client_id)
    s = db.scalars(select(codecheck._secret_model()).where(codecheck._secret_model().client_id == client.id,  # noqa: SLF001
                                                           codecheck._secret_model().name == codecheck.STATUS_TOKEN_SECRET)).first()  # noqa: SLF001
    return {"configured": s is not None, "context": codecheck.STATUS_CONTEXT}


@router.put("/clients/{client_id}/status-token", status_code=status.HTTP_204_NO_CONTENT)
def set_status_token(client_id: uuid.UUID, body: TokenIn, user: CurrentUser, request: Request, db: DbSession):
    """A GitHub/GitLab token that may set commit statuses on the client's repos. Encrypted; never shown again."""
    client = get_client_or_404(db, client_id)
    secrets.store(db, client_id=client.id, kind=SecretKind.other, name=codecheck.STATUS_TOKEN_SECRET,
                  value=body.token.strip(), actor=user, request=request)
    audit.record(db, AuditAction.SHIELD_STATUS_TOKEN_SET, actor=user, target_type="client", target_id=str(client.id),
                 request=request)
    db.commit()


# --------------------------------------------------------------------------- report


def _report(db, client_id, customer: bool, user, request, fmt: str):
    client = get_client_or_404(db, client_id)
    audit.record(db, AuditAction.REPORT_DOWNLOADED, actor=user, target_type="client", target_id=str(client.id),
                 details={"report": "shield", "format": fmt, "customer": customer}, request=request)
    db.commit()
    title, sub, secs = shield.report(db, client, customer)
    name = f"security-{client.code}{'-customer' if customer else ''}.{fmt}"
    return title, sub, secs, name


@router.get("/clients/{client_id}/report.md")
def report_md(client_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession, customer: bool = False):
    title, sub, secs, name = _report(db, client_id, customer, user, request, "md")
    return PlainTextResponse(report.render_markdown(title, sub, secs), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/clients/{client_id}/report.pdf")
def report_pdf(client_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession, customer: bool = False):
    title, sub, secs, name = _report(db, client_id, customer, user, request, "pdf")
    return Response(report.render_pdf(title, sub, secs), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# --------------------------------------------------------------------------- DAST of a hosted app


@apps_router.post("/hosting/apps/{app_id}/dast", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def run_dast(app_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Passive OWASP ZAP baseline scan of the app's URL. Production stages: admins only, recorded as the approval."""
    app = _app(db, app_id)
    try:
        run = hosting.queue_dast(db, app, user)
    except hosting.HostingError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN if "Only an admin" in str(exc) else status.HTTP_409_CONFLICT,
                            detail=str(exc)) from None
    except hosting.QueueUnavailable as exc:
        raise _bad(exc, status.HTTP_503_SERVICE_UNAVAILABLE) from None
    audit.record(db, AuditAction.SHIELD_DAST_APPROVED if hosting.is_production(app.deployment) and user.role == UserRole.admin
                 else AuditAction.HOSTING_ACTION, actor=user, target_type="run", target_id=str(run.id),
                 details={"app": app.name, "action": "dast", "url": (run.params or {}).get("url"),
                          "production": hosting.is_production(app.deployment)}, request=request)
    db.commit()
    db.refresh(run)
    return _out(db, run)
