"""AI incident investigations (Phase 11): start, history, detail with evidence, feedback, prepare a fix."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core.deps import CurrentUser, DbSession
from app.models.ai import AIFeedback, AIInvestigation
from app.models.alerting import Incident
from app.services import investigate

router = APIRouter(tags=["ai"])


def _incident(db, incident_id: uuid.UUID) -> Incident:
    inc = db.get(Incident, incident_id)
    if inc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Incident not found")
    return inc


def _inv(db, investigation_id: uuid.UUID) -> AIInvestigation:
    inv = db.get(AIInvestigation, investigation_id)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Investigation not found")
    return inv


def _raise(exc: investigate.InvestigationError):
    raise HTTPException(exc.status, detail=str(exc)) from None


@router.post("/incidents/{incident_id}/investigations", status_code=status.HTTP_202_ACCEPTED)
def start(incident_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Queue an AI investigation. Masked evidence is sent to the configured AI provider; nothing changes on servers."""
    inc = _incident(db, incident_id)
    try:
        inv = investigate.start(db, inc, user, request=request)
    except investigate.InvestigationError as exc:
        _raise(exc)
    return investigate.out(inv, db, user)


@router.get("/incidents/{incident_id}/investigations")
def history(incident_id: uuid.UUID, user: CurrentUser, db: DbSession):
    inc = _incident(db, incident_id)
    rows = db.scalars(select(AIInvestigation).where(AIInvestigation.incident_id == inc.id).order_by(AIInvestigation.created_at.desc())).all()
    return {"remediations": {k: v["label"] for k, v in investigate.available_remediations(db, inc).items()},
            "investigations": [investigate.out(i, db, user) for i in rows]}


@router.get("/investigations/{investigation_id}")
def detail(investigation_id: uuid.UUID, user: CurrentUser, db: DbSession):
    """With the evidence package that was sent, so every cited id can be shown."""
    return investigate.out(_inv(db, investigation_id), db, user, evidence=True)


class FeedbackBody(BaseModel):
    target: str = Field(default="overall", max_length=32)
    rating: str
    comment: str | None = Field(default=None, max_length=2000)


@router.post("/investigations/{investigation_id}/feedback")
def give_feedback(investigation_id: uuid.UUID, body: FeedbackBody, user: CurrentUser, request: Request, db: DbSession):
    inv = _inv(db, investigation_id)
    try:
        investigate.feedback(db, inv, user, body.target, body.rating, body.comment, request=request)
    except investigate.InvestigationError as exc:
        db.rollback()
        _raise(exc)
    db.commit()
    return investigate.out(inv, db, user)


@router.post("/investigations/{investigation_id}/recommendations/{index}/prepare", status_code=status.HTTP_202_ACCEPTED)
def prepare(investigation_id: uuid.UUID, index: int, user: CurrentUser, request: Request, db: DbSession):
    """Prepare the recommended Launchpad remediation: a read-only verification, or a dry-run plan that must be
    approved on its run page before anything changes (production: admins only)."""
    inv = _inv(db, investigation_id)
    try:
        run = investigate.prepare_remediation(db, inv, index, user, request=request)
    except investigate.InvestigationError as exc:
        db.rollback()
        _raise(exc)
    return {"run_id": str(run.id), "kind": run.kind.value, "status": run.status.value, "investigation": investigate.out(inv, db, user)}


@router.get("/ai/feedback-summary")
def feedback_summary(_: CurrentUser, db: DbSession):
    """How engineers rated the AI so far: counts per rating, overall and for causes / recommendations."""
    rows = db.execute(select(AIFeedback.target, AIFeedback.rating, func.count()).group_by(AIFeedback.target, AIFeedback.rating)).all()
    out = {"overall": {}, "causes": {}, "recommendations": {}}
    for target, rating, n in rows:
        bucket = "overall" if target == "overall" else "causes" if target.startswith("cause:") else "recommendations"
        out[bucket][rating] = out[bucket].get(rating, 0) + n
    totals = {s: db.scalar(select(func.count()).select_from(AIInvestigation).where(AIInvestigation.status == s)) or 0
              for s in ("succeeded", "failed")}
    return {"ratings": out, "investigations": totals}
