import uuid

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import select

from app.api.clients import get_client_or_404
from app.core.deps import CurrentUser, DbSession
from app.models import Intake
from app.schemas.intake import ExtractRequest, IntakeCreate, IntakeSpec
from app.services import audit, intake_ai, integrations, inventory, sizing
from app.services.audit import AuditAction

router = APIRouter(prefix="/intakes", tags=["intakes"])


def _out(i: Intake) -> dict:
    return {
        "id": str(i.id), "client_id": str(i.client_id), "client_name": i.client.name, "name": i.name,
        "source": i.source, "data": i.data, "recommendation": i.recommendation,
        "created_at": i.created_at, "updated_at": i.updated_at,
    }


def _get(db, intake_id: uuid.UUID) -> Intake:
    i = db.get(Intake, intake_id)
    if not i:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Intake not found")
    return i


@router.post("/preview")
def preview(spec: IntakeSpec, _: CurrentUser):
    """Size an intake without saving it (live preview while editing the form)."""
    return sizing.recommend(spec)


@router.post("/extract")
def extract(body: ExtractRequest, user: CurrentUser, request: Request, db: DbSession):
    """Draft intake fields from pasted notes with Claude. Returns a draft only; nothing is saved."""
    client_id = None
    if body.client_id:
        try:
            client_id = get_client_or_404(db, uuid.UUID(body.client_id)).id
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Bad client id") from None
    key = integrations.value(db, "ANTHROPIC_API_KEY", client_id, purpose="intake draft")
    model = integrations.value(db, "INTAKE_MODEL", client_id)
    try:
        result = intake_ai.extract(body.text, api_key=key, model=model)
    except intake_ai.IntakeAIError as exc:
        raise HTTPException(exc.status, detail=str(exc)) from None
    audit.record(db, AuditAction.INTAKE_EXTRACTED, actor=user, target_type="intake",
                 details={"chars": len(body.text), "model": result.get("model"), "missing": result["missing"]}, request=request)
    db.commit()
    return result


@router.get("")
def list_intakes(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    q = select(Intake)
    if client_id:
        q = q.where(Intake.client_id == client_id)
    return [_out(i) for i in db.scalars(q.order_by(Intake.created_at.desc()).limit(200))]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_intake(body: dict, user: CurrentUser, request: Request, db: DbSession):
    try:
        req = IntakeCreate.model_validate(body)
    except ValidationError as exc:
        return JSONResponse(status_code=422, content={"detail": "The intake has errors",
                                                      "errors": [i.model_dump() for i in inventory.pydantic_issues(exc)]})
    try:
        client = get_client_or_404(db, uuid.UUID(req.client_id))
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Pick a client") from None
    rec = sizing.recommend(req.data)
    intake = Intake(client_id=client.id, name=req.name, source=req.source, data=req.data.model_dump(mode="json"),
                    recommendation=rec, notes=req.data.notes, created_by_id=user.id)
    db.add(intake)
    db.flush()
    audit.record(db, AuditAction.INTAKE_CREATED, actor=user, target_type="intake", target_id=str(intake.id),
                 details={"client": client.code, "source": req.source, "tier": rec["recommended_tier"]}, request=request)
    db.commit()
    db.refresh(intake)
    return _out(intake)


@router.get("/{intake_id}")
def get_intake(intake_id: uuid.UUID, _: CurrentUser, db: DbSession):
    return _out(_get(db, intake_id))


@router.get("/{intake_id}/prefill")
def prefill(intake_id: uuid.UUID, _: CurrentUser, db: DbSession, tier: int | None = None):
    """Deployment-wizard data for this intake (recommended tier unless `tier` is given)."""
    i = _get(db, intake_id)
    if tier is not None and tier not in (1, 2, 3):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="tier must be 1, 2 or 3")
    return {"client_id": str(i.client_id), "name": i.name, "data": sizing.wizard_prefill(i.recommendation, i.data, tier)}


@router.delete("/{intake_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_intake(intake_id: uuid.UUID, _: CurrentUser, db: DbSession):
    db.delete(_get(db, intake_id))
    db.commit()
