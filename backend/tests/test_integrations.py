"""Integration settings: all clients (admin) and per client (any engineer), resolution and secrecy."""

import json
import uuid

from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Deployment, IntegrationSetting
from app.services import deploy, integrations, pricing
from tests.conftest import auth_headers
from tests.test_clients_deployments import make_client
from tests.test_deploy import ready_deployment


def setting(resp, key):
    return next(s for s in resp["settings"] if s["key"] == key)


def test_all_clients_settings_are_admin_only_and_secrets_never_returned(client, db, admin, engineer):
    eh, ah = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    body = {"values": {"ANTHROPIC_API_KEY": "sk-ant-global-secret-1", "PRICING_REGIONS": "aws=us-east-1"}}
    assert client.put("/api/integrations", json=body, headers=eh).status_code == 403
    r = client.put("/api/integrations", json=body, headers=ah)
    assert r.status_code == 200, r.text
    assert "sk-ant-global-secret-1" not in r.text
    got = client.get("/api/integrations", headers=eh).json()
    key = setting(got, "ANTHROPIC_API_KEY")
    assert key["set_here"] is True and key["value"] is None and key["secret"] is True
    assert setting(got, "PRICING_REGIONS")["value"] == "aws=us-east-1"
    row = db.scalar(select(IntegrationSetting).where(IntegrationSetting.key == "ANTHROPIC_API_KEY"))
    assert b"sk-ant-global-secret-1" not in row.ciphertext and "secret" not in repr(row)
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "integration.updated"))
    assert audit.details["keys"] == ["ANTHROPIC_API_KEY", "PRICING_REGIONS"]
    assert "sk-ant" not in json.dumps(audit.details)
    assert client.put("/api/integrations", json={"values": {"NOPE": "x"}}, headers=ah).status_code == 422


def test_client_value_overrides_all_clients_then_env(client, db, admin, engineer, monkeypatch):
    ah, eh = auth_headers(client, admin.email), auth_headers(client, engineer.email)
    c = make_client(client, eh)
    cid = uuid.UUID(c["id"])
    monkeypatch.setattr(get_settings(), "hcloud_token", "env-token")
    assert integrations.resolve(db, "HCLOUD_TOKEN", cid) == ("env-token", "env")
    client.put("/api/integrations", json={"values": {"HCLOUD_TOKEN": "global-token"}}, headers=ah)
    assert integrations.resolve(db, "HCLOUD_TOKEN", cid) == ("global-token", "all clients")
    db.commit()
    # An engineer can set the client's own value.
    r = client.put("/api/integrations", json={"client_id": c["id"], "values": {"HCLOUD_TOKEN": "client-token"}}, headers=eh)
    assert r.status_code == 200
    db.expire_all()
    assert integrations.resolve(db, "HCLOUD_TOKEN", cid) == ("client-token", "client")
    assert integrations.resolve(db, "HCLOUD_TOKEN", None) == ("global-token", "all clients")
    view = client.get(f"/api/integrations?client_id={c['id']}", headers=eh).json()
    hz = setting(view, "HCLOUD_TOKEN")
    assert hz["set_here"] and hz["inherited_from"] == "all clients"
    assert pricing.credentials(db, cid, "hetzner") == {"hcloud_token": "client-token"}
    # Clearing the client value falls back to all clients.
    client.put("/api/integrations", json={"client_id": c["id"], "values": {"HCLOUD_TOKEN": None}}, headers=eh)
    db.expire_all()
    assert integrations.resolve(db, "HCLOUD_TOKEN", cid)[1] == "all clients"
    db.commit()  # callers commit; the secret reads above were audited in this session
    accessed = db.scalars(select(AuditLog).where(AuditLog.action == "secret.accessed")).all()
    assert any(a.details.get("key") == "HCLOUD_TOKEN" for a in accessed)


def test_client_settings_reach_pricing_regions_and_monitoring(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h)
    cid = dep_json["client_id"]
    client.put("/api/integrations", json={"client_id": cid, "values": {
        "PRICING_REGIONS": "aws=eu-west-1,hetzner=fsn1", "MONITORING_SCRAPE_IPS": "10.9.9.9, 10.9.9.10"}}, headers=h)
    db.expire_all()
    assert pricing.regions(db, uuid.UUID(cid)) == {"aws": "eu-west-1", "hetzner": "fsn1"}
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    assert deploy.monitoring_ips(dep) == ["10.9.9.9", "10.9.9.10"]
    cats = client.get(f"/api/pricing/catalogs?client_id={cid}", headers=h).json()
    assert {c["region"] for c in cats} == {"eu-west-1", "fsn1"}


def test_intake_draft_uses_the_clients_anthropic_key(client, db, engineer, monkeypatch):
    from app.services import intake_ai

    seen = {}

    def fake_extract(text, client_factory=None, *, api_key="", model=""):
        seen.update(api_key=api_key, model=model)
        return {"data": {}, "assumptions": [], "missing": [], "model": model}

    monkeypatch.setattr(intake_ai, "extract", fake_extract)
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    client.put("/api/integrations", json={"client_id": c["id"], "values": {
        "ANTHROPIC_API_KEY": "sk-ant-client-key", "INTAKE_MODEL": "claude-opus-5-5"}}, headers=h)
    r = client.post("/api/intakes/extract", json={"text": "Notes about the client, 40 users.", "client_id": c["id"]}, headers=h)
    assert r.status_code == 200, r.text
    assert seen == {"api_key": "sk-ant-client-key", "model": "claude-opus-5-5"}
    assert "sk-ant-client-key" not in r.text
