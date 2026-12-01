"""Phase 21: client portal and self-service site launch (docs/decisions.md D33).

Fake Ansible runs (the Phase 16 FakeDay2). The rules are the point: a client user reaches only /api/portal/ and only
their own client; a launch runs under the bench's recorded launch-policy approval and nothing outside it; production
policies need an admin and wait for the maintenance window; a failure raises an incident that an engineer retries."""

import json
import sys
import types
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Deployment, FrappeSite, Run, RunKind, RunStatus, User, UserRole
from app.models.portal import PortalRequest, SiteUptime
from app.models.base import utcnow
from app.services import alerts, day2, portal
from tests.conftest import auth_headers
from tests.test_clients_deployments import make_client
from tests.test_phase15_migration import installed, two_setups
from tests.test_phase16_day2 import d2, site_facts  # noqa: F401 — fixture

ANSIBLE = Path(get_settings().ansible_dir)
PW = "client-password-123"
POLICY = {"label": "Acme ERP server", "allowed_apps": ["erpnext"], "max_sites": 2, "min_free_disk_gb": 10,
          "parent_domains": ["sites.acme.com"], "allow_custom_domains": True}
FIRST = {"email": "owner@acme.com", "first_name": "Asha", "last_name": "Rao", "time_zone": "Asia/Kolkata", "country": "India"}


def portal_user(client, h, client_id, email="admin@acme.com", role="client_admin"):
    r = client.post(f"/api/clients/{client_id}/portal-users",
                    json={"email": email, "full_name": email.split("@")[0], "password": PW, "role": role}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def sign_in(client, db, email):
    """Client users must change the staff-chosen password first; do that, then return their headers."""
    r = client.post("/api/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 200, r.text
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get("/api/portal/dashboard", headers=h).status_code == 403  # must change the password first
    r = client.post("/api/auth/password", json={"current_password": PW, "new_password": PW + "-new"}, headers=h)
    assert r.status_code in (200, 204), r.text
    r = client.post("/api/auth/login", json={"email": email, "password": PW + "-new"})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def setup(client, db, engineer, d2):  # noqa: F811
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    d2.facts = site_facts(site_exists=False)
    r = client.put(f"/api/deployments/{tgt['id']}/launch-policy", json=POLICY, headers=h)
    assert r.status_code == 200, r.text
    pol = r.json()["policy"]
    portal_user(client, h, c["id"])
    ch = sign_in(client, db, "admin@acme.com")
    return types.SimpleNamespace(h=h, ch=ch, c=c, tgt=tgt, src=src, pol=pol, d2=d2)


def launch(client, s, sub="hr", **kw):
    body = {"policy_id": s.pol["id"], "domain_kind": "subdomain", "subdomain": sub, "parent_domain": "sites.acme.com",
            "apps": ["erpnext"], "first_user": FIRST, **kw}
    return client.post("/api/portal/sites", json=body, headers=s.ch)


# --------------------------------------------------------------------------- confinement


def test_client_user_reaches_only_the_portal(client, db, setup):
    s = setup
    for path in ("/api/clients", f"/api/deployments/{s.tgt['id']}", "/api/runs", "/api/dashboard/certificates",
                 f"/api/deployments/{s.tgt['id']}/launch-policy", f"/api/clients/{s.c['id']}/portal-users",
                 "/api/users", "/api/alerts/rules", "/api/incidents", f"/api/launch-requests/{uuid.uuid4()}/retry"):
        r = client.get(path, headers=s.ch) if "retry" not in path else client.post(path, headers=s.ch)
        assert r.status_code == 403, (path, r.status_code, r.text)
    me = client.get("/api/auth/me", headers=s.ch).json()
    assert me["role"] == "client_admin" and me["client_name"] == "Acme Pvt Ltd" and me["client_ids"] == [s.c["id"]]
    dash = client.get("/api/portal/dashboard", headers=s.ch).json()
    assert {x["site_name"] for x in dash["sites"]} == {"erp.acme.example", "erp.acme.com"}
    assert dash["benches"][0]["label"] == "Acme ERP server"
    text = json.dumps(dash)
    assert "203.0.113.50" not in text and "old-01" not in text  # no server details (custom domains off would hide the IP too)
    # Staff accounts don't use the portal API.
    assert client.get("/api/portal/dashboard", headers=s.h).status_code == 403


def test_tenant_isolation(client, db, setup, make_user):
    s = setup
    other = make_client(client, s.h, name="Beta Ltd", code="beta")
    portal_user(client, s.h, other["id"], email="admin@beta.com")
    bh = sign_in(client, db, "admin@beta.com")
    r = launch(client, s)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]
    assert client.get(f"/api/portal/requests/{rid}", headers=bh).status_code == 404
    assert client.post("/api/portal/sites/hr.sites.acme.com/backup", headers=bh).status_code == 404
    assert client.post("/api/portal/sites/hr.sites.acme.com/delete", json={"confirm": "hr.sites.acme.com"},
                       headers=bh).status_code == 404
    assert client.post("/api/portal/sites", headers=bh, json={
        "policy_id": s.pol["id"], "subdomain": "x", "apps": [], "first_user": FIRST}).status_code == 404
    dash = client.get("/api/portal/dashboard", headers=bh).json()
    assert dash["sites"] == [] and dash["benches"] == [] and dash["requests"] == []
    users = client.get("/api/portal/users", headers=bh).json()
    assert [u["email"] for u in users] == ["admin@beta.com"]


# --------------------------------------------------------------------------- policies


def test_policy_rules(client, db, admin, engineer, d2, monkeypatch):  # noqa: F811
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    url = f"/api/deployments/{tgt['id']}/launch-policy"
    assert client.put(url, json={**POLICY, "allowed_apps": ["hrms"]}, headers=h).status_code == 422
    assert client.put(url, json={**POLICY, "parent_domains": [], "allow_custom_domains": False}, headers=h).status_code == 422
    monkeypatch.setattr(day2, "_resolve", lambda host: [])
    r = client.put(url, json=POLICY, headers=h)
    assert r.status_code == 200 and r.json()["warnings"] and not r.json()["policy"]["dns_check"]["sites.acme.com"]["ok"]
    assert r.json()["policy"]["revision"] == 1 and r.json()["policy"]["approved_by"] == engineer.email
    r = client.put(url, json={**POLICY, "max_sites": 3}, headers=h)
    assert r.json()["policy"]["revision"] == 2  # every change is a new approval
    assert db.scalar(select(AuditLog).where(AuditLog.action == "portal.policy_saved"))
    # Production: admins only; run_anytime only means something on production.
    prod = db.get(Deployment, uuid.UUID(tgt["id"]))
    for srv in prod.servers:
        srv.environment = "production"
    db.commit()
    assert client.put(url, json=POLICY, headers=h).status_code == 403
    ah = auth_headers(client, admin.email)
    assert client.put(url, json={**POLICY, "run_anytime": True}, headers=ah).json()["policy"]["run_anytime"] is True
    # Not eligible: an unfinished install.
    raw = client.post("/api/deployments", json={**__import__("tests.test_inventory", fromlist=["inv"]).inv(
        name="New", site_name="new.acme.com"), "client_id": c["id"]}, headers=h).json()
    assert client.put(f"/api/deployments/{raw['id']}/launch-policy", json=POLICY, headers=h).status_code == 409


# --------------------------------------------------------------------------- launch


def test_launch_runs_under_the_policy_approval(client, db, setup, engineer):
    s = setup
    r = launch(client, s)
    assert r.status_code == 202, r.text
    req = client.get(f"/api/portal/requests/{r.json()['id']}", headers=s.ch).json()
    assert req["status"] == "succeeded", req
    assert req["stage"] == len(portal.STAGES) - 1 and req["message"] == "hr.sites.acme.com is ready"
    assert req["email"] == {"sent": False}  # no SMTP in tests: reported, the launch still succeeded
    row = db.get(PortalRequest, uuid.UUID(req["id"]))
    run = db.get(Run, row.run_id)
    assert run.kind == RunKind.day2 and run.status == RunStatus.succeeded
    assert run.approved_by_id == engineer.id  # the policy's approver
    assert run.params["approval"]["via"] == "launch_policy" and run.params["approval"]["revision"] == 1
    assert run.requested_by_id == db.scalar(select(User.id).where(User.email == "admin@acme.com"))
    ev = s.d2.calls[-1]["extravars"]
    assert ev["lp_day2"]["op"] == "site_add" and ev["lp_day2"]["first_user"]["email"] == "owner@acme.com"
    key = ev["lp_first_user_key"]
    stored = json.dumps([run.result, run.params, row.params, row.email, [st.log for st in run.steps]], default=str)
    assert key not in stored
    dep = db.get(Deployment, uuid.UUID(s.tgt["id"]))
    db.refresh(dep)
    assert dep.extra_sites[0]["site_name"] == "hr.sites.acme.com"
    actions = set(db.scalars(select(AuditLog.action)))
    assert {"portal.request_created", "portal.request_started", "portal.request_completed"} <= actions
    dash = client.get("/api/portal/dashboard", headers=s.ch).json()
    hr = next(x for x in dash["sites"] if x["site_name"] == "hr.sites.acme.com")
    assert hr["can_delete"] and not hr["main"] and hr["bench"] == "Acme ERP server"
    assert dash["benches"][0]["sites_used"] == 1


def test_launch_refusals(client, db, setup, monkeypatch):
    s = setup
    assert launch(client, s, apps=["hrms"]).status_code == 403  # outside the policy
    assert launch(client, s, sub="Bad_Name").status_code == 422
    assert launch(client, s, parent_domain="evil.com").status_code == 422
    assert launch(client, s, first_user={"email": "nope", "first_name": "A"}).status_code == 422
    assert launch(client, s, sub="erp", parent_domain="sites.acme.com").status_code == 202
    assert launch(client, s, sub="erp").status_code == 409  # taken
    assert launch(client, s, sub="two").status_code == 202
    r = launch(client, s, sub="three")
    assert r.status_code == 409 and "limit of 2" in r.json()["detail"]  # quota
    # Custom domain: must point to the server first, with the instructions.
    monkeypatch.setattr(day2, "_resolve", lambda host: ["198.51.100.1"])
    db_pol = s.pol
    r = client.post("/api/portal/sites", headers=s.ch, json={
        "policy_id": db_pol["id"], "domain_kind": "custom", "custom_domain": "shop.acme.in", "apps": [], "first_user": FIRST})
    assert r.status_code == 409  # quota first
    # Viewers can't act.
    portal_user(client, s.h, s.c["id"], email="viewer@acme.com", role="client_viewer")
    vh = sign_in(client, db, "viewer@acme.com")
    assert client.get("/api/portal/dashboard", headers=vh).status_code == 200
    assert launch(client, types.SimpleNamespace(**{**s.__dict__, "ch": vh}), sub="v").status_code == 403


def test_custom_domain_dns_instructions(client, db, setup, monkeypatch):
    s = setup
    monkeypatch.setattr(day2, "_resolve", lambda host: [] if host == "shop.acme.in" else ["203.0.113.60"])
    body = {"policy_id": s.pol["id"], "domain_kind": "custom", "custom_domain": "shop.acme.in", "apps": [], "first_user": FIRST}
    r = client.post("/api/portal/sites", headers=s.ch, json=body)
    assert r.status_code == 422 and "A record" in r.json()["detail"] and "203.0.113.60" in r.json()["detail"]
    monkeypatch.setattr(day2, "_resolve", lambda host: ["203.0.113.60"])
    r = client.post("/api/portal/sites", headers=s.ch, json=body)
    assert r.status_code == 202 and r.json()["status"] == "succeeded"


def test_failure_raises_an_incident_and_a_retry_resolves_it(client, db, setup):
    s = setup
    s.d2.fail_at = "Change - install the app"
    r = launch(client, s)
    req = client.get(f"/api/portal/requests/{r.json()['id']}", headers=s.ch).json()
    assert req["status"] == "failed" and "Our team has been notified" in req["message"] and "undone" in req["message"]
    assert "ImportError" not in json.dumps(req)  # no technical detail for the client
    found = [f for f in alerts.findings(db) if f.rule == "portal_request"]
    assert found and found[0].state == "firing" and found[0].severity == "critical"
    alerts.apply(db, alerts.findings(db))
    db.commit()
    # Staff see the request with its runs, then retry after the fix.
    pol = client.get(f"/api/deployments/{s.tgt['id']}/launch-policy", headers=s.h).json()
    staff = pol["requests"][0]
    assert staff["run_id"] and staff["requested_by_email"] == "admin@acme.com"
    s.d2.fail_at = None
    r = client.post(f"/api/launch-requests/{req['id']}/retry", headers=s.h)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "succeeded"
    db.expire_all()
    assert db.get(PortalRequest, uuid.UUID(req["id"])).closed_at is not None
    states = {f.state for f in alerts.findings(db) if f.rule == "portal_request"}
    assert states == {"ok"}
    assert client.post(f"/api/launch-requests/{req['id']}/retry", headers=s.h).status_code == 409


def test_dns_blocker_is_the_clients_to_fix(client, db, setup, monkeypatch):
    s = setup
    calls = {"n": 0}

    def flaky(host):  # resolves for the portal's own check, not for the plan a moment later
        calls["n"] += 1
        return ["203.0.113.60"] if calls["n"] == 1 else []

    monkeypatch.setattr(day2, "_resolve", flaky)
    r = launch(client, s)
    req = client.get(f"/api/portal/requests/{r.json()['id']}", headers=s.ch).json()
    assert req["status"] == "refused" and "DNS" in req["message"]
    assert not [f for f in alerts.findings(db) if f.rule == "portal_request" and f.state == "firing"]


# --------------------------------------------------------------------------- delete, add app, backup


def test_delete_add_app_and_backup(client, db, setup):
    s = setup
    assert launch(client, s).json()["status"] == "succeeded"
    dep = db.get(Deployment, uuid.UUID(s.tgt["id"]))
    # The main site can't be deleted or changed from the portal.
    assert client.post("/api/portal/sites/erp.acme.com/delete", json={"confirm": "erp.acme.com"}, headers=s.ch).status_code == 403
    assert client.post("/api/portal/sites/erp.acme.com/apps", json={"app": "erpnext"}, headers=s.ch).status_code == 403
    assert client.post("/api/portal/sites/hr.sites.acme.com/apps", json={"app": "erpnext"}, headers=s.ch).status_code == 409
    # Backup now works on any site of a launch-ready bench.
    s.d2.facts = site_facts()
    r = client.post("/api/portal/sites/erp.acme.com/backup", headers=s.ch)
    assert r.status_code == 202 and r.json()["status"] == "succeeded", r.json()
    assert s.d2.calls[-1]["extravars"]["lp_day2"]["op"] == "backup"
    # Delete needs the address typed exactly.
    url = "/api/portal/sites/hr.sites.acme.com/delete"
    assert client.post(url, json={"confirm": "hr"}, headers=s.ch).status_code == 422
    r = client.post(url, json={"confirm": "hr.sites.acme.com"}, headers=s.ch)
    assert r.status_code == 202 and r.json()["status"] == "succeeded", r.json()
    assert s.d2.calls[-1]["extravars"]["lp_day2"]["op"] == "site_delete"
    db.refresh(dep)
    assert dep.extra_sites == []
    # Turned off in the policy: refused.
    client.put(f"/api/deployments/{s.tgt['id']}/launch-policy", json={**POLICY, "allow_site_delete": False}, headers=s.h)
    s.d2.facts = site_facts(site_exists=False)
    assert launch(client, s, sub="crm").json()["status"] == "succeeded"
    r = client.post("/api/portal/sites/crm.sites.acme.com/delete", json={"confirm": "crm.sites.acme.com"}, headers=s.ch)
    assert r.status_code == 403


def test_disabled_policy_or_approver_stops_launches(client, db, setup, engineer):
    s = setup
    engineer_row = db.get(User, engineer.id)
    engineer_row.is_active = False
    db.commit()
    r = launch(client, s)
    assert r.status_code == 409 and "approved again" in r.json()["detail"]


def test_production_waits_for_the_maintenance_window(client, db, admin, engineer, d2):  # noqa: F811
    h = auth_headers(client, engineer.email)
    ah = auth_headers(client, admin.email)
    c, src, tgt = two_setups(client, db, h, target_env="production")
    d2.facts = site_facts(site_exists=False)
    now = utcnow()
    later = now + timedelta(hours=3)
    r = client.put(f"/api/clients/{c['id']}/maintenance-windows", headers=ah, json={"timezone": "UTC", "windows": [
        {"days": [later.weekday()], "start": later.strftime("%H:00"), "minutes": 60}]})
    assert r.status_code == 200, r.text
    assert client.put(f"/api/deployments/{tgt['id']}/launch-policy", json=POLICY, headers=ah).status_code == 200
    portal_user(client, h, c["id"])
    ch = sign_in(client, db, "admin@acme.com")
    pol = client.get(f"/api/deployments/{tgt['id']}/launch-policy", headers=ah).json()["policy"]
    s = types.SimpleNamespace(ch=ch, pol=pol)
    r = launch(client, s)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "waiting_window" and "maintenance window" in r.json()["message"]
    assert d2.queued[-1][1] is not None  # queued with an ETA


# --------------------------------------------------------------------------- dashboard data


def test_uptime_usage_and_dashboard(client, db, setup):
    s = setup
    dep = db.get(Deployment, uuid.UUID(s.tgt["id"]))
    n = portal.check_uptime(db, probe=lambda url: (("erp.acme.com" in url), None if "erp.acme.com" in url else "HTTP 502"))
    db.commit()
    assert n >= 2
    portal.check_uptime(db, probe=lambda url: (True, None))
    db.add(FrappeSite(deployment_id=dep.id, site_name="erp.acme.com", apps=[{"app": "frappe", "version": "15.40.1"}],
                      usage={"users": 12, "active_users_30d": 9, "db_bytes": 5_000_000, "files_bytes": 1_000}))
    db.commit()
    dash = client.get("/api/portal/dashboard", headers=s.ch).json()
    erp = next(x for x in dash["sites"] if x["site_name"] == "erp.acme.com")
    assert erp["status"] == "up" and erp["uptime_30d"] == 100.0
    assert erp["usage"]["users"] == 12 and erp["apps"][0] == {"app": "frappe", "version": "15.40.1"}
    old = next(x for x in dash["sites"] if x["site_name"] == "erp.acme.example")
    assert old["uptime_30d"] == 50.0 and not old["can_backup"]  # no launch policy on that bench
    assert db.scalar(select(SiteUptime).where(SiteUptime.site_name == "erp.acme.example")).last_ok is True


def test_probe_usage_is_ingested(client, db, setup):
    from app.models.monitoring import MonitoringAgent
    from app.services import frappe_monitoring

    dep = db.get(Deployment, uuid.UUID(setup.tgt["id"]))
    agent = MonitoringAgent(server_id=dep.servers[0].id, token_hash="x" * 64, token_prefix="lpa_test")
    db.add(agent)
    db.flush()
    frappe_monitoring.ingest(db, agent, {"probe_version": "1.3.0", "sites": [
        {"site": "erp.acme.com", "usage": {"users": 4, "active_users_30d": 2, "db_bytes": 9, "files_bytes": "x"}}]})
    db.commit()
    fs = db.scalar(select(FrappeSite).where(FrappeSite.site_name == "erp.acme.com"))
    assert fs.usage == {"users": 4, "active_users_30d": 2, "db_bytes": 9, "files_bytes": 0}


# --------------------------------------------------------------------------- portal users


def test_client_admin_invites_viewers_only(client, db, setup):
    s = setup
    r = client.post("/api/portal/users", headers=s.ch,
                    json={"email": "v@acme.com", "full_name": "V", "password": PW, "role": "client_admin"})
    assert r.status_code == 403
    r = client.post("/api/portal/users", headers=s.ch, json={"email": "v@acme.com", "full_name": "V", "password": PW})
    assert r.status_code == 201 and r.json()["role"] == "client_viewer"
    vid = r.json()["id"]
    assert client.patch(f"/api/portal/users/{vid}", json={"is_active": False}, headers=s.ch).json()["is_active"] is False
    me = client.get("/api/auth/me", headers=s.ch).json()
    assert client.patch(f"/api/portal/users/{me['id']}", json={"is_active": False}, headers=s.ch).status_code == 403
    assert db.scalar(select(AuditLog).where(AuditLog.action == "portal.user_invited"))
    # Admins on the Users page: a client role needs a client; staff/client can't be swapped.
    r = client.post("/api/users", headers=s.h, json={"email": "x@acme.com", "full_name": "X", "password": PW,
                                                     "role": "client_admin"})
    assert r.status_code in (403, 422)


def test_client_admin_2fa_required(client, db, setup, monkeypatch):
    s = setup
    monkeypatch.setenv("REQUIRE_CLIENT_ADMIN_2FA", "true")
    get_settings.cache_clear()
    try:
        r = client.get("/api/portal/dashboard", headers=s.ch)
        assert r.status_code == 403 and r.headers.get("X-Account-Setup") == "2fa"
        assert client.get("/api/auth/me", headers=s.ch).json()["two_factor_required"] is True
    finally:
        monkeypatch.delenv("REQUIRE_CLIENT_ADMIN_2FA")
        get_settings.cache_clear()


# --------------------------------------------------------------------------- role and scripts


def test_role_wiring():
    apply = (ANSIBLE / "roles/day2/tasks/apply.yml").read_text()
    yaml.safe_load(apply)
    yaml.safe_load((ANSIBLE / "roles/day2/tasks/common.yml").read_text())
    assert "lp_portal_user.py" in (ANSIBLE / "roles/day2/tasks/common.yml").read_text()
    for needle in ("bench, drop-site", "--archived-sites-path", "bring the deleted site's folder back",
                   "first user of the new site", "lp_first_user_key", "lp_day2.op != 'backup'"):
        assert needle in apply, needle
    # Every task that sees a secret hides its output.
    tasks = yaml.safe_load(apply)
    flat = []

    def walk(items):
        for t in items or []:
            flat.append(t)
            for k in ("block", "rescue", "always"):
                walk(t.get(k))

    walk(tasks)
    for t in flat:
        if any(k in t for k in ("block", "rescue", "always")):
            continue
        text = json.dumps(t)
        if "lp_db_root_password" in text or "lp_first_user_key" in text:
            assert t.get("no_log") is True, t.get("name")


def test_first_user_script_uses_the_given_key(monkeypatch, capsys):
    """lp_portal_user.set_reset_key makes Frappe's reset flow use Launchpad's key, and restores the generators."""
    sys.path.insert(0, str(ANSIBLE / "roles/day2/files"))
    try:
        import lp_portal_user
    finally:
        sys.path.pop(0)
    frappe = types.ModuleType("frappe")
    frappe.generate_hash = lambda *a, **k: "random"
    user_mod = types.ModuleType("frappe.core.doctype.user.user")
    user_mod.random_string = lambda *a, **k: "random"
    for name in ("frappe.core", "frappe.core.doctype", "frappe.core.doctype.user"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    monkeypatch.setitem(sys.modules, "frappe.core.doctype.user.user", user_mod)
    sys.modules["frappe.core.doctype.user"].user = user_mod

    class U:
        def reset_password(self, send_email=False):
            assert send_email is False
            return "https://x/update-password?key=" + frappe.generate_hash()

    lp_portal_user.set_reset_key(frappe, U(), "KEY123")
    assert frappe.generate_hash() == "random" and user_mod.random_string() == "random"

    class Bad:
        def reset_password(self, send_email=False):
            return "https://x/update-password?key=other"

    with pytest.raises(RuntimeError):
        lp_portal_user.set_reset_key(frappe, Bad(), "KEY123")


def test_clean_first_user():
    assert day2.clean_first_user(FIRST)["time_zone"] == "Asia/Kolkata"
    for bad in ({"email": "a@b.com", "first_name": ""}, {"email": "a@b.com", "first_name": "<x>"},
                {"email": "a@b.com", "first_name": "A", "time_zone": "Mars/Base"}, {"email": "x", "first_name": "A"}):
        with pytest.raises(day2.Day2Error):
            day2.clean_first_user(bad)


def test_site_delete_params():
    dep = types.SimpleNamespace(site_name="erp.acme.com", extra_sites=[{"site_name": "hr.acme.com"}], apps=[], tier=1,
                                frappe_version="version-15", ssl_enabled=True)
    assert day2.clean_params(dep, "site_delete", {"site": "hr.acme.com"})["op"] == "site_delete"
    with pytest.raises(day2.Day2Error):
        day2.clean_params(dep, "site_delete", {"site": "erp.acme.com"})
    plan = day2.evaluate_plan(dep, {"op": "site_delete", "site": "hr.acme.com"}, {"facts": {"site_exists": True}})
    assert plan["changes"] and not plan["blockers"]
    plan = day2.evaluate_plan(dep, {"op": "backup", "site": "hr.acme.com"}, {"facts": {"site_exists": False}})
    assert plan["blockers"]
