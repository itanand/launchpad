import uuid
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.api.clients import get_client_or_404
from app.core.deps import CurrentUser, DbSession
from app.models import Deployment, DeploymentStatus, Environment, Secret, SecretKind, Server
from app.schemas.deployment import DeploymentOut, DeploymentSummary, ServerOut
from app.schemas.inventory import AppSpec, BackupCredentials, BackupSettings, Issue, ValidationResult
from app.services import audit, inventory, secrets
from app.services.audit import AuditAction

router = APIRouter(prefix="/deployments", tags=["deployments"])

# Deployments that haven't been executed yet can be deleted.
_DELETABLE = {DeploymentStatus.draft, DeploymentStatus.validated, DeploymentStatus.preflight_passed}


def _summary_fields(dep: Deployment) -> dict:
    return dict(
        id=dep.id,
        client_id=dep.client_id,
        client_name=dep.client.name,
        name=dep.name,
        site_name=dep.site_name,
        frappe_version=dep.frappe_version,
        tier=dep.tier,
        status=dep.status,
        server_count=len(dep.servers),
        is_production=any(s.environment == Environment.production for s in dep.servers),
        created_at=dep.created_at,
    )


def to_out(db, dep: Deployment) -> DeploymentOut:
    has_creds = db.scalar(
        select(func.count())
        .select_from(Secret)
        .where(Secret.deployment_id == dep.id, Secret.kind == SecretKind.s3_secret_key)
    )
    return DeploymentOut(
        **_summary_fields(dep),
        apps=[AppSpec.model_validate(a) for a in dep.apps],
        ssl_enabled=dep.ssl_enabled,
        ssl_email=dep.ssl_email,
        backup=BackupSettings.model_validate(dep.backup_config or {}),
        has_backup_credentials=bool(has_creds),
        servers=[ServerOut.model_validate(s) for s in sorted(dep.servers, key=lambda s: s.hostname)],
    )


def get_deployment_or_404(db, deployment_id: uuid.UUID) -> Deployment:
    dep = db.get(Deployment, deployment_id)
    if not dep:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Deployment not found")
    return dep


def _invalid(result: ValidationResult, detail: str = "The inventory has errors") -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={"detail": detail, **result.model_dump(mode="json")},
    )


@router.get("", response_model=list[DeploymentSummary])
def list_deployments(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    q = select(Deployment).options(selectinload(Deployment.servers), selectinload(Deployment.client))
    if client_id:
        q = q.where(Deployment.client_id == client_id)
    deps = db.scalars(q.order_by(Deployment.created_at.desc())).all()
    return [DeploymentSummary(**_summary_fields(d)) for d in deps]


@router.post("", response_model=DeploymentOut, status_code=status.HTTP_201_CREATED)
def create_deployment(
    user: CurrentUser,
    request: Request,
    db: DbSession,
    body: dict[str, Any] = Body(...),
):
    body = dict(body)
    client_id = body.pop("client_id", None)
    raw_creds = body.pop("backup_credentials", None)
    try:
        client = get_client_or_404(db, uuid.UUID(str(client_id)))
    except ValueError:
        return _invalid(ValidationResult(valid=False, errors=[Issue(loc="client_id", message="Pick a client")]))

    spec, result = inventory.validate_inventory(body)
    creds = None
    if raw_creds:
        try:
            creds = BackupCredentials.model_validate(raw_creds)
        except ValidationError as exc:
            result.errors += inventory.pydantic_issues(exc, ("backup_credentials",))
            result.valid = False
    if not result.valid or spec is None:
        return _invalid(result)

    if db.scalar(select(Deployment).where(Deployment.client_id == client.id, Deployment.site_name == spec.site_name)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{client.name} already has a deployment for {spec.site_name}")

    dep = Deployment(
        client_id=client.id,
        name=spec.name,
        site_name=spec.site_name,
        frappe_version=spec.frappe_version,
        tier=spec.tier,
        apps=[a.model_dump(exclude_none=True) for a in spec.apps],
        ssl_enabled=spec.ssl_enabled,
        ssl_email=spec.ssl_email,
        backup_config=spec.backup.model_dump(),
        status=DeploymentStatus.validated,
        created_by_id=user.id,
    )
    dep.servers = [Server(**s.model_dump(mode="json")) for s in spec.servers]
    db.add(dep)
    db.flush()

    if creds:
        for kind, name, value in (
            (SecretKind.s3_access_key, "backup_s3_access_key_id", creds.access_key_id),
            (SecretKind.s3_secret_key, "backup_s3_secret_access_key", creds.secret_access_key),
        ):
            secrets.store(
                db, client_id=client.id, deployment_id=dep.id, kind=kind, name=name,
                value=value.get_secret_value(), actor=user, request=request,
            )

    audit.record(
        db, AuditAction.DEPLOYMENT_CREATED, actor=user, target_type="deployment", target_id=str(dep.id),
        details={"client": client.code, "site_name": dep.site_name, "tier": dep.tier, "servers": len(dep.servers),
                 "warnings": len(result.warnings)},
        request=request,
    )
    db.commit()
    db.refresh(dep)
    return to_out(db, dep)


@router.get("/{deployment_id}", response_model=DeploymentOut)
def get_deployment(deployment_id: uuid.UUID, _: CurrentUser, db: DbSession):
    return to_out(db, get_deployment_or_404(db, deployment_id))


@router.delete("/{deployment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_deployment(deployment_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    dep = get_deployment_or_404(db, deployment_id)
    if dep.status not in _DELETABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Deployments that have been executed can't be deleted")
    audit.record(
        db, AuditAction.DEPLOYMENT_DELETED, actor=user, target_type="deployment", target_id=str(dep.id),
        details={"site_name": dep.site_name}, request=request,
    )
    db.delete(dep)
    db.commit()
