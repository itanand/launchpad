import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import select

from app.db import engine
from app.models import Base, Client, Deployment, Run, RunKind, RunStep, Secret, SecretKind, Server
from app.services import crypto


def test_migrations_match_models():
    """Fails if a model changed without a matching Alembic migration."""
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], f"Models and migrations differ: {diff}"


def test_full_object_graph_roundtrip(db, admin):
    client = Client(name="Acme Pvt Ltd", code="acme", created_by_id=admin.id)
    dep = Deployment(
        client=client,
        name="Acme production",
        site_name="erp.acme.example",
        frappe_version="version-15",
        tier=1,
        apps=[{"name": "erpnext"}],
    )
    dep.servers.append(Server(hostname="acme-erp-01", ssh_user="ubuntu", roles=["web", "app", "db"]))
    run = Run(deployment=dep, kind=RunKind.plan)
    run.steps.append(RunStep(position=1, name="common"))
    secret = Secret(
        client=client,
        kind=SecretKind.db_root_password,
        name="db_root",
        ciphertext=crypto.encrypt("s3cr3t"),
    )
    db.add_all([client, secret])
    db.commit()

    loaded = db.scalar(select(Deployment).where(Deployment.site_name == "erp.acme.example"))
    assert loaded.status.value == "draft"
    assert loaded.servers[0].ssh_port == 22
    assert loaded.servers[0].environment.value == "staging"
    assert loaded.runs[0].steps[0].status.value == "pending"

    stored = db.scalar(select(Secret))
    assert b"s3cr3t" not in stored.ciphertext
    assert crypto.decrypt(stored.ciphertext) == "s3cr3t"
    assert "s3cr3t" not in repr(stored)


def test_decrypt_with_bad_token_raises_clean_error():
    with pytest.raises(crypto.SecretDecryptionError):
        crypto.decrypt(b"not-a-valid-token")
