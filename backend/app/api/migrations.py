"""Site migration onto Launchpad (Phase 15). check (read-only plan) -> recorded approval -> migration -> cutover."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.runs import _out
from app.core.deps import CurrentUser, DbSession
from app.models import Run
from app.models.migration import SiteMigration
from app.schemas.run import RunOut
from app.services import audit, migration
from app.services.audit import AuditAction

router = APIRouter(tags=["migrations"])


class S3In(BaseModel):
    bucket: str | None = Field(default=None, max_length=63)
    region: str | None = Field(default=None, max_length=64)
    endpoint_url: str | None = Field(default=None, max_length=255)
    prefix: str | None = Field(default=None, max_length=512)
    names: list[str] = Field(default_factory=list, max_length=8)


class DeclaredIn(BaseModel):
    frappe_version: str = Field(max_length=32)
    apps: list[str] = Field(default_factory=list, max_length=40)


class MigrationIn(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    target_deployment_id: uuid.UUID
    target_site: str | None = Field(default=None, max_length=253)
    source_kind: str = "setup"
    source_deployment_id: uuid.UUID | None = None
    source_site: str | None = Field(default=None, max_length=253)
    source_address: str | None = Field(default=None, max_length=255)
    transfer: str | None = None
    s3: S3In | None = None
    s3_access_key_id: str | None = Field(default=None, max_length=128)
    s3_secret_access_key: str | None = Field(default=None, max_length=256)
    declared: DeclaredIn | None = None
    target_db_root_password: str | None = Field(default=None, max_length=256)
    notes: str | None = Field(default=None, max_length=4000)


class ApproveIn(BaseModel):
    check_run_id: uuid.UUID
    final: bool = False
    override_window: bool = False


class RollbackIn(BaseModel):
    lock_target: bool = True


class TickIn(BaseModel):
    item: str = Field(max_length=32)
    done: bool
    note: str | None = Field(default=None, max_length=500)


def _get(db, migration_id: uuid.UUID) -> SiteMigration:
    mig = db.get(SiteMigration, migration_id)
    if mig is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Migration not found")
    return mig


def _conflict(exc: migration.MigrationError) -> HTTPException:
    code = status.HTTP_403_FORBIDDEN if "Only an admin" in str(exc) else status.HTTP_409_CONFLICT
    return HTTPException(code, detail=str(exc))


@router.get("/migrations")
def list_migrations(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None, deployment_id: uuid.UUID | None = None):
    q = select(SiteMigration).order_by(SiteMigration.created_at.desc())
    if client_id:
        q = q.where(SiteMigration.client_id == client_id)
    if deployment_id:
        q = q.where((SiteMigration.target_deployment_id == deployment_id) | (SiteMigration.source_deployment_id == deployment_id))
    return [migration.summary(db, m) for m in db.scalars(q)]


@router.post("/migrations", status_code=status.HTTP_201_CREATED)
def create_migration(body: MigrationIn, user: CurrentUser, request: Request, db: DbSession):
    data = body.model_dump()
    try:
        mig = migration.create(db, user, data)
    except migration.MigrationError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    audit.record(db, AuditAction.MIGRATION_CREATED, actor=user, target_type="migration", target_id=str(mig.id),
                 details={"name": mig.name, "source_kind": mig.source_kind, "transfer": mig.transfer,
                          "source": str(mig.source_deployment_id) if mig.source_deployment_id else None,
                          "target": str(mig.target_deployment_id), "target_site": mig.target_site,
                          "own_s3_keys": bool(body.s3_access_key_id), "root_password_entered": bool(body.target_db_root_password)},
                 request=request)
    db.commit()
    db.refresh(mig)
    return migration.detail(db, mig)


@router.get("/migrations/{migration_id}")
def get_migration(migration_id: uuid.UUID, _: CurrentUser, db: DbSession):
    return migration.detail(db, _get(db, migration_id))


@router.delete("/migrations/{migration_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_migration(migration_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    mig = _get(db, migration_id)
    name = mig.name
    try:
        migration.delete(db, mig)
    except migration.MigrationError as exc:
        raise _conflict(exc) from None
    audit.record(db, AuditAction.MIGRATION_DELETED, actor=user, target_type="migration", target_id=str(migration_id),
                 details={"name": name}, request=request)
    db.commit()


def _queue(db, request, user, mig: SiteMigration, run: Run, approved: bool) -> RunOut:
    details = {"kind": run.kind.value, "migration": str(mig.id), "deployment": str(mig.target_deployment_id),
               "site_name": mig.target_site, **{k: v for k, v in (run.params or {}).items() if k != "migration_id"}}
    if approved:
        audit.record(db, AuditAction.RUN_APPROVED, actor=user, target_type="run", target_id=str(run.id),
                     details={**details, "plan": str(run.plan_run_id) if run.plan_run_id else None,
                              "production": migration.is_production(mig.target) or migration.is_production(mig.source)},
                     request=request)
    audit.record(db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id), details=details, request=request)
    db.commit()
    try:
        migration.queue(db, run)
    except migration.MigrationError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    db.refresh(run)
    return _out(db, run)


@router.post("/migrations/{migration_id}/check", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def start_check(migration_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Read-only compatibility check of both sites: the plan the migration's approval refers to."""
    mig = _get(db, migration_id)
    try:
        run = migration.start_check(db, mig, user)
    except migration.MigrationError as exc:
        raise _conflict(exc) from None
    return _queue(db, request, user, mig, run, approved=False)


@router.post("/migrations/{migration_id}/approve", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def approve(migration_id: uuid.UUID, body: ApproveIn, user: CurrentUser, request: Request, db: DbSession):
    """The approval gate: records who approved which check, when, and whether this is the final migration."""
    mig = _get(db, migration_id)
    check = db.get(Run, body.check_run_id)
    if check is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Check not found")
    try:
        run = migration.approve(db, mig, check, user, final=body.final, override_window=body.override_window)
    except migration.MigrationError as exc:
        raise _conflict(exc) from None
    return _queue(db, request, user, mig, run, approved=True)


@router.post("/migrations/{migration_id}/rollback", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def rollback(migration_id: uuid.UUID, body: RollbackIn, user: CurrentUser, request: Request, db: DbSession):
    mig = _get(db, migration_id)
    try:
        run = migration.start_rollback(db, mig, user, lock_target=body.lock_target)
    except migration.MigrationError as exc:
        raise _conflict(exc) from None
    return _queue(db, request, user, mig, run, approved=True)


@router.post("/migrations/{migration_id}/cutover")
def tick(migration_id: uuid.UUID, body: TickIn, user: CurrentUser, request: Request, db: DbSession):
    mig = _get(db, migration_id)
    try:
        migration.tick(mig, user, body.item, body.done, body.note)
    except migration.MigrationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    audit.record(db, AuditAction.MIGRATION_UPDATED, actor=user, target_type="migration", target_id=str(mig.id),
                 details={"cutover_item": body.item, "done": body.done}, request=request)
    db.commit()
    return migration.checklist(db, mig)


@router.get("/migrations/{migration_id}/dns")
def dns(migration_id: uuid.UUID, _: CurrentUser, db: DbSession):
    return migration.dns_check(_get(db, migration_id))
