"""Projects and stages inside a client, and existing (monitor-only) client setups."""

import uuid

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import func, select

from app.api.clients import get_client_or_404
from app.api.deployments import get_deployment_or_404, to_out
from app.core.deps import CurrentUser, DbSession
from app.models import DEFAULT_STAGES, Deployment, DeploymentStatus, Environment, Project, ProjectStage, Server
from app.schemas.deployment import DeploymentOut
from app.schemas.project import AssignmentIn, ExistingSetupIn, ProjectIn, ProjectOut, ProjectUpdate, StageIn, StageOut, StageUpdate
from app.services import audit, existing
from app.services.audit import AuditAction

router = APIRouter(tags=["projects"])


def _counts(db, project_ids: list[uuid.UUID]) -> tuple[dict, dict]:
    if not project_ids:
        return {}, {}
    rows = db.execute(
        select(Deployment.project_id, Deployment.stage_id, func.count())
        .where(Deployment.project_id.in_(project_ids))
        .group_by(Deployment.project_id, Deployment.stage_id)
    ).all()
    by_project: dict = {}
    by_stage: dict = {}
    for pid, sid, n in rows:
        by_project[pid] = by_project.get(pid, 0) + n
        if sid:
            by_stage[sid] = n
    return by_project, by_stage


def _out(project: Project, by_project: dict, by_stage: dict) -> ProjectOut:
    return ProjectOut(
        id=project.id, client_id=project.client_id, name=project.name, description=project.description,
        created_at=project.created_at, setup_count=by_project.get(project.id, 0),
        stages=[StageOut(id=s.id, name=s.name, position=s.position, is_production=s.is_production,
                         setup_count=by_stage.get(s.id, 0)) for s in project.stages],
    )


def _project(db, project_id: uuid.UUID) -> Project:
    p = db.get(Project, project_id)
    if not p:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Project not found")
    return p


def _stage(db, stage_id: uuid.UUID) -> ProjectStage:
    s = db.get(ProjectStage, stage_id)
    if not s:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Stage not found")
    return s


def _one(db, project: Project) -> ProjectOut:
    db.refresh(project)
    return _out(project, *_counts(db, [project.id]))


# --------------------------------------------------------------------------- projects


@router.get("/clients/{client_id}/projects", response_model=list[ProjectOut])
def list_projects(client_id: uuid.UUID, _: CurrentUser, db: DbSession):
    client = get_client_or_404(db, client_id)
    projects = db.scalars(select(Project).where(Project.client_id == client.id).order_by(Project.name)).all()
    by_project, by_stage = _counts(db, [p.id for p in projects])
    return [_out(p, by_project, by_stage) for p in projects]


@router.post("/clients/{client_id}/projects", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
def create_project(client_id: uuid.UUID, body: ProjectIn, user: CurrentUser, request: Request, db: DbSession):
    client = get_client_or_404(db, client_id)
    if db.scalar(select(Project).where(Project.client_id == client.id, func.lower(Project.name) == body.name.lower())):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{client.name} already has a project called {body.name}")
    stages = [(s.name, s.is_production) for s in body.stages] if body.stages is not None else DEFAULT_STAGES
    project = Project(client_id=client.id, name=body.name, description=body.description, created_by_id=user.id)
    project.stages = [ProjectStage(name=n, is_production=prod, position=i) for i, (n, prod) in enumerate(stages)]
    db.add(project)
    db.flush()
    audit.record(db, AuditAction.PROJECT_CREATED, actor=user, target_type="project", target_id=str(project.id),
                 details={"client": client.code, "name": project.name, "stages": [n for n, _ in stages]}, request=request)
    db.commit()
    return _one(db, project)


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: uuid.UUID, body: ProjectUpdate, user: CurrentUser, request: Request, db: DbSession):
    project = _project(db, project_id)
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] and db.scalar(select(Project).where(
            Project.client_id == project.client_id, func.lower(Project.name) == changes["name"].lower(), Project.id != project.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"This client already has a project called {changes['name']}")
    for k, v in changes.items():
        if k == "name" and not v:
            continue
        setattr(project, k, v)
    audit.record(db, AuditAction.PROJECT_UPDATED, actor=user, target_type="project", target_id=str(project.id),
                 details={"fields": sorted(changes)}, request=request)
    db.commit()
    return _one(db, project)


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    project = _project(db, project_id)
    if db.scalar(select(func.count()).select_from(Deployment).where(Deployment.project_id == project.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Move or remove this project's setups first")
    audit.record(db, AuditAction.PROJECT_DELETED, actor=user, target_type="project", target_id=str(project.id),
                 details={"name": project.name}, request=request)
    db.delete(project)
    db.commit()


# --------------------------------------------------------------------------- stages


@router.post("/projects/{project_id}/stages", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
def add_stage(project_id: uuid.UUID, body: StageIn, user: CurrentUser, request: Request, db: DbSession):
    project = _project(db, project_id)
    if any(s.name.lower() == body.name.lower() for s in project.stages):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{project.name} already has a {body.name} stage")
    position = max((s.position for s in project.stages), default=-1) + 1
    stage = ProjectStage(project_id=project.id, name=body.name, is_production=body.is_production, position=position)
    db.add(stage)
    db.flush()
    audit.record(db, AuditAction.PROJECT_UPDATED, actor=user, target_type="project", target_id=str(project.id),
                 details={"stage_added": body.name, "production": body.is_production}, request=request)
    db.commit()
    return _one(db, project)


@router.patch("/stages/{stage_id}", response_model=ProjectOut)
def update_stage(stage_id: uuid.UUID, body: StageUpdate, user: CurrentUser, request: Request, db: DbSession):
    stage = _stage(db, stage_id)
    project = stage.project
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "name" in changes and any(s.id != stage.id and s.name.lower() == changes["name"].lower() for s in project.stages):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{project.name} already has a {changes['name']} stage")
    if "is_production" in changes and changes["is_production"] != stage.is_production and user.role.value != "admin":
        # Marking a stage production (or not) changes who may approve runs on its servers.
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can change whether a stage is production")
    for k, v in changes.items():
        setattr(stage, k, v)
    audit.record(db, AuditAction.PROJECT_UPDATED, actor=user, target_type="project", target_id=str(project.id),
                 details={"stage": str(stage.id), **changes}, request=request)
    db.commit()
    return _one(db, project)


@router.delete("/stages/{stage_id}", response_model=ProjectOut)
def delete_stage(stage_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    stage = _stage(db, stage_id)
    project = stage.project
    if db.scalar(select(func.count()).select_from(Deployment).where(Deployment.stage_id == stage.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"Move the setups in {stage.name} to another stage first")
    if stage.is_production and user.role.value != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can remove a production stage")
    audit.record(db, AuditAction.PROJECT_UPDATED, actor=user, target_type="project", target_id=str(project.id),
                 details={"stage_removed": stage.name}, request=request)
    db.delete(stage)
    db.commit()
    return _one(db, project)


# --------------------------------------------------------------------------- existing setups


def _check_stage(db, client_id: uuid.UUID, project_id: uuid.UUID | None, stage_id: uuid.UUID | None) -> tuple:
    if project_id is None:
        if stage_id is not None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Pick the project as well as the stage")
        return None, None
    project = _project(db, project_id)
    if project.client_id != client_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="That project belongs to another client")
    if stage_id is None:
        return project, None
    stage = _stage(db, stage_id)
    if stage.project_id != project.id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="That stage belongs to another project")
    return project, stage


def stage_environment(stage: ProjectStage | None) -> Environment:
    if stage is None:
        return Environment.staging
    if stage.is_production:
        return Environment.production
    return Environment.development if "dev" in stage.name.lower() else Environment.staging


@router.post("/existing-setups", response_model=DeploymentOut, status_code=status.HTTP_201_CREATED)
def create_existing_setup(body: ExistingSetupIn, user: CurrentUser, request: Request, db: DbSession):
    """Register a client's running setup for monitoring. Changes nothing on its servers."""
    client = get_client_or_404(db, body.client_id)
    project, stage = _check_stage(db, client.id, body.project_id, body.stage_id)
    if db.scalar(select(Deployment).where(Deployment.client_id == client.id, Deployment.site_name == body.site_name)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{client.name} already has a setup for {body.site_name}")
    servers = [s.model_dump(mode="json") for s in body.servers]
    env = stage_environment(stage)
    dep = Deployment(
        client_id=client.id, kind=existing.KIND, project_id=project.id, stage_id=stage.id if stage else None,
        name=body.name, site_name=body.site_name, frappe_version="unknown", tier=existing.tier_for(servers),
        apps=[], ssl_enabled=False, backup_config={"enabled": True, "frequency": body.backup_frequency},
        status=DeploymentStatus.validated, created_by_id=user.id,
        bench_user=body.bench_user, bench_path=body.bench_path,
    )
    dep.servers = [Server(**s, environment=env) for s in servers]
    db.add(dep)
    db.flush()
    audit.record(db, AuditAction.DEPLOYMENT_CREATED, actor=user, target_type="deployment", target_id=str(dep.id),
                 details={"kind": existing.KIND, "client": client.code, "project": project.name, "stage": stage.name if stage else None,
                          "site_name": dep.site_name, "servers": len(dep.servers)}, request=request)
    db.commit()
    db.refresh(dep)
    return to_out(db, dep)


@router.patch("/deployments/{deployment_id}/assignment", response_model=DeploymentOut)
def assign(deployment_id: uuid.UUID, body: AssignmentIn, user: CurrentUser, request: Request, db: DbSession):
    """Move a deployment to a project stage. For existing setups, also correct the bench location."""
    dep = get_deployment_or_404(db, deployment_id)
    changes = body.model_dump(exclude_unset=True)
    was_production = dep.stage is not None and dep.stage.is_production
    if "project_id" in changes or "stage_id" in changes:
        project, stage = _check_stage(db, dep.client_id, changes.get("project_id", dep.project_id), changes.get("stage_id"))
        now_production = stage is not None and stage.is_production
        if was_production != now_production and user.role.value != "admin":
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can move a setup into or out of a production stage")
        dep.project_id, dep.stage_id = (project.id if project else None), (stage.id if stage else None)
        if existing.is_existing(dep):
            for s in dep.servers:
                s.environment = stage_environment(stage)
    if "bench_user" in changes or "bench_path" in changes:
        if not existing.is_existing(dep):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The bench location is fixed for Launchpad installs")
        dep.bench_user = changes.get("bench_user", dep.bench_user)
        dep.bench_path = changes.get("bench_path", dep.bench_path)
        if dep.status not in (DeploymentStatus.validated, DeploymentStatus.draft):
            dep.status = DeploymentStatus.validated  # scan again before the next agent install
    audit.record(db, AuditAction.DEPLOYMENT_UPDATED, actor=user, target_type="deployment", target_id=str(dep.id),
                 details={k: str(v) if v is not None else None for k, v in changes.items()}, request=request)
    db.commit()
    db.refresh(dep)
    return to_out(db, dep)
