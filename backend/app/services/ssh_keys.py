"""Per-client ed25519 keys. Users never upload private keys; Launchpad generates them."""

import base64
import hashlib

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Client, Secret, SecretKind, User
from app.models.base import utcnow
from app.services import secrets

SECRET_NAME = "ssh_private_key"


def generate_keypair(comment: str) -> tuple[str, str]:
    """Return (private key in OpenSSH PEM format, public key line for authorized_keys)."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.OpenSSH,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    public = key.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH, format=serialization.PublicFormat.OpenSSH
    ).decode("ascii")
    return private, f"{public} {comment}"


def fingerprint(public_line: str) -> str:
    """OpenSSH-style SHA256 fingerprint, as shown by `ssh-keygen -lf`."""
    blob = base64.b64decode(public_line.split()[1])
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    return f"SHA256:{digest}"


def key_comment(client: Client) -> str:
    return f"launchpad-{client.code}"


def create_or_rotate(db: Session, client: Client, *, actor: User | None, request: Request | None = None) -> None:
    private, public = generate_keypair(key_comment(client))
    secrets.store(
        db,
        client_id=client.id,
        kind=SecretKind.ssh_private_key,
        name=SECRET_NAME,
        value=private,
        actor=actor,
        request=request,
    )
    client.ssh_public_key = public
    client.ssh_key_created_at = utcnow()


def private_key_secret(db: Session, client_id) -> Secret | None:
    return db.scalar(
        select(Secret).where(
            Secret.client_id == client_id,
            Secret.deployment_id.is_(None),
            Secret.kind == SecretKind.ssh_private_key,
            Secret.name == SECRET_NAME,
        )
    )
