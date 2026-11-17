"""Alert rules (thresholds), incidents (list, detail, acknowledge, resolve, notes), test notifications."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.clients import get_client_or_404
from app.core.deps import CurrentUser, DbSession
from app.models import Client, Deployment, Server, User, UserRole
from app.models.alerting import Incident, IncidentEvent
from app.models.frappe_monitoring import FrappeSite
from app.services import alerts, audit, notify
from app.services.audit import AuditAction

router = APIRouter(tags=["alerts"])


# --------------------------------------------------------------------------- rules


class RulesUpdate(BaseModel):
    client_id: uuid.UUID | None = None
    # rule key -> {enabled, warn_enabled, warn, crit, window_minutes}; null resets to the inherited value
    rules: dict[str, dict | None]


@router.get("/alerts/rules")
def get_rules(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    if client_id:
        get_client_or_404(db, client_id)
    return {"client_id": str(client_id) if client_id else None, "rules": alerts.describe(db, client_id)}


@router.put("/alerts/rules")
def put_rules(body: RulesUpdate, user: CurrentUser, request: Request, db: DbSession):
    """All-clients thresholds: admins only. A client's own thresholds: any engineer. Audited."""
    if body.client_id is None and user.role != UserRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can change alert rules for all clients")
    if body.client_id:
        get_client_or_404(db, body.client_id)
    try:
        changed = alerts.update(db, body.client_id, body.rules, user, request)
    except alerts.AlertError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    db.commit()
    return {"changed": changed, "rules": alerts.describe(db, body.client_id)}


class TestBody(BaseModel):
    client_id: uuid.UUID | None = None


@router.post("/alerts/test-notification")
def test_notification(body: TestBody, user: CurrentUser, request: Request, db: DbSession):
    """Send a test message through every channel configured for this scope. Nothing is sent if none is."""
    if body.client_id:
        get_client_or_404(db, body.client_id)
    results = notify.deliver(db, body.client_id, None, "test")
    audit.record(db, AuditAction.ALERT_TEST_SENT, actor=user, target_type="client" if body.client_id else "alert_rules",
                 target_id=str(body.client_id) if body.client_id else None,
                 details={"results": [{"channel": r["channel"], "ok": r["ok"]} for r in results]}, request=request)
    db.commit()
    return {"results": results}


@router.post("/alerts/evaluate")
def evaluate_now(user: CurrentUser, request: Request, db: DbSession):
    """Run the minutely evaluation now (reads stored data only; doesn't touch servers)."""
    result = alerts.evaluate(db)
    audit.record(db, AuditAction.ALERTS_EVALUATED, actor=user, details=result, request=request)
    db.commit()
    return result


# --------------------------------------------------------------------------- incidents


def _names(db, incidents: list[Incident]) -> dict:
    ids = lambda attr: {getattr(i, attr) for i in incidents if getattr(i, attr)}  # noqa: E731
    users = ids("acknowledged_by_id") | ids("resolved_by_id")
    return {
        "client": {c.id: c.name for c in db.scalars(select(Client).where(Client.id.in_(ids("client_id"))))} if ids("client_id") else {},
        "deployment": {d.id: d.site_name for d in db.scalars(select(Deployment).where(Deployment.id.in_(ids("deployment_id"))))} if ids("deployment_id") else {},
        "server": {s.id: s.hostname for s in db.scalars(select(Server).where(Server.id.in_(ids("server_id"))))} if ids("server_id") else {},
        "site": {s.id: s.site_name for s in db.scalars(select(FrappeSite).where(FrappeSite.id.in_(ids("site_id"))))} if ids("site_id") else {},
        "user": {u.id: u.email for u in db.scalars(select(User).where(User.id.in_(users)))} if users else {},
    }


def incident_out(i: Incident, n: dict, evidence: bool = False) -> dict:
    rule = alerts.BY_KEY.get(i.rule)
    out = {
        "id": str(i.id), "rule": i.rule, "rule_label": rule.label if rule else i.rule, "group": rule.group if rule else None,
        "unit": rule.unit if rule else "", "severity": i.severity, "peak_severity": i.peak_severity, "status": i.status,
        "title": i.title, "detail": i.detail, "target": i.target, "value": i.value, "threshold": i.threshold,
        "client_id": str(i.client_id) if i.client_id else None, "client_name": n["client"].get(i.client_id),
        "deployment_id": str(i.deployment_id) if i.deployment_id else None, "site_name": n["deployment"].get(i.deployment_id),
        "server_id": str(i.server_id) if i.server_id else None, "hostname": n["server"].get(i.server_id),
        "site_id": str(i.site_id) if i.site_id else None, "frappe_site": n["site"].get(i.site_id),
        "opened_at": i.opened_at, "last_seen_at": i.last_seen_at, "occurrences": i.occurrences, "reopen_count": i.reopen_count,
        "acknowledged_at": i.acknowledged_at, "acknowledged_by": n["user"].get(i.acknowledged_by_id),
        "resolved_at": i.resolved_at, "resolved_by": n["user"].get(i.resolved_by_id), "resolution": i.resolution,
    }
    if evidence:
        out["evidence"] = i.evidence or {}
    return out


def _query(status_: str, severity: str | None, client_id, deployment_id, server_id):
    q = select(Incident)
    if status_ == "active":
        q = q.where(Incident.status != "resolved")
    elif status_ != "all":
        q = q.where(Incident.status == status_)
    if severity:
        q = q.where(Incident.severity == severity)
    if client_id:
        q = q.where(Incident.client_id == client_id)
    if deployment_id:
        q = q.where(Incident.deployment_id == deployment_id)
    if server_id:
        q = q.where(Incident.server_id == server_id)
    return q


@router.get("/incidents")
def list_incidents(_: CurrentUser, db: DbSession, status: str = "active", severity: str | None = None,  # noqa: A002
                   client_id: uuid.UUID | None = None, deployment_id: uuid.UUID | None = None,
                   server_id: uuid.UUID | None = None, limit: int = 100, offset: int = 0):
    if status not in ("active", "open", "acknowledged", "resolved", "all"):
        raise HTTPException(422, detail="status must be active, open, acknowledged, resolved or all")
    q = _query(status, severity, client_id, deployment_id, server_id)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = db.scalars(q.order_by(Incident.status == "resolved", Incident.severity != "critical", Incident.opened_at.desc())
                      .limit(min(max(limit, 1), 500)).offset(max(offset, 0))).all()
    n = _names(db, rows)
    active = db.execute(select(Incident.severity, Incident.status, func.count()).where(Incident.status != "resolved")
                        .group_by(Incident.severity, Incident.status)).all()
    counts = {"critical": 0, "warning": 0, "acknowledged": 0}
    for sev, st, c in active:
        counts[sev] = counts.get(sev, 0) + c
        if st == "acknowledged":
            counts["acknowledged"] += c
    return {"total": total, "counts": counts, "incidents": [incident_out(i, n) for i in rows]}


def _incident(db, incident_id: uuid.UUID) -> Incident:
    inc = db.get(Incident, incident_id)
    if inc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Incident not found")
    return inc


def _detail(db, inc: Incident) -> dict:
    events = db.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == inc.id).order_by(IncidentEvent.at, IncidentEvent.kind)).all()
    return {**incident_out(inc, _names(db, [inc]), evidence=True),
            "events": [{"id": str(e.id), "at": e.at, "kind": e.kind, "severity": e.severity, "actor_email": e.actor_email,
                        "message": e.message, "evidence": e.evidence or {}} for e in events]}


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: uuid.UUID, _: CurrentUser, db: DbSession):
    return _detail(db, _incident(db, incident_id))


class NoteBody(BaseModel):
    note: str | None = Field(default=None, max_length=4000)


def _act(fn, db, inc, user, note, request):
    try:
        fn(db, inc, user, note, request=request)
    except alerts.AlertError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from None
    db.commit()
    return _detail(db, inc)


@router.post("/incidents/{incident_id}/acknowledge")
def acknowledge(incident_id: uuid.UUID, body: NoteBody, user: CurrentUser, request: Request, db: DbSession):
    return _act(alerts.acknowledge, db, _incident(db, incident_id), user, body.note, request)


@router.post("/incidents/{incident_id}/resolve")
def resolve(incident_id: uuid.UUID, body: NoteBody, user: CurrentUser, request: Request, db: DbSession):
    """Resolve by hand. If the condition still holds, the next evaluation reopens it."""
    return _act(alerts.resolve, db, _incident(db, incident_id), user, body.note, request)


@router.post("/incidents/{incident_id}/notes")
def add_note(incident_id: uuid.UUID, body: NoteBody, user: CurrentUser, request: Request, db: DbSession):
    try:
        alerts.add_note(db, _incident(db, incident_id), user, body.note or "", request=request)
    except alerts.AlertError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    db.commit()
    return _detail(db, _incident(db, incident_id))
