"""Phase 7: sizing rules, intake API, Claude-assisted extraction (fake client), wizard prefill."""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import AuditLog
from app.schemas.intake import IntakeSpec
from app.services import intake_ai, inventory, sizing
from tests.conftest import auth_headers
from tests.test_clients_deployments import make_client


def spec(**kw):
    base = {"total_users": 20, "concurrent_users": 10, "modules": ["accounting", "selling"], "data_volume_gb": 2,
            "yearly_growth_gb": 2, "background_jobs": "low"}
    return IntakeSpec(**{**base, **kw})


# --------------------------------------------------------------------------- rules


def test_small_client_gets_tier1_with_production_minimums():
    rec = sizing.recommend(spec())
    assert rec["recommended_tier"] == 1
    s = rec["tiers"]["1"]["servers"][0]
    assert s["roles"] == ["web", "app", "db"]
    assert (s["vcpu"], s["ram_gb"], s["disk_gb"]) >= (4, 8, 40)  # production recommendation
    assert any("concurrent users" in r for r in rec["reasons"])


def test_non_production_small_client_can_be_below_recommendation_but_above_minimum():
    s = sizing.recommend(spec(production=False))["tiers"]["1"]["servers"][0]
    assert s["vcpu"] >= 1 and s["ram_gb"] >= 2 and s["disk_gb"] >= 24
    assert s["vcpu"] < 4 or s["ram_gb"] < 8


def test_mid_size_gets_tier2_and_large_gets_tier3_with_several_app_servers():
    mid = sizing.recommend(spec(total_users=150, concurrent_users=60, modules=["accounting", "stock", "manufacturing"],
                                integrations=["Shopify", "Razorpay"], background_jobs="medium"))
    assert mid["recommended_tier"] == 2
    big = sizing.recommend(spec(total_users=2000, concurrent_users=400, background_jobs="high", data_volume_gb=300,
                                yearly_growth_gb=100))
    assert big["recommended_tier"] == 3
    app = next(s for s in big["tiers"]["3"]["servers"] if s["role"] == "app")
    assert app["count"] >= 2 and app["vcpu"] <= 16
    assert big["tiers"]["3"]["notes"]


def test_high_availability_forces_tier3_two_apps():
    rec = sizing.recommend(spec(high_availability=True))
    assert rec["recommended_tier"] == 3
    assert next(s for s in rec["tiers"]["3"]["servers"] if s["role"] == "app")["count"] == 2
    assert rec["warnings"]


def test_every_tier_layout_passes_inventory_validation():
    """The recommendation must always be a deployable inventory for each tier."""
    rec = sizing.recommend(spec(total_users=900, concurrent_users=300, high_availability=True))
    for tier in (1, 2, 3):
        data = sizing.wizard_prefill(rec, {"production": True}, tier)
        servers = []
        for i, s in enumerate(data["servers"]):
            servers.append({**s, "hostname": f"{s['hostname']}-{i}", "public_ip": f"203.0.113.{10 + i}",
                            "private_ip": f"10.0.0.{10 + i}"})
        doc = {"name": "x", "site_name": "erp.example.com", "frappe_version": "version-15", "tier": tier,
               "apps": data["apps"], "servers": servers, "backup": {"enabled": True, "s3_bucket": "bkt-1"}}
        _, result = inventory.validate_inventory(doc)
        assert result.valid, (tier, result.errors)


def test_apps_suggested_from_modules():
    assert sizing.suggested_apps(spec(modules=["hr", "payroll"])) == ["erpnext", "hrms"]
    assert "payments" in sizing.suggested_apps(spec(integrations=["Stripe payment gateway"]))


def test_intake_validation():
    with pytest.raises(ValueError):
        IntakeSpec(total_users=10, concurrent_users=20)


# --------------------------------------------------------------------------- API


def test_intake_create_list_and_prefill(client, engineer, db):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    body = {"client_id": c["id"], "name": "Initial sizing", "data": spec(total_users=150, concurrent_users=60).model_dump()}
    r = client.post("/api/intakes", json=body, headers=h)
    assert r.status_code == 201, r.text
    intake = r.json()
    assert intake["recommendation"]["recommended_tier"] == 2
    assert client.get(f"/api/intakes?client_id={c['id']}", headers=h).json()[0]["id"] == intake["id"]
    pre = client.get(f"/api/intakes/{intake['id']}/prefill", headers=h).json()
    assert pre["client_id"] == c["id"] and pre["data"]["tier"] == 2
    assert [s["roles"] for s in pre["data"]["servers"]] == [["web", "app"], ["db"]]
    pre3 = client.get(f"/api/intakes/{intake['id']}/prefill?tier=3", headers=h).json()
    assert pre3["data"]["tier"] == 3
    assert client.post("/api/intakes/preview", json=spec().model_dump(), headers=h).json()["recommended_tier"] == 1
    bad = client.post("/api/intakes", json={**body, "data": {"total_users": 5, "concurrent_users": 9}}, headers=h)
    assert bad.status_code == 422
    assert db.scalar(select(AuditLog).where(AuditLog.action == "intake.created"))


# --------------------------------------------------------------------------- Claude extraction


class FakeMessages:
    def __init__(self, reply=None, stop_reason="end_turn", exc=None):
        self.reply, self.stop_reason, self.exc, self.kwargs = reply, stop_reason, exc, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if self.exc:
            raise self.exc
        content = [SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=json.dumps(self.reply))]
        return SimpleNamespace(stop_reason=self.stop_reason, content=content, model="claude-opus-5-5")


def fake_client(messages):
    return lambda: SimpleNamespace(beta=SimpleNamespace(messages=messages))


REPLY = {
    "total_users": 120, "concurrent_users": 45, "modules": ["accounting", "stock", "not-a-module"],
    "integrations": ["Shopify"], "background_jobs": "medium", "data_volume_gb": 20, "yearly_growth_gb": None,
    "transactions_per_day": 800, "production": True, "high_availability": None,
    "assumptions": ["Concurrent users from 'about 45 in the office at once'"], "missing": ["yearly_growth_gb"],
}


def test_extract_builds_request_and_parses_draft():
    msgs = FakeMessages(REPLY)
    out = intake_ai.extract("Client has 120 staff, about 45 in office at once. password=hunter2xyz ...",
                            client_factory=fake_client(msgs))
    kw = msgs.kwargs
    assert kw["model"] == "claude-opus-5-5"
    assert kw["fallbacks"] == "default" and kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert "thinking" not in kw and "temperature" not in kw
    assert "hunter2xyz" not in kw["messages"][0]["content"]  # masked before sending
    assert out["data"]["total_users"] == 120 and out["data"]["modules"] == ["accounting", "stock"]
    assert out["missing"] == ["yearly_growth_gb"] and out["assumptions"]


def test_extract_handles_refusal_and_api_errors():
    with pytest.raises(intake_ai.IntakeAIError) as e:
        intake_ai.extract("some client notes here, long enough", client_factory=fake_client(FakeMessages(REPLY, "refusal")))
    assert e.value.status == 422
    import anthropic
    import httpx
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.AuthenticationError("bad key", response=httpx.Response(401, request=req), body=None)
    with pytest.raises(intake_ai.IntakeAIError) as e:
        intake_ai.extract("some client notes here, long enough", client_factory=fake_client(FakeMessages(exc=err)))
    assert e.value.status == 503 and "Anthropic API key" in str(e.value)


def test_extract_api_is_audited(client, engineer, db, monkeypatch):
    monkeypatch.setattr(intake_ai, "_client", fake_client(FakeMessages(REPLY)))
    monkeypatch.setattr(intake_ai.extract, "__defaults__", (fake_client(FakeMessages(REPLY)),))
    h = auth_headers(client, engineer.email)
    r = client.post("/api/intakes/extract", json={"text": "We have 120 users and use Shopify for orders."}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["concurrent_users"] == 45
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "intake.extracted"))
    assert entry and "Shopify" not in json.dumps(entry.details)  # the notes themselves aren't logged
