from sqlalchemy import select

from app.models import AuditLog, Secret
from app.services import crypto
from tests.conftest import auth_headers
from tests.test_inventory import inv, tier2, tier3


def make_client(client, headers, name="Acme Pvt Ltd", code="acme"):
    resp = client.post("/api/clients", json={"name": name, "code": code, "contact_email": ""}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_clients_create_list_and_conflicts(client, engineer):
    h = auth_headers(client, engineer.email)
    created = make_client(client, h)
    assert created["code"] == "acme" and created["deployment_count"] == 0

    assert client.post("/api/clients", json={"name": "acme pvt ltd", "code": "other"}, headers=h).status_code == 409
    assert client.post("/api/clients", json={"name": "Other", "code": "acme"}, headers=h).status_code == 409
    resp = client.post("/api/clients", json={"name": "Other", "code": "Bad Code!"}, headers=h)
    assert resp.status_code == 422

    listed = client.get("/api/clients", headers=h).json()
    assert [c["name"] for c in listed] == ["Acme Pvt Ltd"]


def test_clients_require_login(client):
    assert client.get("/api/clients").status_code == 401


def test_meta_lists_versions_from_versions_yml(client, engineer):
    h = auth_headers(client, engineer.email)
    meta = client.get("/api/meta", headers=h).json()
    assert [v["value"] for v in meta["frappe_versions"]] == ["version-15", "version-16"]
    assert meta["minimums"] == {"vcpu": 1, "ram_gb": 2, "disk_gb": 24}


def test_validate_endpoint(client, engineer):
    h = auth_headers(client, engineer.email)
    ok = client.post("/api/inventory/validate", json=inv(), headers=h).json()
    assert ok["valid"] is True
    bad = client.post("/api/inventory/validate", json=inv(tier=2), headers=h).json()
    assert bad["valid"] is False
    assert "Tier 2 needs 2 servers" in bad["errors"][0]["message"]


def test_create_deployment_for_each_tier(client, db, engineer):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    for tier, servers, site in ((1, None, "t1.acme.example"), (2, tier2(), "t2.acme.example"), (3, tier3(), "t3.acme.example")):
        body = {**inv(tier, servers, site_name=site), "client_id": c["id"]}
        resp = client.post("/api/deployments", json=body, headers=h)
        assert resp.status_code == 201, resp.text
        dep = resp.json()
        assert dep["tier"] == tier and dep["status"] == "validated"
        assert dep["client_name"] == "Acme Pvt Ltd"
        assert len(dep["servers"]) == len(servers or [1])

    listed = client.get(f"/api/deployments?client_id={c['id']}", headers=h).json()
    assert len(listed) == 3
    assert client.get(f"/api/clients/{c['id']}", headers=h).json()["deployment_count"] == 3


def test_invalid_deployment_rejected_and_not_saved(client, engineer):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    bad = inv(servers=[{"hostname": "x", "public_ip": "203.0.113.1", "roles": ["web", "app", "db"], "vcpu": 1, "ram_gb": 1, "disk_gb": 10}])
    resp = client.post("/api/deployments", json={**bad, "client_id": c["id"]}, headers=h)
    assert resp.status_code == 422
    body = resp.json()
    assert body["detail"] == "The inventory has errors"
    assert {e["loc"] for e in body["errors"]} == {"servers[0].ram_gb", "servers[0].disk_gb"}
    assert client.get("/api/deployments", headers=h).json() == []


def test_duplicate_site_for_client_conflicts(client, engineer):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    body = {**inv(), "client_id": c["id"]}
    assert client.post("/api/deployments", json=body, headers=h).status_code == 201
    assert client.post("/api/deployments", json=body, headers=h).status_code == 409


def test_backup_credentials_encrypted_never_returned(client, db, engineer):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    body = {
        **inv(),
        "client_id": c["id"],
        "backup_credentials": {"access_key_id": "AKIAEXAMPLEKEY", "secret_access_key": "super-secret-value"},
    }
    resp = client.post("/api/deployments", json=body, headers=h)
    assert resp.status_code == 201, resp.text
    assert "super-secret-value" not in resp.text and "AKIAEXAMPLEKEY" not in resp.text
    assert resp.json()["has_backup_credentials"] is True

    got = client.get(f"/api/deployments/{resp.json()['id']}", headers=h)
    assert "super-secret-value" not in got.text

    stored = db.scalars(select(Secret).where(Secret.deployment_id.is_not(None))).all()
    assert len(stored) == 2
    assert all(b"super-secret-value" not in s.ciphertext for s in stored)
    assert "super-secret-value" in {crypto.decrypt(s.ciphertext) for s in stored}

    audit_text = str([(a.action, a.details) for a in db.scalars(select(AuditLog))])
    assert "super-secret-value" not in audit_text and "secret.created" in audit_text


def test_delete_deployment(client, engineer):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    dep = client.post("/api/deployments", json={**inv(), "client_id": c["id"]}, headers=h).json()
    assert client.delete(f"/api/deployments/{dep['id']}", headers=h).status_code == 204
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).status_code == 404


def test_upload_and_template_endpoints(client, engineer):
    h = auth_headers(client, engineer.email)
    resp = client.get("/api/templates/tier2.yaml", headers=h)
    assert resp.status_code == 200 and "tier: 2" in resp.text
    assert client.get("/api/templates/../.env", headers=h).status_code == 404
    assert client.get("/api/templates/tier9.yaml", headers=h).status_code == 404

    up = client.post("/api/inventory/parse", files={"file": ("tier2.yaml", resp.content, "application/yaml")}, headers=h)
    assert up.status_code == 200
    assert up.json()["data"]["tier"] == 2

    bad = client.post("/api/inventory/parse", files={"file": ("x.txt", b"nope", "text/plain")}, headers=h)
    assert bad.status_code == 400 and "Upload a .yaml" in bad.json()["detail"]
