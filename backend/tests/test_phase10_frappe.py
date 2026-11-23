"""Phase 10 Frappe-specific monitoring: the probe (against fake frappe/rq modules), the agent's
handling of its output, ingestion, version tracking, health rules and the API."""

import importlib.util
import io
import json
import sys
import types
import uuid
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.models import Deployment, FrappeBench, FrappeSample, FrappeSite, FrappeVersionEvent, Secret
from app.models.base import utcnow
from app.services import crypto
from app.services import frappe_monitoring as fm
from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment

FILES = Path(get_settings().ansible_dir) / "roles" / "monitoring" / "files"


def load(name):
    spec = importlib.util.spec_from_file_location(name, FILES / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


probe = load("lp_frappe_probe")
agent = load("lp_agent")
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc)
counted: list = []


# --------------------------------------------------------------------------- probe (fake frappe + rq)


class FakeJob:
    def __init__(self, jid, method, started=None, ended=None, exc=None, site="erp.acme.example"):
        self.id, self.kwargs, self.func_name = jid, {"method": method, "site": site}, "frappe.utils.background_jobs.execute_job"
        self.started_at, self.ended_at, self.enqueued_at, self.exc_info = started, ended, started, exc


class FakeRegistry:
    def __init__(self, ids):
        self.ids = ids
        self.count = len(ids)

    def get_job_ids(self, start=0, end=-1):
        return self.ids[start:] if end == -1 else self.ids[start:end + 1]


class FakeQueue:
    def __init__(self, name, queued, started, failed, jobs):
        self.name, self.count, self._s, self._f, self._jobs = name, queued, started, failed, jobs

    def fetch_job(self, jid):
        return self._jobs.get(jid)


def install_fakes(monkeypatch, tmp_path):
    sites = tmp_path / "sites"
    for s in ("erp.acme.example", "broken.acme.example"):
        (sites / s).mkdir(parents=True)
        (sites / s / "site_config.json").write_text("{}")
    (sites / "assets").mkdir()
    long_job = FakeJob("j1", "erpnext.stock.reposting", started=NOW - timedelta(minutes=25))
    short_job = FakeJob("j2", "frappe.email.queue.flush", started=NOW - timedelta(minutes=1))
    failed_job = FakeJob("j3", "custom.sync_orders", ended=NOW - timedelta(minutes=5),
                         exc="Traceback (most recent call last):\n  File x\nConnectionError: shopify timed out\n")
    queues = [FakeQueue("home-frappe-frappe-bench:long", 7, ["j1"], ["j3"], {"j1": long_job, "j3": failed_job}),
              FakeQueue("home-frappe-frappe-bench:short", 2, ["j2"], [], {"j2": short_job})]
    current = {"site": None}
    counted.clear()

    def init(site, sites_path):
        current["site"] = site

    def connect():
        if current["site"] == "broken.acme.example":
            raise RuntimeError("Access denied for user 'x'@'localhost'")

    def count(doctype, filters):
        counted.append(filters)
        return {"Error Log": 3 if ">=" in str(filters) and "1 hour" not in str(filters) else 0, "Scheduled Job Log": 1}[doctype]

    frappe = types.ModuleType("frappe")
    frappe.init, frappe.connect, frappe.destroy = init, connect, lambda: None
    frappe.get_installed_apps = lambda: ["frappe", "erpnext", "hrms"]
    frappe.conf = {"maintenance_mode": 0}
    # Site-local (Asia/Kolkata, UTC+5:30) naive timestamps, as Frappe stores them.
    frappe.db = SimpleNamespace(sql=lambda q: [[datetime(2026, 11, 5, 17, 25)]], count=count)

    def get_all(doctype, **kw):
        if doctype == "Error Log":
            return [SimpleNamespace(name="e1", creation=datetime(2026, 11, 5, 17, 20), method="frappe.handler",
                                    error="Traceback...\nValidationError: Item ITM-1 not found")]
        return [SimpleNamespace(scheduled_job_type="daily_backup", creation=datetime(2026, 11, 5, 7, 30), details="x\nOSError: disk full")]

    frappe.get_all = get_all
    utils = types.ModuleType("frappe.utils")
    utils.get_system_timezone = lambda: "Asia/Kolkata"
    change_log = types.ModuleType("frappe.utils.change_log")
    change_log.get_versions = lambda: {"frappe": {"version": "15.48.0", "branch": "version-15"},
                                       "erpnext": {"version": "15.42.1", "branch": "version-15"},
                                       "hrms": {"version": "15.30.0", "branch": "version-15"}}
    scheduler = types.ModuleType("frappe.utils.scheduler")
    scheduler.is_scheduler_disabled = lambda: False
    scheduler.is_scheduler_inactive = lambda: False
    bg = types.ModuleType("frappe.utils.background_jobs")
    bg.get_redis_conn = lambda: "conn"
    rq = types.ModuleType("rq")
    rq.Queue = SimpleNamespace(all=lambda connection: queues)
    worker = SimpleNamespace(name="w1", get_state=lambda: "busy", queues=[SimpleNamespace(name="long")],
                             get_current_job=lambda: long_job, last_heartbeat=NOW, successful_job_count=10, failed_job_count=1)
    rq.Worker = SimpleNamespace(all=lambda connection: [worker])
    registry = types.ModuleType("rq.registry")
    registry.StartedJobRegistry = lambda queue: FakeRegistry(queue._s)
    registry.FailedJobRegistry = lambda queue: FakeRegistry(queue._f)
    for name, mod in {"frappe": frappe, "frappe.utils": utils, "frappe.utils.change_log": change_log,
                      "frappe.utils.scheduler": scheduler, "frappe.utils.background_jobs": bg, "rq": rq, "rq.registry": registry}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(probe, "BENCH", str(tmp_path))
    monkeypatch.chdir(tmp_path)


def run_probe(monkeypatch, tmp_path):
    install_fakes(monkeypatch, tmp_path)
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert probe.main(now=NOW) == 0
    return json.loads(buf.getvalue().strip().splitlines()[-1])


def test_probe_reports_sites_versions_scheduler_errors_and_rq(monkeypatch, tmp_path):
    out = run_probe(monkeypatch, tmp_path)
    sites = {s["site"]: s for s in out["sites"]}
    assert set(sites) == {"erp.acme.example", "broken.acme.example"}  # 'assets' isn't a site
    good = sites["erp.acme.example"]
    assert [a["app"] for a in good["apps"]] == ["frappe", "erpnext", "hrms"] and good["apps"][1]["version"] == "15.42.1"
    # 17:25 in Asia/Kolkata is 11:55 UTC: five minutes before NOW, not five and a half hours.
    assert good["time_zone"] == "Asia/Kolkata"
    assert good["scheduler"]["disabled"] is False and good["scheduler"]["last_run_at"] == "2026-11-05T11:55:00+00:00"
    assert good["error_log"]["latest"][0]["at"] == "2026-11-05T11:50:00+00:00"
    assert good["error_log"]["latest"][0]["error"] == "ValidationError: Item ITM-1 not found"
    assert good["scheduled_job_failures"]["latest"][0] == {"job": "daily_backup", "at": "2026-11-05T02:00:00+00:00", "error": "OSError: disk full"}
    # The "last hour" filter is in site-local time too.
    assert counted[0] == {"creation": [">=", datetime(2026, 11, 5, 16, 30)]}  # 11:00 UTC
    assert "Access denied" in sites["broken.acme.example"]["errors"][0]
    q = {x["name"].split(":")[-1]: x for x in out["queues"]}
    assert q["long"] == {"name": "home-frappe-frappe-bench:long", "queued": 7, "running": 1, "failed": 1}
    assert [j["method"] for j in out["long_running"]] == ["erpnext.stock.reposting"]  # the 1-min job isn't long
    assert out["long_running"][0]["running_seconds"] == 1500
    assert out["failed_jobs"][0]["error"] == "ConnectionError: shopify timed out"
    assert out["workers"][0]["state"] == "busy" and out["workers"][0]["current_job"] == "erpnext.stock.reposting"


def test_agent_parses_probe_output():
    assert agent.parse_probe_output(0, 'Warning: x\n{"sites": [], "errors": []}\n') == {"sites": [], "errors": []}
    bad = agent.parse_probe_output(1, "", "ModuleNotFoundError: No module named 'frappe'")
    assert "exit 1" in bad["errors"][0] and "frappe" in bad["errors"][0]
    assert agent.VERSION == "1.3.0"  # 1.3.0: sends the hourly security facts (Phase 19D)


# --------------------------------------------------------------------------- ingestion + health + API


def setup_agent(client, db, h):
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    server = dep.servers[0]
    client.post(f"/api/servers/{server.id}/agent", headers=h)
    s = db.scalar(select(Secret).where(Secret.name == f"monitoring_agent_token:{server.id}"))
    return dep_json, server, crypto.decrypt(s.ciphertext)


def probe_payload(**over):
    now = utcnow()
    p = {
        "probe_version": "1.0.0", "collected_at": now.isoformat(),
        "sites": [{"site": "erp.acme.example", "apps": [{"app": "frappe", "version": "15.48.0", "branch": "version-15"},
                                                       {"app": "erpnext", "version": "15.42.1", "branch": "version-15"}],
                   "scheduler": {"disabled": False, "inactive": False, "last_run_at": (now - timedelta(minutes=2)).isoformat()},
                   "error_log": {"last_hour": 2, "last_day": 9, "latest": [{"name": "e1", "at": now.isoformat(), "method": "x",
                                                                           "error": "OperationalError: password=hunter2secret rejected"}]},
                   "scheduled_job_failures": {"last_day": 0, "latest": []}}],
        "queues": [{"name": "bench:default", "queued": 150, "running": 1, "failed": 3}],
        "workers": [{"name": "w1", "state": "idle", "queues": ["default"]}, {"name": "w2", "state": "busy", "queues": ["long"]}],
        "failed_jobs": [{"id": "j3", "queue": "bench:default", "method": "custom.sync", "error": "ConnectionError"}],
        "long_running": [],
        "errors": [],
    }
    p.update(over)
    return p


def post(client, token, frappe=None, samples=()):
    body = {"agent_version": "1.1.0", "hostname": "erp-01", "samples": list(samples)}
    if frappe is not None:
        body["frappe"] = frappe
    return client.post("/api/agent/report", json=body, headers={"Authorization": f"Bearer {token}"})


def test_ingest_health_versions_and_api(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep_json, server, token = setup_agent(client, db, h)
    r = post(client, token, probe_payload())
    assert r.status_code == 200, r.text
    assert r.json()["frappe_interval_seconds"] == 300
    site = db.scalar(select(FrappeSite))
    assert site.site_name == "erp.acme.example" and site.frappe_version == "15.48.0" and site.erpnext_version == "15.42.1"
    assert "hunter2secret" not in json.dumps(site.error_log)  # masked
    bench = db.scalar(select(FrappeBench))
    checks = {c["id"]: c for c in fm.bench_checks(bench, 300)}
    assert checks["backlog"]["status"] == "warn" and "150 jobs" in checks["backlog"]["detail"]
    assert checks["workers"]["status"] == "ok" and checks["failed_jobs"]["status"] == "warn"
    sc = {c["id"]: c for c in fm.site_checks(site)}
    assert sc["scheduler"]["status"] == "ok" and sc["errors"]["status"] == "warn"
    assert db.scalar(select(func.count()).select_from(FrappeVersionEvent)) == 0  # first sighting isn't a change

    # Upgrade ERPNext, install HR, stop workers, stall the scheduler.
    old = (utcnow() - timedelta(hours=2)).isoformat()
    p2 = probe_payload(workers=[], queues=[{"name": "bench:default", "queued": 900, "running": 0, "failed": 0}])
    p2["sites"][0]["apps"] = [{"app": "frappe", "version": "15.48.0"}, {"app": "erpnext", "version": "15.43.0"},
                              {"app": "hrms", "version": "15.30.0"}]
    p2["sites"][0]["scheduler"]["last_run_at"] = old
    post(client, token, p2)
    db.expire_all()
    ev = {e.app: e for e in db.scalars(select(FrappeVersionEvent))}
    assert ev["erpnext"].note == "upgraded" and (ev["erpnext"].old_version, ev["erpnext"].new_version) == ("15.42.1", "15.43.0")
    assert ev["hrms"].note == "installed"
    view = client.get("/api/monitoring/frappe", headers=h).json()["deployments"][0]
    s = view["sites"][0]
    assert s["status"] == "fail" and s["erpnext_version"] == "15.43.0"
    ids = {c["id"]: c["status"] for c in s["checks"]}
    assert ids["scheduler"] == "fail" and ids["workers"] == "fail" and ids["backlog"] == "fail"
    detail = client.get(f"/api/servers/{server.id}/frappe", headers=h).json()
    assert len(detail["history"]) == 2 and detail["history"][-1]["queued"] == 900
    assert {e["app"] for e in detail["version_events"]} == {"erpnext", "hrms"}

    # A site that failed to connect keeps its last known apps and reports the error.
    p3 = probe_payload()
    p3["sites"] = [{"site": "erp.acme.example", "errors": ["connect: Access denied"]}]
    post(client, token, p3)
    db.expire_all()
    site = db.scalar(select(FrappeSite))
    assert [a["app"] for a in site.apps] == ["frappe", "erpnext", "hrms"] and site.errors == ["connect: Access denied"]

    # Bad probe data doesn't lose the system sample; it's noted on the agent.
    r = post(client, token, {"sites": "nope"}, samples=[{"collected_at": utcnow().isoformat(), "cpu_pct": 5}])
    assert r.status_code == 200 and r.json()["accepted"] == 1
    a = client.get(f"/api/servers/{server.id}/agent", headers=h).json()["agent"]
    assert "Bad Frappe probe report" in a["last_error"]


def test_scheduler_and_freshness_rules():
    now = utcnow()
    site = FrappeSite(site_name="s", scheduler={"maintenance_mode": True}, error_log={"last_hour": 60, "last_day": 60})
    sc = {c["id"]: c["status"] for c in fm.site_checks(site, now)}
    assert sc == {"scheduler": "warn", "errors": "fail"}
    site.scheduler = {"disabled": True}
    assert fm.site_checks(site, now)[0]["status"] == "fail" and "enable-scheduler" in fm.site_checks(site, now)[0]["detail"]
    assert fm.bench_checks(None, 300)[0]["status"] == "unknown"
    b = FrappeBench(collected_at=now - timedelta(minutes=30), workers=[{"name": "w", "state": "suspended"}], queues=[], long_running=[], errors=[])
    bc = {c["id"]: c["status"] for c in fm.bench_checks(b, 300, now)}
    assert bc["freshness"] == "warn" and bc["workers"] == "warn"
    assert fm.change_note("15.9.0", "15.10.0") == "upgraded" and fm.change_note("15.10.0", "15.9.0") == "downgraded"


def test_frappe_samples_follow_raw_retention(client, db, engineer):
    from app.services import monitoring

    h = auth_headers(client, engineer.email)
    _, server, token = setup_agent(client, db, h)
    post(client, token, probe_payload())
    db.add(FrappeSample(server_id=server.id, collected_at=utcnow() - timedelta(days=30)))
    db.commit()
    removed = monitoring.purge(db)
    db.commit()
    assert removed["frappe_samples"] == 1
    assert db.scalar(select(func.count()).select_from(FrappeSample)) == 1


def test_install_vars_include_probe_interval(client, db, engineer, monkeypatch):
    from app.services import monitoring

    monkeypatch.setattr(get_settings(), "launchpad_public_url", "https://lp.example.com")
    h = auth_headers(client, engineer.email)
    dep_json, _, _ = setup_agent(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    extra, hosts = monitoring.install_vars(db, dep)
    assert extra["lp_agent_frappe_interval"] == 300 and "erp-01" in hosts


@pytest.mark.parametrize("text,expected", [("", ""), ("a\n\n  b  \n", "b"), ("x" * 500, "x" * 300)])
def test_last_line(text, expected):
    assert probe.last_line(text) == expected
