import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from app.api.clients import get_client_or_404
from app.core.deps import CurrentUser, DbSession
from app.models import UserRole
from app.services import integrations

router = APIRouter(prefix="/integrations", tags=["integrations"])


class IntegrationUpdate(BaseModel):
    client_id: uuid.UUID | None = None
    # KEY -> new value; null or "" clears it in this scope (falls back to the next scope).
    values: dict[str, str | None]


@router.get("")
def get_settings(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    """Effective settings for all clients, or for one client. Secret values are never returned."""
    if client_id:
        get_client_or_404(db, client_id)
    return {"client_id": str(client_id) if client_id else None, "settings": integrations.describe(db, client_id)}


@router.put("")
def put_settings(body: IntegrationUpdate, user: CurrentUser, request: Request, db: DbSession):
    """All-clients values: admins only. A client's own values: any engineer."""
    if body.client_id is None and user.role != UserRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can change settings for all clients")
    if body.client_id:
        get_client_or_404(db, body.client_id)
    try:
        changed = integrations.update(db, body.client_id, body.values, user, request)
    except integrations.SettingError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    db.commit()
    return {"changed": changed, "settings": integrations.describe(db, body.client_id)}
