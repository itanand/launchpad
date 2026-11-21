"""Phase 12: multi-cloud operations and optimisation. Entered price lists (Contabo, bare metal), right-sizing from
the monitoring agent, monthly utilisation trends kept past rollup retention, a disk forecast, the whole-environment
provider comparison, and the customer-facing monthly report for an existing (monitor-only) environment."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import AuditLog, Deployment, Environment, MetricRollup, MetricSample, ServerMonthlyUsage
from app.models.alerting import Incident
from app.models.pricing import PriceCatalog
from app.services import monitoring, monthly_report, optimize, pricing, trends
from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)

CONTABO_CSV = """sku,vcpu,ram_gb,monthly,disk_gb
Cloud VPS 10,4,8,5.50,75
Cloud VPS 20,6,12,9.00,100
Cloud VPS 30,8,24,16.50,200
Cloud VPS 40,12,48,30.00,250
"""


def rollups(db, server, days: int, cpu: float = 6.0, mem: float = 10.0, disk_start: float = 40.0, disk_per_day: float = 0.0,
            end: datetime = NOW):
    start = (end - timedelta(days=days)).replace(minute=0, second=0, microsecond=0)
    h = start
    while h < end.replace(minute=0, second=0, microsecond=0):
        day = (h - start).total_seconds() / 86400
        db.add(MetricRollup(server_id=server.id, hour=h, samples=60, cpu_avg=cpu, cpu_max=cpu * 2, mem_avg=mem, mem_max=mem + 5,
                            disk_max=disk_start + disk_per_day * day, net_rx_avg=40_000.0, net_tx_avg=20_000.0,
                            service_down={"redis": 2} if h.day == 5 and h.hour == 3 else {}))
        h += timedelta(hours=1)
    db.add(MetricSample(server_id=server.id, collected_at=end - timedelta(minutes=1), received_at=end, cpu_pct=cpu,
                        mem_used_pct=mem, mem_total_mb=32768, disk_used_pct=disk_start + disk_per_day * days, disk_total_gb=200,
                        services={}))
    db.commit()


@pytest.fixture
def existing_env(client, db, engineer, admin):
    """An existing client setup Launchpad didn't build, watched by the agent: 8 vCPU / 32 GB on Contabo, mostly idle."""
    h = auth_headers(client, engineer.email)
    dep = db.get(Deployment, uuid.UUID(ready_deployment(client, db, h, env="production")["id"]))
    dep.kind = "existing"
    s = dep.servers[0]
    s.vcpu, s.ram_gb, s.disk_gb = 8, 32, 200
    s.provider, s.region, s.monthly_cost_usd = "contabo", "EU", 16.5
    monitoring.register(db, s, None)
    db.commit()
    rollups(db, s, days=21, disk_per_day=0.5)
    # A cached AWS catalog, as if fetched from the Price List API.
    db.add(PriceCatalog(provider="aws", region="ap-south-1", status="ok", fetched_at=NOW, meta={"source": "test"}, storage={},
                        items=[{"sku": "m6i.xlarge", "vcpu": 4, "ram_gb": 16, "monthly": 140.16, "family": "General purpose",
                                "disk_included_gb": 0},
                               {"sku": "m6i.2xlarge", "vcpu": 8, "ram_gb": 32, "monthly": 280.32, "family": "General purpose",
                                "disk_included_gb": 0}]))
    db.commit()
    return {"h": h, "ah": auth_headers(client, admin.email), "dep": dep, "server": s}


# --------------------------------------------------------------------------- entered price lists


def test_entered_price_lists_admin_only_validated_and_audited(client, db, engineer, admin):
    eh, ah = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    body = {"provider": "contabo", "region": "EU", "source": "contabo.com/en/vps pricing page, 2026-11-19", "csv": CONTABO_CSV}
    assert client.put("/api/pricing/manual", json=body, headers=eh).status_code == 403
    r = client.put("/api/pricing/manual", json=body, headers=ah)
    assert r.status_code == 200, r.text
    assert [i["sku"] for i in r.json()["items"]][0] == "Cloud VPS 10" and r.json()["meta"]["manual"] is True
    assert not r.json()["stale"]
    # Bad input is refused with a reason.
    for bad in ({**body, "provider": "aws"}, {**body, "source": ""}, {**body, "csv": "x,1,2"},
                {**body, "csv": "a,1,2,3\na,1,2,3"}, {**body, "csv": "a,0,2,3"}):
        assert client.put("/api/pricing/manual", json=bad, headers=ah).status_code == 422, bad
    lists = client.get("/api/pricing/manual", headers=eh).json()
    assert lists["lists"][0]["provider"] == "contabo" and "bare_metal" in lists["providers"]
    assert db.scalar(select(AuditLog).where(AuditLog.action == "price_list.updated"))
    # Entered lists are never touched by the automatic refresh, and age out after 90 days.
    assert "contabo" not in pricing.regions(db)
    cat = pricing.catalog(db, "contabo", "EU")
    cat.fetched_at = datetime.now(UTC) - timedelta(days=91)
    db.commit()
    assert pricing.is_stale(cat)
    assert client.delete("/api/pricing/manual/contabo/EU", headers=ah).status_code == 204
    assert pricing.catalog(db, "contabo", "EU") is None


def test_hosting_accepts_contabo_and_bare_metal(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep = db.get(Deployment, uuid.UUID(ready_deployment(client, db, h)["id"]))
    sid = dep.servers[0].id
    assert client.patch(f"/api/servers/{sid}/hosting", json={"provider": "bare_metal", "monthly_cost_usd": 120}, headers=h).status_code == 200
    assert client.patch(f"/api/servers/{sid}/hosting", json={"provider": "contabo", "region": "EU"}, headers=h).status_code == 200
    assert client.patch(f"/api/servers/{sid}/hosting", json={"provider": "linode"}, headers=h).status_code == 422


def test_bare_metal_cost_must_be_entered(db, existing_env):
    s = existing_env["server"]
    s.provider, s.monthly_cost_usd = "bare_metal", None
    cost, basis = optimize.current_cost(s, [])
    assert cost is None and "colocation" in basis


# --------------------------------------------------------------------------- the defensible report (Done when)


def test_optimisation_report_for_an_existing_monitored_environment(client, db, existing_env, admin):
    ah = existing_env["ah"]
    client.put("/api/pricing/manual", json={"provider": "contabo", "region": "EU", "source": "Contabo price page, 2026-11-19",
                                             "csv": CONTABO_CSV}, headers=ah)
    rep = optimize.client_report(db, existing_env["dep"].client_id, now=NOW)
    s = rep["deployments"][0]["servers"][0]
    u, a, sv = s["usage"], s["analysis"], s["savings"]
    # Usage comes from the agent: 21 days of hourly data, no SSH usage run needed.
    assert u["source"] == "monitoring agent" and u["window_hours"] >= 21 * 24 - 1 and a["confidence"] == "high"
    assert u["cpu"]["avg"] == 6.0 and u["cpu"]["p95"] == 6.0 and u["cpu"]["max"] == 12.0
    assert u["net_kbps"]["avg"] == pytest.approx(58.59, abs=0.01)  # (40000 + 20000) B/s / 1024
    # Oversized, with the measurements and the rule in the notes; production floor respected (4 vCPU / 8 GB).
    assert "oversized_cpu" in a["flags"] and "oversized_ram" in a["flags"]
    assert a["recommended"] == {"vcpu": 4, "ram_gb": 8, "disk_gb": 200}
    assert any("CPU p95 6.0% of 8 vCPU" in n for n in a["notes"])
    # Same provider (Contabo, entered prices) and cheapest across everything priced.
    assert sv["current_monthly"] == 16.5 and sv["same_provider"]["sku"] == "Cloud VPS 10"
    assert sv["same_provider"]["saving"] == 11.0 and sv["cheapest"]["provider"] == "contabo"
    # The whole environment on each provider, cheapest first.
    provs = [(p["provider"], p["monthly"], p["entered"]) for p in rep["providers"]]
    assert provs[0] == ("contabo", 5.5, True) and provs[1][0] == "aws" and rep["providers"][1]["saving"] < 0
    md = optimize.to_markdown(rep, "Acme")
    assert "monitoring agent" in md and "The whole environment on each provider" in md and "entered" in md


# --------------------------------------------------------------------------- trends


def test_monthly_trends_outlive_rollup_retention(db, existing_env):
    s = existing_env["server"]
    rollups(db, s, days=40, cpu=30.0, end=NOW - timedelta(days=21))  # October and early November at 30%
    assert trends.refresh(db, NOW) >= 2          # this month and last month
    trends.compute_month(db, s.id, datetime(2026, 9, 1, tzinfo=UTC), NOW)  # an older month on demand
    db.commit()
    rows = {r["month"]: r for r in trends.months(db, s.id)}
    assert set(rows) == {"2026-09", "2026-10", "2026-11"}
    assert rows["2026-09"]["cpu_avg"] == 30.0 and 6.0 < rows["2026-10"]["cpu_avg"] < 30.0 and rows["2026-11"]["cpu_avg"] == 6.0
    assert rows["2026-11"]["service_down"] == {"redis": 2} and 0 < rows["2026-11"]["coverage_pct"] <= 100
    # Rollups purged after retention: the monthly rows stay.
    db.query(MetricRollup).delete()
    db.commit()
    assert len(trends.months(db, s.id)) == len(rows)
    assert db.scalar(select(ServerMonthlyUsage).where(ServerMonthlyUsage.server_id == s.id)) is not None
    # Hourly maintenance keeps them up to date.
    assert "monthly_rows" in monitoring.maintenance(db, NOW)


def test_disk_forecast(db, existing_env):
    f = trends.disk_forecast(db, existing_env["server"], NOW)
    # 0.5 points a day from 40%: about 50% now, 90% in ~80 days, 1.5% of 200 GB = ~30 GB/month.
    assert f["growth_pct_per_day"] == pytest.approx(0.5, abs=0.02)
    assert 75 <= f["days_to_90"] <= 85 and f["growth_gb_per_month"] == pytest.approx(30, abs=2)


def test_server_trends_endpoint(client, existing_env):
    r = client.get(f"/api/servers/{existing_env['server'].id}/trends", headers=existing_env["h"]).json()
    assert r["last_30_days"]["source"] == "monitoring agent" and "disk_forecast" in r


# --------------------------------------------------------------------------- monthly report


def test_monthly_report_for_the_client(client, db, existing_env):
    s, dep = existing_env["server"], existing_env["dep"]
    opened = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)
    db.add(Incident(fingerprint="cpu:server:x", rule="cpu", severity="critical", peak_severity="critical", status="resolved",
                    title="CPU 97% on erp-01", client_id=dep.client_id, deployment_id=dep.id, server_id=s.id, target=s.hostname,
                    opened_at=opened, last_seen_at=opened, acknowledged_at=opened + timedelta(minutes=6),
                    resolved_at=opened + timedelta(minutes=48), resolution="manual", evidence={}))
    db.commit()
    r = monthly_report.build(db, dep.client, datetime(2026, 11, 1, tzinfo=UTC), now=NOW)
    sm = r["summary"]
    assert r["period"]["label"] == "November 2026" and r["period"]["partial"]
    assert sm["incidents"] == 1 and sm["critical"] == 1
    assert sm["median_minutes_to_acknowledge"] == 6.0 and sm["median_minutes_to_resolve"] == 48.0
    assert sm["monthly_cost"] == 16.5 and sm["availability_pct"] > 0
    srv = r["servers"][0]
    assert srv["month"]["cpu_avg"] == 6.0 and srv["disk_forecast"]["days_to_90"] is not None
    assert any("more CPU than it uses" in x for x in r["recommendations"])
    assert any("disk at" in x for x in r["recommendations"])
    md = monthly_report.to_markdown(r)
    assert "# Monthly report:" in md and "## Incidents" in md and "CPU 97%" not in md  # titles stay internal; the 'What' is shown
    assert "203.0.113.10" not in md  # no IP addresses in a client-facing report
    pdf = monthly_report.to_pdf(r)
    assert pdf[:4] == b"%PDF"


def test_monthly_report_api_and_downloads(client, db, existing_env):
    h, cid = existing_env["h"], existing_env["dep"].client_id
    r = client.get(f"/api/clients/{cid}/monthly-report", params={"month": "2026-11"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["period"]["month"] == "2026-11" and len(r.json()["months"]) == 12
    assert client.get(f"/api/clients/{cid}/monthly-report", params={"month": "2026/11"}, headers=h).status_code == 422
    assert client.get(f"/api/clients/{cid}/monthly-report", params={"month": "2099-01"}, headers=h).status_code == 422
    md = client.get(f"/api/clients/{cid}/monthly-report.md", params={"month": "2026-11"}, headers=h)
    assert md.status_code == 200 and "attachment" in md.headers["content-disposition"]
    pdf = client.get(f"/api/clients/{cid}/monthly-report.pdf", params={"month": "2026-11"}, headers=h)
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    assert db.scalar(select(AuditLog).where(AuditLog.action == "report.downloaded"))


def test_production_floor_and_existing_kind(existing_env):
    assert existing_env["server"].environment == Environment.production and existing_env["dep"].kind == "existing"
