import uuid

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import func, select

from app.core.deps import AdminUser, CurrentUser, DbSession
from app.models import Client, Deployment
from app.schemas.client import ClientCreate, ClientOut, ClientUpdate, SshKeyOut
from app.services import audit, ssh_keys
from app.services.audit import AuditAction

router = APIRouter(prefix="/clients", tags=["clients"])


def _out(client: Client, deployment_count: int) -> ClientOut:
    out = ClientOut.model_validate(client)
    out.deployment_count = deployment_count
    out.has_ssh_key = bool(client.ssh_public_key)
    return out


def get_client_or_404(db, client_id: uuid.UUID) -> Client:
    client = db.get(Client, client_id)
    if not client:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Client not found")
    return client


def _count(db, client_id: uuid.UUID) -> int:
    return db.scalar(select(func.count()).select_from(Deployment).where(Deployment.client_id == client_id)) or 0


@router.get("", response_model=list[ClientOut])
def list_clients(_: CurrentUser, db: DbSession):
    counts = (
        select(Deployment.client_id, func.count(Deployment.id).label("n"))
        .group_by(Deployment.client_id)
        .subquery()
    )
    rows = db.execute(
        select(Client, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.client_id == Client.id)
        .order_by(func.lower(Client.name))
    ).all()
    return [_out(c, n) for c, n in rows]


@router.post("", response_model=ClientOut, status_code=status.HTTP_201_CREATED)
def create_client(body: ClientCreate, user: CurrentUser, request: Request, db: DbSession):
    if db.scalar(select(Client).where(func.lower(Client.name) == body.name.lower())):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"A client named '{body.name}' already exists")
    if db.scalar(select(Client).where(Client.code == body.code)):
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"Client code '{body.code}' is already taken")
    client = Client(**body.model_dump(), created_by_id=user.id)
    db.add(client)
    db.flush()
    ssh_keys.create_or_rotate(db, client, actor=user, request=request)
    audit.record(
        db, AuditAction.CLIENT_CREATED, actor=user, target_type="client", target_id=str(client.id),
        details={"name": client.name, "code": client.code}, request=request,
    )
    db.commit()
    return _out(client, 0)


@router.get("/{client_id}", response_model=ClientOut)
def get_client(client_id: uuid.UUID, _: CurrentUser, db: DbSession):
    client = get_client_or_404(db, client_id)
    return _out(client, _count(db, client.id))


@router.patch("/{client_id}", response_model=ClientOut)
def update_client(client_id: uuid.UUID, body: ClientUpdate, user: CurrentUser, request: Request, db: DbSession):
    client = get_client_or_404(db, client_id)
    changes = body.model_dump(exclude_unset=True)
    if changes.get("name", "") is None:
        changes.pop("name")
    for k, v in changes.items():
        setattr(client, k, v)
    audit.record(
        db, AuditAction.CLIENT_UPDATED, actor=user, target_type="client", target_id=str(client.id),
        details={"fields": sorted(changes)}, request=request,
    )
    db.commit()
    return _out(client, _count(db, client.id))


def _key_out(client: Client) -> SshKeyOut:
    if not client.ssh_public_key:
        return SshKeyOut(exists=False)
    return SshKeyOut(
        exists=True,
        public_key=client.ssh_public_key,
        fingerprint=ssh_keys.fingerprint(client.ssh_public_key),
        comment=ssh_keys.key_comment(client),
        created_at=client.ssh_key_created_at,
    )


@router.get("/{client_id}/ssh-key", response_model=SshKeyOut)
def get_ssh_key(client_id: uuid.UUID, _: CurrentUser, db: DbSession):
    """Public key only. The private key never leaves the backend."""
    return _key_out(get_client_or_404(db, client_id))


@router.post("/{client_id}/ssh-key", response_model=SshKeyOut, status_code=status.HTTP_201_CREATED)
def generate_ssh_key(client_id: uuid.UUID, user: CurrentUser, request: Request, db: DbSession):
    """Create the key for a client that doesn't have one (e.g. created before Phase 3)."""
    client = get_client_or_404(db, client_id)
    if client.ssh_public_key:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This client already has a key. An admin can rotate it.")
    ssh_keys.create_or_rotate(db, client, actor=user, request=request)
    db.commit()
    return _key_out(client)


@router.post("/{client_id}/ssh-key/rotate", response_model=SshKeyOut)
def rotate_ssh_key(client_id: uuid.UUID, admin: AdminUser, request: Request, db: DbSession):
    """Replace the key. The old public key stops working once removed from the servers."""
    client = get_client_or_404(db, client_id)
    ssh_keys.create_or_rotate(db, client, actor=admin, request=request)
    db.commit()
    return _key_out(client)
