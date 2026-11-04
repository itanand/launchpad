"""The only place that reads or writes Secret plaintext. Every read is audited."""

import uuid

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Secret, SecretKind, User
from app.models.base import utcnow
from app.services import audit, crypto
from app.services.audit import AuditAction


def store(
    db: Session,
    *,
    client_id: uuid.UUID,
    kind: SecretKind,
    name: str,
    value: str,
    deployment_id: uuid.UUID | None = None,
    actor: User | None = None,
    request: Request | None = None,
) -> Secret:
    """Create or replace the secret identified by (client, deployment, kind, name)."""
    existing = db.scalar(
        select(Secret).where(
            Secret.client_id == client_id,
            Secret.deployment_id.is_(None) if deployment_id is None else Secret.deployment_id == deployment_id,
            Secret.kind == kind,
            Secret.name == name,
        )
    )
    if existing:
        existing.ciphertext = crypto.encrypt(value)
        existing.rotated_at = utcnow()
        secret, action = existing, AuditAction.SECRET_ROTATED
    else:
        secret = Secret(
            client_id=client_id,
            deployment_id=deployment_id,
            kind=kind,
            name=name,
            ciphertext=crypto.encrypt(value),
            created_by_id=actor.id if actor else None,
        )
        db.add(secret)
        db.flush()
        action = AuditAction.SECRET_CREATED
    audit.record(
        db, action, actor=actor, target_type="secret", target_id=str(secret.id),
        details={"kind": kind.value, "name": name}, request=request,
    )
    return secret


def read(db: Session, secret: Secret, *, purpose: str, actor: User | None = None) -> str:
    """Decrypt a secret for internal use (never for API responses). Audited."""
    audit.record(
        db, AuditAction.SECRET_ACCESSED, actor=actor, target_type="secret", target_id=str(secret.id),
        details={"kind": secret.kind.value, "name": secret.name, "purpose": purpose},
    )
    return crypto.decrypt(secret.ciphertext)
