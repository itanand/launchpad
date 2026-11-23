"""Phase 19B hardening, 19C patch management and 19D continuous security monitoring, with fake Ansible runs.

The approval rules are the point: nothing changes without a recorded approval, production needs an admin, and a
production patch only runs inside the downtime window recorded on the approval."""

import json
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Deployment, Run, RunKind, RunStatus, UserRole
from app.models.base import utcnow
from app.models.monitoring import MonitoringAgent
from app.models.security import ServerSecurityState, SiteCertificate
from app.services import alerts, security, security_monitor, security_ops
from app.services.ansible_run import PlaybookOutcome
from tests.conftest import auth_headers
from tests.test_deploy import ev, ready_deployment
from tests.test_existing_setups import make_existing
from tests.test_phase10_monitoring import report as agent_report
from tests.test_phase10_monitoring import sample, token_of
from tests.test_phase19_security import facts_script, good_system

ANSIBLE = Path(get_settings().ansible_dir)


class FakeOps:
    """Fake runner for harden.yml / patch.yml. Records calls; emits a changed task, a plan report or a result."""

    def __init__(self):
        self.calls = []
        self.upgradable = [
            "openssl/noble-updates,noble-security 3.0.13-0ubuntu3.5 amd64 [upgradable from: 3.0.13-0ubuntu3.4]",
            "linux-image-generic/noble-security 6.8.0-50 amd64 [upgradable from: 6.8.0-45]",
            "vim/noble-updates 2:9.1.0016-1ubuntu7.4 amd64 [upgradable from: 2:9.1.0016-1ubuntu7.3]",
        ]
        self.fail = None

    def __call__(self, playbook, inventory, private_key, *, extravars, on_event, timeout, check=False, tags=None):
        self.calls.append({"playbook": Path(playbook).name, "extravars": extravars, "check": check, "tags": tags,
                           "hosts": list(inventory["all"]["hosts"]), "inventory": inventory})
        out = PlaybookOutcome()
        for host in inventory["all"]["hosts"]:
            if Path(playbook).name == "harden.yml":
                on_event(ev("playbook_on_task_start", task="SSH - write the hardening settings", host=host))
                on_event(ev("runner_on_ok", task="SSH - write the hardening settings", host=host, stdout=f"changed: [{host}]",
                            res={"changed": True, "diff": {"before": "", "after": "PasswordAuthentication no\n",
                                                           "after_header": "/etc/ssh/sshd_config.d/00-launchpad-hardening.conf"}}))
                if self.fail:
                    on_event(ev("runner_on_failed", task="Nginx - test", host=host, res={"msg": self.fail}))
                    out.failed[host] = self.fail
            elif extravars.get("lp_patch_mode") == "plan":
                on_event(ev("runner_on_ok", task=security_ops.PLAN_TASK, host=host,
                            res={"msg": {"upgradable": self.upgradable, "reboot_required": False}}))
            else:
                for t in ("Pre-check - free disk space on /", "Update - install the approved updates", "Health - services running"):
                    on_event(ev("playbook_on_task_start", task=t, host=host))
                    on_event(ev("runner_on_ok", task=t, host=host, stdout=f"ok: [{host}] {t}"))
                on_event(ev("runner_on_ok", task=security_ops.RESULT_TASK, host=host,
                            res={"msg": {"updated": extravars["lp_patch_packages"].get(host, []), "rebooted": True}}))
        return out


@pytest.fixture
def ops(monkeypatch):
    """Queued security ops run inline (a patch with a future window is only recorded, as Celery would hold it)."""
    from app.db import SessionLocal
    from app.workers import tasks

    fake = FakeOps()
    fake.queued = []

    def enqueue(run_id, eta=None):
        fake.queued.append((run_id, eta))
        if eta is None:
            with SessionLocal() as s:
                security_ops.execute(s, s.get(Run, run_id), runner=fake)
        return "op-task"

    monkeypatch.setattr(tasks, "enqueue_security_op", enqueue)
    monkeypatch.setattr(tasks, "enqueue_security_scan", lambda run_id: "scan-task")
    return fake


def get_run(client, h, run_id):
    return client.get(f"/api/runs/{run_id}", headers=h).json()


# --------------------------------------------------------------------------- 19B: the role


def role_tags() -> set[str]:
    tasks = yaml.safe_load((ANSIBLE / "roles" / "hardening" / "tasks" / "main.yml").read_text(encoding="utf-8"))
    found = set()

    def walk(items):
        for t in items:
            found.update(t.get("tags") or [])
            walk(t.get("block") or [])
            walk(t.get("rescue") or [])
    walk(tasks)
    return found


def test_every_fix_has_a_role_tag_and_no_block_hides_tags():
    tags = role_tags()
    assert set(security_ops.TAGS) <= tags
    assert {m["fix_tag"] for m in security.CATALOG.values() if m["fix_tag"]} <= set(security_ops.TAGS)
    # The Frappe settings block must not carry tags itself (block tags are inherited by every task in it).
    tasks = yaml.safe_load((ANSIBLE / "roles" / "hardening" / "tasks" / "main.yml").read_text(encoding="utf-8"))
    block = next(t for t in tasks if t["name"] == "Frappe - System Settings")
    assert "tags" not in block


def test_ssh_fix_has_lockout_safety():
    text = (ANSIBLE / "roles" / "hardening" / "tasks" / "main.yml").read_text(encoding="utf-8")
    for needle in ("authorized_keys", "sshd -t", "systemd-run --unit=lp-ssh-revert --on-active=180", "reset_connection",
                   "ansible.builtin.ping", "systemctl stop lp-ssh-revert.timer"):
        assert needle in text, needle
    # New installs harden too, but leave the user-facing Frappe changes out.
    for tier in ("tier1.yml", "tier2.yml", "tier3.yml"):
        assert "lp_hardening_profile: install" in (ANSIBLE / "playbooks" / tier).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- 19B: plan -> approval -> execute


def test_harden_plan_approve_execute_and_rescan(client, db, engineer, ops):
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    bad = client.post(f"/api/deployments/{dep['id']}/harden-plan", json={"tags": ["nope"]}, headers=h)
    assert bad.status_code == 409 and "at least one" in bad.json()["detail"]

    r = client.post(f"/api/deployments/{dep['id']}/harden-plan", json={"tags": ["nginx", "ssh"]}, headers=h)
    assert r.status_code == 202, r.text
    plan = get_run(client, h, r.json()["id"])
    assert plan["kind"] == "harden_plan" and plan["status"] == "succeeded", plan
    call = ops.calls[-1]
    assert call["playbook"] == "harden.yml" and call["check"] is True and call["tags"] == ["ssh", "nginx"]  # catalog order
    assert call["extravars"]["lp_production"] is False and call["extravars"]["lp_site_name"] == dep["site_name"]
    assert plan["result"]["summary"]["tasks"] == 1 and "PasswordAuthentication no" in plan["result"]["changes"][0]["diff"]
    assert "Password logins stop working." in plan["result"]["notices"]

    a = client.post(f"/api/security/runs/{plan['id']}/approve", json={}, headers=h)
    assert a.status_code == 202, a.text
    run = get_run(client, h, a.json()["id"])
    assert run["kind"] == "harden" and run["status"] == "succeeded" and run["approved_by_name"]
    assert ops.calls[-1]["check"] is False and ops.calls[-1]["tags"] == ["ssh", "nginx"]
    assert run["steps"][0]["status"] == "succeeded" and run["steps"][-1]["name"] == "Re-scan"
    assert run["result"]["rescan_run_id"]
    assert client.post(f"/api/security/runs/{plan['id']}/approve", json={}, headers=h).status_code == 409  # once only
    approvals = db.scalars(select(AuditLog).where(AuditLog.action == "run.approved")).all()
    assert approvals[-1].details["tags"] == ["ssh", "nginx"]


def test_harden_production_needs_admin_and_failures_are_reported(client, db, engineer, admin, ops):
    h, ah = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    dep = ready_deployment(client, db, h, env="production")
    plan = client.post(f"/api/deployments/{dep['id']}/harden-plan", json={"tags": ["nginx"]}, headers=h).json()
    denied = client.post(f"/api/security/runs/{plan['id']}/approve", json={}, headers=h)
    assert denied.status_code == 403 and "admin" in denied.json()["detail"]
    ops.fail = "nginx -t failed"
    run = client.post(f"/api/security/runs/{plan['id']}/approve", json={}, headers=ah).json()
    run = get_run(client, ah, run["id"])
    assert run["status"] == "failed" and "nginx -t failed" in run["error_summary"]


def test_existing_setups_never_get_network_fixes(client, db, engineer, ops):
    h = auth_headers(client, engineer.email)
    _, _, dep = make_existing(client, h)
    r = client.post(f"/api/deployments/{dep['id']}/harden-plan", json={"tags": ["ssh", "firewall"]}, headers=h)
    assert r.status_code == 409 and "firewall" in r.json()["detail"]
    sec = client.get(f"/api/deployments/{dep['id']}/security", headers=h).json()
    assert sec["existing"] and not {"firewall", "redis", "mariadb"} & {t["tag"] for t in sec["tags"]}


def test_suggested_tags_come_from_the_latest_scan(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    db.add(Run(deployment_id=dep.id, kind=RunKind.security_scan, status=RunStatus.succeeded, result={"servers": [
        {"hostname": "erp-01", "checks": [security.check("ssh_password_auth", "fail", "x"), security.check("signup", "warn", "x"),
                                          security.check("firewall", "pass", "x"), security.check("uid0", "fail", "x")]}]}))
    db.commit()
    assert security_ops.suggested_tags(db, dep) == ["ssh", "frappe_signup"]


# --------------------------------------------------------------------------- 19C: patches


def test_patch_plan_lists_security_updates_and_expected_reboot(client, db, engineer, ops):
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    r = client.post(f"/api/deployments/{dep['id']}/patch-plan", json={"scope": "security"}, headers=h)
    assert r.status_code == 202, r.text
    plan = get_run(client, h, r.json()["id"])
    assert plan["status"] == "succeeded" and ops.calls[-1]["extravars"] == {"lp_patch_mode": "plan"}
    srv = plan["result"]["servers"][0]
    assert [p["name"] for p in srv["packages"]] == ["openssl", "linux-image-generic"]  # vim isn't a security update
    assert srv["reboot_expected"] and plan["result"]["summary"]["packages"] == 2
    every = client.post(f"/api/deployments/{dep['id']}/patch-plan", json={"scope": "all"}, headers=h).json()
    assert get_run(client, h, every["id"])["result"]["summary"]["packages"] == 3


def test_non_production_patch_runs_now_and_queues_verification(client, db, engineer, ops, _no_real_queue):
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    plan = client.post(f"/api/deployments/{dep['id']}/patch-plan", json={}, headers=h).json()
    run = client.post(f"/api/security/runs/{plan['id']}/approve", json={}, headers=h).json()
    run = get_run(client, h, run["id"])
    assert run["kind"] == "patch" and run["status"] == "succeeded", run
    call = ops.calls[-1]
    assert call["extravars"]["lp_patch_mode"] == "apply"
    assert call["extravars"]["lp_patch_packages"] == {"erp-01": ["openssl", "linux-image-generic"]}
    assert call["extravars"]["lp_backup_first"] is True
    steps = {s["name"]: s["status"] for s in run["steps"]}
    assert steps["Pre-checks and backup"] == "succeeded" and steps["Install updates"] == "succeeded"
    assert run["result"]["verify_run_id"] and len(_no_real_queue) == 1  # post-install verification queued


def test_production_patch_needs_admin_and_a_window(client, db, engineer, admin, ops):
    h, ah = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    dep = ready_deployment(client, db, h, env="production")
    plan = client.post(f"/api/deployments/{dep['id']}/patch-plan", json={}, headers=h).json()
    start = (utcnow() + timedelta(hours=2)).isoformat()
    assert client.post(f"/api/security/runs/{plan['id']}/approve", json={"window_start": start, "window_minutes": 60},
                       headers=h).status_code == 403
    no_window = client.post(f"/api/security/runs/{plan['id']}/approve", json={}, headers=ah)
    assert no_window.status_code == 409 and "downtime window" in no_window.json()["detail"]
    short = client.post(f"/api/security/runs/{plan['id']}/approve", json={"window_start": start, "window_minutes": 15}, headers=ah)
    assert short.status_code == 409 and "shorter than the expected" in short.json()["detail"]
    past = (utcnow() - timedelta(hours=3)).isoformat()
    assert "already ended" in client.post(f"/api/security/runs/{plan['id']}/approve",
                                          json={"window_start": past, "window_minutes": 60}, headers=ah).json()["detail"]
    far = (utcnow() + timedelta(days=20)).isoformat()
    assert "14 days" in client.post(f"/api/security/runs/{plan['id']}/approve",
                                    json={"window_start": far, "window_minutes": 60}, headers=ah).json()["detail"]

    ok = client.post(f"/api/security/runs/{plan['id']}/approve", json={"window_start": start, "window_minutes": 60}, headers=ah)
    assert ok.status_code == 202, ok.text
    run_id, eta = ops.queued[-1]
    assert str(run_id) == ok.json()["id"] and eta is not None  # Celery holds it until the window opens
    run = db.get(Run, uuid.UUID(ok.json()["id"]))
    assert run.status == RunStatus.approved and run.params["window_minutes"] == 60
    audit_row = db.scalars(select(AuditLog).where(AuditLog.action == "run.approved")).all()[-1]
    assert audit_row.details["production"] and audit_row.details["window_start"]

    # Started early (a worker picked it up too soon): refused. Inside the window: runs.
    security_ops.execute_patch(db, run, runner=ops, now=utcnow())
    assert run.status == RunStatus.failed and "hasn't started" in run.error_summary


def test_patch_window_closed_and_inside(db, client, engineer, admin, ops):
    h, ah = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    dep = ready_deployment(client, db, h, env="production")
    plan = client.post(f"/api/deployments/{dep['id']}/patch-plan", json={}, headers=h).json()
    start = utcnow() + timedelta(minutes=5)
    run_json = client.post(f"/api/security/runs/{plan['id']}/approve",
                           json={"window_start": start.isoformat(), "window_minutes": 60}, headers=ah).json()
    run = db.get(Run, uuid.UUID(run_json["id"]))
    security_ops.execute_patch(db, run, runner=ops, now=start + timedelta(minutes=10))
    assert run.status == RunStatus.succeeded, run.error_summary
    assert ops.calls[-1]["extravars"]["lp_patch_packages"]["erp-01"]

    assert security_ops.window_state(run, start + timedelta(minutes=61)) == "closed"
    late = Run(deployment_id=run.deployment_id, kind=RunKind.patch, status=RunStatus.approved, approved_by_id=run.approved_by_id,
               approved_at=utcnow(), params=run.params)
    db.add(late)
    db.flush()
    security_ops.execute_patch(db, late, runner=ops, now=start + timedelta(minutes=90))
    assert late.status == RunStatus.failed and "ended" in late.error_summary


def test_patch_order_and_exclusive_with_installs(client, db, engineer, ops):
    from tests.test_inventory import tier2

    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h, tier=2, servers=tier2())
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    order = list(security_ops.patch_inventory(dep)["all"]["hosts"])
    db_host = next(s.hostname for s in dep.servers if s.roles == ["db"])
    assert order[-1] == db_host  # the database last
    db.add(Run(deployment_id=dep.id, kind=RunKind.execute, status=RunStatus.running))
    db.commit()
    busy = client.post(f"/api/deployments/{dep.id}/patch-plan", json={}, headers=h)
    assert busy.status_code == 409 and "already running" in busy.json()["detail"]


def test_patch_playbook_is_serial_and_checks_health():
    plays = yaml.safe_load((ANSIBLE / "playbooks" / "patch.yml").read_text(encoding="utf-8"))
    apply_play = plays[1]
    assert apply_play["serial"] == 1 and apply_play["max_fail_percentage"] == 0
    names = [t["name"] for t in apply_play["tasks"][0]["block"]]
    for n in ("Backup - site database and files before updating (primary app server)", "Update - install the approved updates",
              "Reboot - restart the server (inside the approved window)", "Health - the site answers on this server"):
        assert n in names


# --------------------------------------------------------------------------- 19D: agent facts, alerts, daily job


def test_agent_side_parsers(tmp_path):
    assert facts_script.parse_fail2ban("Status for the jail: sshd\n|- Currently failed: 3\n|- Total failed: 120\n"
                                       "   |- Currently banned: 2\n") == {"banned": 2, "failed_total": 120, "failed_now": 3}
    log = "Failed password for root from 1.2.3.4\nInvalid user admin from 5.6.7.8\nAccepted publickey for ubuntu\n"
    assert facts_script.count_failed_logins(log) == 2
    from tests.test_phase10_frappe import agent

    f = tmp_path / "security.json"
    f.write_text(json.dumps({"system": {}}), encoding="utf-8")
    data, mtime = agent.read_security_facts(str(f), 0.0)
    assert data == {"system": {}} and mtime > 0
    assert agent.read_security_facts(str(f), mtime) == (None, mtime)  # unchanged: not sent again


def agent_facts(**system_over) -> dict:
    return {"system": good_system(**system_over), "logins": {"failed_logins_1h": 5, "fail2ban": {"banned": 1}},
            "bench": {"found": False}, "is_root": True, "collected_at": utcnow().isoformat()}


def registered(client, db, h, env="staging"):
    dep_json = ready_deployment(client, db, h, env=env)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    server = dep.servers[0]
    assert client.post(f"/api/servers/{server.id}/agent", headers=h).status_code in (200, 201)
    return dep, server, token_of(db, server)


def send_facts(client, token, facts):
    return client.post("/api/agent/report", json={"agent_version": "1.3.0", "hostname": "erp-01", "samples": [sample()],
                                                  "security": facts}, headers={"Authorization": f"Bearer {token}"})


def test_agent_security_facts_are_stored_and_evaluated(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep, server, token = registered(client, db, h)
    up = {"total": 3, "security": 2, "packages": [{"name": "openssl", "security": True}, {"name": "libc6", "security": True}]}
    r = send_facts(client, token, agent_facts(upgradable=up, reboot_required=True))
    assert r.status_code == 200, r.text
    state = db.scalar(select(ServerSecurityState).where(ServerSecurityState.server_id == server.id))
    assert state.security_updates == 2 and state.security_updates_since is not None and state.reboot_required
    assert state.failed_logins_1h == 5 and 0 < state.score < 100
    assert {c["id"] for c in state.checks} >= {"firewall", "db_exposure", "security_updates"}
    first_seen = state.security_updates_since
    send_facts(client, token, agent_facts(upgradable=up))
    db.refresh(state)
    assert state.security_updates_since == first_seen  # still the first time it was seen
    send_facts(client, token, agent_facts())
    db.refresh(state)
    assert state.security_updates == 0 and state.security_updates_since is None
    bad = send_facts(client, token, {"nonsense": 1})
    assert bad.status_code == 200
    agent = db.scalar(select(MonitoringAgent).where(MonitoringAgent.server_id == server.id))
    db.refresh(agent)
    assert "security facts rejected" in (agent.last_error or "")
    sec = client.get(f"/api/deployments/{dep.id}/security", headers=h).json()
    assert sec["servers"][0]["state"]["score"] is not None


def test_security_alerts(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep, server, token = registered(client, db, h)
    up = {"total": 1, "security": 1, "packages": [{"name": "openssl", "security": True}]}
    public_db = [{"addr": "0.0.0.0", "port": 22, "process": "sshd"}, {"addr": "0.0.0.0", "port": 3306, "process": "mariadbd"}]
    facts = agent_facts(upgradable=up, listening=public_db, ufw={"active": False, "default_incoming": "", "allow": []})
    facts["logins"]["failed_logins_1h"] = 400
    send_facts(client, token, facts)
    state = db.scalar(select(ServerSecurityState).where(ServerSecurityState.server_id == server.id))
    state.security_updates_since = utcnow() - timedelta(days=9)
    db.add(SiteCertificate(deployment_id=dep.id, checked_at=utcnow(), days_left=10))
    db.commit()

    found = {f.rule: f for f in alerts.findings(db) if f.rule in
             ("security_updates", "db_public", "failed_logins", "cert_expiry", "security_regression")}
    assert found["security_updates"].state == "firing" and found["security_updates"].severity == "warning"
    assert "openssl" in found["security_updates"].evidence["packages"]
    assert found["db_public"].state == "firing" and found["db_public"].severity == "critical"
    assert found["failed_logins"].state == "firing" and found["failed_logins"].severity == "warning"
    assert found["cert_expiry"].state == "firing" and found["cert_expiry"].severity == "warning"
    assert "security_regression" not in found  # no scans yet

    res = alerts.apply(db, alerts.findings(db))
    assert res["opened"] >= 4

    # Stale facts: unknown, so open incidents stay as they are rather than resolving on missing data.
    state.received_at = utcnow() - timedelta(hours=5)
    db.commit()
    stale = {f.rule: f for f in alerts.findings(db) if f.server_id == server.id}
    assert stale["db_public"].state == "unknown" and stale["security_updates"].state == "unknown"


def test_regression_between_scans(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    t0 = utcnow() - timedelta(days=8)

    def scan(at, status):
        db.add(Run(deployment_id=dep.id, kind=RunKind.security_scan, status=RunStatus.succeeded, created_at=at, finished_at=at,
                   result={"servers": [{"hostname": "erp-01", "checks": [security.check("firewall", status, "ufw")]}],
                           "summary": {"score": 100 if status == "pass" else 40, "grade": "A" if status == "pass" else "D"}}))
        db.commit()

    scan(t0, "pass")
    scan(t0 + timedelta(days=7), "fail")
    found, latest = security_monitor.regressions(db, dep)
    assert [f["id"] for f in found] == ["firewall"] and latest is not None
    reg = next(f for f in alerts.findings(db) if f.rule == "security_regression")
    assert reg.state == "firing" and reg.severity == "critical"
    hist = security_monitor.score_history(db, dep)
    assert [x["score"] for x in hist] == [100, 40]


def test_daily_checks_certificates_and_starts_due_scans(client, db, engineer, monkeypatch):
    from app.workers import tasks

    started = []
    monkeypatch.setattr(tasks, "enqueue_security_scan", lambda run_id: started.append(run_id) or "t")
    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h)
    out = security_monitor.daily(db, cert_days=lambda host: 2.0)
    assert out == {"certificates": 1, "scans_started": 1} and len(started) == 1
    cert = db.scalar(select(SiteCertificate).where(SiteCertificate.deployment_id == uuid.UUID(dep_json["id"])))
    assert cert.days_left == 2.0
    crit = next(f for f in alerts.findings(db) if f.rule == "cert_expiry")
    assert crit.severity == "critical"
    # A scan is running now, so the next day doesn't start another; a failed TLS check is recorded.
    out = security_monitor.daily(db, cert_days=lambda host: (_ for _ in ()).throw(OSError("connection refused")))
    assert out["scans_started"] == 0
    db.refresh(cert)
    assert cert.days_left is None and "refused" in cert.error


def test_scan_interval_can_be_turned_off_per_client(client, db, admin, engineer, monkeypatch):
    from app.workers import tasks

    monkeypatch.setattr(tasks, "enqueue_security_scan", lambda run_id: "t")
    h, ah = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    r = client.put("/api/integrations", json={"client_id": str(dep.client_id), "values": {"SECURITY_SCAN_INTERVAL_DAYS": "0"}}, headers=ah)
    assert r.status_code == 200, r.text
    assert security_monitor.due_scans(db) == []


def test_auto_update_setting_reaches_the_scan_and_the_role(client, db, admin, engineer):
    h, ah = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    r = client.put("/api/integrations", json={"client_id": str(dep.client_id), "values": {"SECURITY_AUTO_UPDATES": "off"}}, headers=ah)
    assert r.status_code == 200, r.text
    assert security_ops.harden_vars(db, dep)["lp_auto_updates"] == "off"
    off = good_system(apt_periodic={"APT::Periodic::Unattended-Upgrade": "0"})
    checks = security.update_checks(off, production=False, auto_updates="off")
    assert checks[0]["status"] == "pass"
    assert admin.role == UserRole.admin


def test_monthly_report_has_a_security_section(client, db, engineer):
    from app.services import monthly_report

    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    now = utcnow()
    db.add(Run(deployment_id=dep.id, kind=RunKind.security_scan, status=RunStatus.succeeded, created_at=now, finished_at=now,
               result={"servers": [], "summary": {"score": 72, "grade": "C", "failed_by_severity": {"critical": 1, "high": 2}}}))
    db.add(Run(deployment_id=dep.id, kind=RunKind.harden, status=RunStatus.succeeded, created_at=now, finished_at=now))
    db.commit()
    rep = monthly_report.build(db, dep.client, now)
    site = rep["security"]["sites"][0]
    assert site["score"] == 72 and site["critical"] == 1 and rep["security"]["hardening_runs"] == 1
    md = monthly_report.to_markdown(rep)
    assert "## Security" in md and "72 (C)" in md and "critical security finding" in md
    assert "Security hardening" in md  # listed under Changes too
