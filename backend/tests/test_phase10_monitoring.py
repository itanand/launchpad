"""Phase 10 monitoring architecture: registration, revocable tokens, ingestion, heartbeat,
configuration/retention, and agent install vars + the monitoring-only plan."""

import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.models import AuditLog, Deployment, MetricRollup, MetricSample, MonitoringAgent, Secret
from app.models.base import utcnow
from app.services import crypto, deploy, monitoring
from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment, runner  # noqa: F401  (fixture)


@pytest.fixture
def public_url(monkeypatch):
    monkeypatch.setattr(get_settings(), "launchpad_public_url", "https://launchpad.example.com")


def setup(client, db, h):
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    return dep_json, dep, dep.servers[0]


def token_of(db, server) -> str:
    s = db.scalar(select(Secret).where(Secret.name == f"monitoring_agent_token:{server.id}"))
    return crypto.decrypt(s.ciphertext)


def sample(**kw):
    return {"collected_at": utcnow().isoformat(), "cpu_pct": 12.5, "load1": 0.4, "mem_used_pct": 40.0, "mem_total_mb": 8000,
            "swap_used_pct": 0, "disk_used_pct": 30.0, "disk_total_gb": 80, "net_rx_bps": 1200, "net_tx_bps": 800,
            "services": {"mariadb": {"up": True, "version": "11.8.3"}, "redis": {"up": True, "instances": {"6379": True}},
                         "nginx": {"up": True}, "supervisor": {"up": False, "not_running": ["long-worker"]},
                         "unknown": {"up": True}}, **kw}


def report(client, token, samples, errors=()):
    return client.post("/api/agent/report", json={"agent_version": "1.0.0", "hostname": "erp-01", "samples": samples,
                                                  "errors": list(errors)}, headers={"Authorization": f"Bearer {token}"})


# --------------------------------------------------------------------------- registration + tokens


def test_register_report_heartbeat_and_status(client, db, engineer):
    h = auth_headers(client, engineer.email)
    _, _, server = setup(client, db, h)
    r = client.post(f"/api/servers/{server.id}/agent", headers=h)
    assert r.status_code == 201 and r.json()["health"]["state"] == "never"
    assert "lpa_" not in json.dumps(r.json()).replace(r.json()["agent"]["token_prefix"], "")  # only the prefix is shown
    token = token_of(db, server)
    assert token.startswith("lpa_") and r.json()["agent"]["token_prefix"] == token[:12]
    agent = db.scalar(select(MonitoringAgent))
    assert agent.token_hash != token and token not in agent.token_hash

    resp = report(client, token, [sample(), sample(collected_at=(utcnow() - timedelta(days=3)).isoformat()),
                                  sample(cpu_pct=250)], errors=["redis: timeout"])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["accepted"] == 1 and body["rejected"] == 2 and body["interval_seconds"] == 60
    view = client.get(f"/api/servers/{server.id}/agent", headers=h).json()
    assert view["health"] == {"state": "online", "collecting": True, "heartbeat_age_seconds": view["health"]["heartbeat_age_seconds"]}
    assert view["agent"]["agent_version"] == "1.0.0" and "redis: timeout" in view["agent"]["last_error"]
    assert view["latest"]["cpu_pct"] == 12.5
    assert set(view["latest"]["services"]) == {"mariadb", "redis", "nginx", "supervisor"}  # unknown keys dropped

    # Heartbeat without a valid sample: heartbeat moves, collection doesn't.
    db.expire_all()
    before = db.scalar(select(MonitoringAgent)).last_collection_at
    report(client, token, [])
    db.expire_all()
    a = db.scalar(select(MonitoringAgent))
    assert a.last_collection_at == before and a.last_heartbeat_at >= before


def test_rotate_and_revoke_invalidate_tokens(client, db, engineer):
    h = auth_headers(client, engineer.email)
    _, _, server = setup(client, db, h)
    client.post(f"/api/servers/{server.id}/agent", headers=h)
    old = token_of(db, server)
    assert client.post(f"/api/servers/{server.id}/agent/rotate", headers=h).status_code == 200
    db.expire_all()
    new = token_of(db, server)
    assert new != old
    assert report(client, old, [sample()]).status_code == 401
    assert report(client, new, [sample()]).status_code == 200
    assert client.post(f"/api/servers/{server.id}/agent/revoke", headers=h).json()["health"]["state"] == "revoked"
    assert report(client, new, [sample()]).status_code == 401
    assert client.post(f"/api/servers/{server.id}/agent/rotate", headers=h).status_code == 409
    # Re-registering issues a fresh token.
    client.post(f"/api/servers/{server.id}/agent", headers=h)
    db.expire_all()
    assert token_of(db, server) not in (old, new)
    actions = [a.action for a in db.scalars(select(AuditLog))]
    assert {"agent.registered", "agent.rotated", "agent.revoked"} <= set(actions)


def test_agent_endpoint_rejects_user_sessions_and_garbage(client, db, engineer):
    h = auth_headers(client, engineer.email)
    assert client.post("/api/agent/report", json={"samples": []}, headers=h).status_code == 401  # user JWT
    assert client.post("/api/agent/report", json={"samples": []}).status_code == 401
    assert client.post("/api/agent/report", json={}, headers={"Authorization": "Bearer lpa_nope"}).status_code == 401
    # An agent token can't reach user endpoints.
    _, _, server = setup(client, db, h)
    client.post(f"/api/servers/{server.id}/agent", headers=h)
    token = token_of(db, server)
    assert client.get("/api/monitoring/agents", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert report(client, token, [{"collected_at": "x"}] * 101).status_code == 422  # batch too large


def test_interval_comes_from_client_setting_and_is_validated(client, db, admin, engineer):
    h, ah = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    dep_json, _, server = setup(client, db, h)
    client.post(f"/api/servers/{server.id}/agent", headers=h)
    token = token_of(db, server)
    bad = client.put("/api/integrations", json={"client_id": dep_json["client_id"], "values": {"MONITORING_INTERVAL_SECONDS": "5"}}, headers=h)
    assert bad.status_code == 422 and "15 to 3600" in bad.json()["detail"]
    client.put("/api/integrations", json={"values": {"MONITORING_INTERVAL_SECONDS": "120"}}, headers=ah)
    assert report(client, token, [sample()]).json()["interval_seconds"] == 120
    client.put("/api/integrations", json={"client_id": dep_json["client_id"], "values": {"MONITORING_INTERVAL_SECONDS": "30"}}, headers=h)
    assert report(client, token, [sample()]).json()["interval_seconds"] == 30
    listed = client.get(f"/api/monitoring/agents?client_id={dep_json['client_id']}", headers=h).json()
    assert listed["servers"][0]["config"]["interval_seconds"] == 30


def test_status_thresholds():
    a = MonitoringAgent(status="active")
    now = utcnow()
    assert monitoring.status(None, 60)["state"] == "unregistered"
    assert monitoring.status(a, 60)["state"] == "never"
    a.last_heartbeat_at = now - timedelta(seconds=100)
    a.last_collection_at = now - timedelta(seconds=100)
    assert monitoring.status(a, 60, now) == {"state": "online", "collecting": True, "heartbeat_age_seconds": 100}
    a.last_heartbeat_at = now - timedelta(minutes=10)
    assert monitoring.status(a, 60, now)["state"] == "stale"
    a.last_heartbeat_at = now - timedelta(hours=1)
    assert monitoring.status(a, 60, now)["state"] == "offline"
    a.status = "revoked"
    assert monitoring.status(a, 60, now)["state"] == "revoked"


# --------------------------------------------------------------------------- history, rollups, retention


def test_rollup_history_and_per_client_retention(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep_json, _, server = setup(client, db, h)
    now = utcnow().replace(minute=30, second=0, microsecond=0)
    hour_ago = now - timedelta(hours=1)
    for i, cpu in enumerate((10.0, 30.0, 50.0)):
        db.add(MetricSample(server_id=server.id, collected_at=hour_ago.replace(minute=i * 10), cpu_pct=cpu, mem_used_pct=40.0,
                            disk_used_pct=20.0 + i, services={"redis": {"up": i != 1}}))
    old = now - timedelta(days=10)
    db.add(MetricSample(server_id=server.id, collected_at=old, cpu_pct=99.0, services={}))
    db.add(MetricRollup(server_id=server.id, hour=now - timedelta(days=100), samples=1, service_down={}))
    db.commit()

    result = monitoring.maintenance(db, now)
    assert result["rolled_up_hours"] == 1 and result["samples"] == 1 and result["rollups"] == 1
    r = db.scalar(select(MetricRollup))
    assert (r.samples, r.cpu_avg, r.cpu_max, r.disk_max, r.service_down) == (3, 30.0, 50.0, 22.0, {"redis": 1})
    assert monitoring.maintenance(db, now)["rolled_up_hours"] == 1  # idempotent
    assert db.scalar(select(func.count()).select_from(MetricRollup)) == 1

    raw = client.get(f"/api/servers/{server.id}/metrics?range=24h", headers=h).json()
    assert raw["resolution"] == "raw" and len(raw["points"]) == 3
    hourly = client.get(f"/api/servers/{server.id}/metrics?range=7d", headers=h).json()
    assert hourly["resolution"] == "hourly" and hourly["points"][0]["cpu_max"] == 50.0
    assert client.get(f"/api/servers/{server.id}/metrics?range=1y", headers=h).status_code == 422

    # Shorter retention for this client purges the hour-old raw samples once past 1 day.
    client.put("/api/integrations", json={"client_id": dep_json["client_id"], "values": {"MONITORING_RAW_RETENTION_DAYS": "1"}}, headers=h)
    db.expire_all()
    assert monitoring.purge(db, now + timedelta(days=2))["samples"] == 3


# --------------------------------------------------------------------------- install via Ansible


def test_install_vars_and_monitoring_only_plan(client, db, engineer, runner, public_url):  # noqa: F811
    h = auth_headers(client, engineer.email)
    dep_json, dep, server = setup(client, db, h)
    plan = client.post(f"/api/deployments/{dep_json['id']}/plan?scope=monitoring", headers=h)
    assert plan.status_code == 202, plan.text
    call = runner.calls[-1]
    assert call["tags"] == ["monitoring"]
    host = call["inventory"]["all"]["hosts"]["erp-01"]
    token = token_of(db, server)
    assert host["lp_agent_token"] == token and host["lp_agent_server_id"] == str(server.id)
    assert call["extravars"]["lp_agent_url"] == "https://launchpad.example.com"
    assert call["extravars"]["lp_agent_interval"] == 60
    p = client.get(f"/api/runs/{plan.json()['id']}", headers=h).json()
    assert token not in json.dumps(p)  # masked in logs/results
    statuses = {s["name"]: s["status"] for s in p["steps"]}
    assert statuses["MariaDB"] == "skipped" and statuses["Prepare & check OS"] == "succeeded"
    # Approval carries the scope to the install.
    ex = client.post(f"/api/runs/{p['id']}/approve", headers=h).json()
    assert runner.calls[-1]["tags"] == ["monitoring"] and runner.calls[-1]["check"] is False
    ex = client.get(f"/api/runs/{ex['id']}", headers=h).json()
    assert ex["start_at_step"] == p["start_at_step"] and ex["status"] == "succeeded"
    assert client.post(f"/api/deployments/{dep_json['id']}/plan?scope=bogus", headers=h).status_code == 422


def test_no_public_url_means_no_agent(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    dep_json, _, _ = setup(client, db, h)
    client.post(f"/api/deployments/{dep_json['id']}/plan", headers=h)
    assert runner.calls[-1]["extravars"]["lp_agent_url"] == ""
    assert "lp_agent_token" not in runner.calls[-1]["inventory"]["all"]["hosts"]["erp-01"]
    assert runner.calls[-1]["tags"] is None
    assert db.scalar(select(func.count()).select_from(MonitoringAgent)) == 0
