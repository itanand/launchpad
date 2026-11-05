"""Phase 9: usage parsing, rightsizing rules, savings, usage runs, optimization report."""

import uuid

from app.models import Deployment, Environment, PriceCatalog, RunStatus, Server
from app.services import optimize
from app.services.ansible_run import PlaybookOutcome
from app.services.pricing.providers import _item
from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment


def sar_text(days=7, cpu_idle=88.0, mem_used_frac=0.30, kbps=40.0, spike_every=0):
    """Synthetic `sadf -d` output in the shape usage.yml produces."""
    total_kb = 16 * 1024 * 1024
    out = []
    for d in range(days):
        out.append("@@cpu")
        out.append("# hostname;interval;timestamp;CPU;%user;%nice;%system;%iowait;%steal;%idle")
        for i in range(144):
            idle = 10.0 if spike_every and i % spike_every == 0 else cpu_idle
            out.append(f"erp-01;600;2026-10-{20 + d:02d} {i // 6:02d}:{(i % 6) * 10:02d}:01 UTC;-1;5;0;2;0;0;{idle}")
        out.append("@@mem")
        out.append("# hostname;interval;timestamp;kbmemfree;kbavail;kbmemused;%memused;kbbuffers;kbcached")
        for i in range(144):
            used = int(total_kb * 0.9)
            avail = int(total_kb * (1 - mem_used_frac))
            out.append(f"erp-01;600;2026-10-{20 + d:02d} {i // 6:02d}:{(i % 6) * 10:02d}:01 UTC;{total_kb - used};{avail};{used};90;0;0")
        out.append("@@net")
        out.append("# hostname;interval;timestamp;IFACE;rxpck/s;txpck/s;rxkB/s;txkB/s;rxcmp/s;txcmp/s;rxmcst/s;%ifutil")
        for i in range(144):
            out.append(f"erp-01;600;2026-10-{20 + d:02d} {i // 6:02d}:{(i % 6) * 10:02d}:01 UTC;eth0;1;1;{kbps / 2};{kbps / 2};0;0;0;0")
    return "\n".join(out)


NODE = "\n".join([
    'node_cpu_seconds_total{cpu="0",mode="idle"} 900', 'node_cpu_seconds_total{cpu="0",mode="user"} 100',
    "node_boot_time_seconds 1000", "node_time_seconds 87400",
    'node_network_receive_bytes_total{device="eth0"} 1048576', 'node_network_transmit_bytes_total{device="eth0"} 1048576',
    "node_memory_MemTotal_bytes 1000", "node_memory_MemAvailable_bytes 600",
    'node_filesystem_size_bytes{mountpoint="/",fstype="ext4"} 100', 'node_filesystem_avail_bytes{mountpoint="/",fstype="ext4"} 75',
])


def report(**kw):
    return {"vcpus": "8", "memtotal_mb": str(16 * 1024), "sar": sar_text(**kw), "node": NODE, "df": "85899345920 10737418240"}


def test_parse_and_summarize():
    u = optimize.summarize_usage(report())
    assert u["source"] == "sysstat" and u["window_days"] == 7
    assert u["cpu"]["avg"] == 12.0 and u["cpu"]["samples"] == 1008
    assert u["mem"]["p95"] == 30.0 and u["net_kbps"]["avg"] == 40.0
    assert u["disk_used_gb"] == 10.0 and u["node"]["cpu_avg_since_boot"] == 10.0
    assert u["node"]["mem_now"] == 40.0 and u["node"]["disk_used_pct"] == 25.0


def srv(env=Environment.staging, vcpu=8, ram=16, disk=80, **kw):
    return Server(hostname="erp-01", ssh_user="ubuntu", roles=["web", "app", "db"], vcpu=vcpu, ram_gb=ram, disk_gb=disk,
                  environment=env, **kw)


def test_oversized_server_gets_smaller_spec_with_reasons():
    a = optimize.analyze(srv(), optimize.summarize_usage(report()))
    assert {"oversized_cpu", "oversized_ram", "oversized_disk"} <= set(a["flags"])
    assert a["recommended"] == {"vcpu": 2, "ram_gb": 8, "disk_gb": 80}
    assert a["confidence"] == "high" and any("p95" in n for n in a["notes"])


def test_production_floor_and_spikes_respected():
    a = optimize.analyze(srv(env=Environment.production), optimize.summarize_usage(report()))
    assert a["recommended"]["vcpu"] >= 4 and a["recommended"]["ram_gb"] >= 8
    spiky = optimize.analyze(srv(), optimize.summarize_usage(report(spike_every=10)))  # p95 sees the 90% spikes
    assert "oversized_cpu" not in spiky["flags"]


def test_idle_undersized_and_insufficient_data():
    idle = optimize.analyze(srv(), optimize.summarize_usage(report(cpu_idle=99.0, kbps=1)))
    assert "idle" in idle["flags"]
    hot = optimize.analyze(srv(), optimize.summarize_usage(report(cpu_idle=5.0, mem_used_frac=0.95)))
    assert {"undersized_cpu", "undersized_ram"} <= set(hot["flags"]) and hot["recommended"] is None
    thin = optimize.analyze(srv(), optimize.summarize_usage({**report(), "sar": sar_text(days=0)}))
    assert thin["flags"] == ["insufficient_data"] and thin["recommended"] is None


def catalogs():
    aws = PriceCatalog(provider="aws", region="ap-south-1", status="ok", storage={}, meta={}, items=[
        _item("m6i.2xlarge", 8, 32, 280, "x"), _item("c6i.2xlarge", 8, 16, 250, "x"), _item("m6i.large", 2, 8, 70, "x")])
    hz = PriceCatalog(provider="hetzner", region="sin", status="ok", storage={}, meta={}, items=[_item("cx22", 2, 8, 12, "x")])
    return [aws, hz]


def test_savings_from_list_price_or_entered_cost():
    rec = optimize.analyze(srv(), optimize.summarize_usage(report()))
    s = optimize.savings(srv(provider="aws", region="ap-south-1", instance_type="c6i.2xlarge"), rec, catalogs())
    assert s["current_monthly"] == 250 and "list price" in s["current_basis"]
    assert s["same_provider"]["sku"] == "m6i.large" and s["same_provider"]["saving"] == 180
    assert s["cheapest"]["provider"] == "hetzner" and s["cheapest"]["saving"] == 238
    entered = optimize.savings(srv(monthly_cost_usd=300), rec, catalogs())
    assert entered["current_basis"] == "entered" and entered["same_provider"] is None and entered["cheapest"]["saving"] == 288
    unknown = optimize.savings(srv(), rec, catalogs())
    assert unknown["current_monthly"] is None and "unknown" in unknown["current_basis"]


class FakeUsageRunner:
    def __call__(self, playbook, inventory, private_key, *, extravars, on_event, timeout):
        assert playbook.endswith("usage.yml") and extravars["lp_usage_days"] == 14
        on_event({"event": "playbook_on_task_start", "event_data": {"task": optimize.REPORT_TASK}})
        on_event({"event": "runner_on_ok", "stdout": "big", "event_data": {"host": "erp-01", "task": optimize.REPORT_TASK,
                                                                         "res": {"msg": report()}}})
        return PlaybookOutcome()


def test_usage_run_and_client_report(client, db, engineer, monkeypatch):
    from app.db import SessionLocal
    from app.workers import tasks

    def enqueue(run_id):
        with SessionLocal() as s:
            from app.models import Run
            optimize.execute(s, s.get(Run, run_id), runner=FakeUsageRunner())
        return "t"

    monkeypatch.setattr(tasks, "enqueue_usage", enqueue)
    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h)
    # Preflight-ready deployments already have a client SSH key from client creation.
    r = client.post(f"/api/deployments/{dep_json['id']}/usage", headers=h)
    assert r.status_code == 202, r.text
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    db.refresh(dep)
    from app.models import Run
    run = db.get(Run, uuid.UUID(r.json()["id"]))
    assert run.status == RunStatus.succeeded and run.result["servers"][0]["usage"]["cpu"]["samples"] == 1008
    assert len(run.steps[0].log) < 2000  # the bulky raw samples aren't stored in the log

    for c in catalogs():
        db.add(c)
    db.commit()
    sid = dep.servers[0].id
    bad = client.patch(f"/api/servers/{sid}/hosting", json={"provider": "linode"}, headers=h)
    assert bad.status_code == 422
    ok = client.patch(f"/api/servers/{sid}/hosting", json={"provider": "aws", "region": "ap-south-1",
                                                            "instance_type": "c6i.2xlarge"}, headers=h)
    assert ok.status_code == 200
    client_id = dep_json["client_id"]
    rep = client.get(f"/api/clients/{client_id}/optimization", headers=h).json()
    server = rep["deployments"][0]["servers"][0]
    assert "oversized_cpu" in server["analysis"]["flags"]
    assert rep["totals"]["current"] == 250 and rep["totals"]["same_provider"] > 0
    md = client.get(f"/api/clients/{client_id}/optimization.md", headers=h).text
    assert md.startswith("# Cost optimization report") and "erp-01" in md and "save $" in md
