from datetime import datetime

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from app.core.deps import AdminUser, DbSession
from app.models import AuditLog

router = APIRouter(prefix="/audit-logs", tags=["audit"])


@router.get("")
def list_audit_logs(
    _: AdminUser,
    db: DbSession,
    action: str | None = Query(default=None, description="Exact action, or a prefix ending in '.' (e.g. 'run.')"),
    actor: str | None = Query(default=None, description="Part of the actor's email"),
    target_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Admin only. Newest first. Details never contain secret values (see services/secrets.py)."""
    q = select(AuditLog)
    if action:
        q = q.where(AuditLog.action.startswith(action) if action.endswith(".") else AuditLog.action == action)
    if actor:
        q = q.where(func.lower(AuditLog.actor_email).contains(actor.lower()))
    if target_id:
        q = q.where(AuditLog.target_id == target_id)
    if since:
        q = q.where(AuditLog.created_at >= since)
    if until:
        q = q.where(AuditLog.created_at <= until)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(AuditLog.created_at.desc()).offset(offset).limit(limit)).all()
    actions = db.scalars(select(AuditLog.action).distinct().order_by(AuditLog.action)).all()
    return {
        "total": total,
        "actions": actions,
        "items": [
            {"id": str(r.id), "created_at": r.created_at, "actor_email": r.actor_email, "action": r.action,
             "target_type": r.target_type, "target_id": r.target_id, "details": r.details or {},
             "ip_address": r.ip_address, "user_agent": r.user_agent}
            for r in rows
        ],
    }
