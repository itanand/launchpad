"""Plan -> approval gate -> execute, with a fake ansible runner emitting realistic events."""

import json

import pytest
from sqlalchemy import select

from app.models import AuditLog, Deployment, DeploymentStatus, Run, RunKind, RunStatus, Secret, SecretKind
from app.services import deploy
from app.services.ansible_run import PlaybookOutcome
from app.services.masking import MASK
from tests.conftest import auth_headers
from tests.test_clients_deployments import make_client
from tests.test_inventory import inv, tier2


def ev(event, role=None, task="t", host="erp-01", res=None, stdout="", ignore=False):
    data = {"host": host, "task": task, "res": res or {}}
    if role:
        data["role"] = role
    if ignore:
        data["ignore_errors"] = True
    return {"event": event, "event_data": data, "stdout": stdout}


class FakeRunner:
    """Records calls; replays a script of events. `fail_in` makes a role fail."""

    def __init__(self):
        self.calls = []
        self.fail_in = None
        self.changed = True

    def __call__(self, playbook, inventory, private_key, *, extravars, check, on_event, timeout, tags=None):
        self.calls.append({"playbook": playbook, "inventory": inventory, "extravars": extravars, "check": check, "tags": tags})
        secret = extravars["lp_db_root_password"]
        on_event(ev("playbook_on_task_start", task="Gathering Facts"))
        on_event(ev("runner_on_ok", task="Gathering Facts", stdout="ok: [erp-01]"))
        for role, _ in deploy.STEPS[1:-1]:
            if tags is not None and role not in tags:
                continue
            on_event(ev("playbook_on_task_start", role=role, task=f"{role} main"))
            if role == self.fail_in:
                on_event(ev("runner_on_failed", role=role, task=f"{role} main",
                            res={"msg": f"boom with {secret}"}, stdout=f"fatal: [erp-01]: FAILED! password={secret}"))
                return PlaybookOutcome(rc=2, status="failed", stdout="")
            res = {"changed": self.changed}
            if role == "common" and self.changed:
                res["diff"] = {"before": "a\n", "after": "b\n", "before_header": "/etc/x"}
            on_event(ev("runner_on_ok", role=role, task=f"{role} main", res=res,
                        stdout=f"{'changed' if self.changed else 'ok'}: [erp-01] using {secret}"))
            on_event(ev("runner_on_skipped", role=role, task=f"{role} skip"))
        on_event(ev("playbook_on_task_start", task=deploy.REPORT_TASK))
        on_event(ev("runner_on_ok", task=deploy.REPORT_TASK, res={"msg": {
            "system": ["Ubuntu=24.04.1 LTS (Noble Numbat)", "MariaDB=mariadb from 11.8.3-MariaDB", "Redis=7.0.15"],
            "user": "['Node.js=v24.11.0', 'Yarn=1.22.22']",
            "apps": '[{"app": "frappe", "version": "16.2.0"}, {"app": "erpnext", "version": "16.1.0"}]',
        }}))
        return PlaybookOutcome(rc=0, status="successful", stdout="")


@pytest.fixture
def runner(monkeypatch):
    from app.db import SessionLocal
    from app.workers import tasks

    fake = FakeRunner()

    def enqueue(run_id):
        with SessionLocal() as s:
            deploy.execute(s, s.get(Run, run_id), runner=fake)
        return "task-1"

    monkeypatch.setattr(tasks, "enqueue_deploy", enqueue)
    return fake


def ready_deployment(client, db, headers, env="staging", **kw):
    c = make_client(client, headers)
    servers = kw.pop("servers", None) or [{
        "hostname": "erp-01", "public_ip": "203.0.113.10", "roles": ["web", "app", "db"],
        "vcpu": 4, "ram_gb": 8, "disk_gb": 80, "environment": env,
    }]
    dep = client.post("/api/deployments", json={**inv(servers=servers, **kw), "client_id": c["id"]}, headers=headers)
    assert dep.status_code == 201, dep.text
    d = db.get(Deployment, __import__("uuid").UUID(dep.json()["id"]))
    d.status = DeploymentStatus.preflight_passed  # as if preflight passed
    db.commit()
    return dep.json()


def test_plan_requires_passed_preflight(client, engineer, runner):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    dep = client.post("/api/deployments", json={**inv(), "client_id": c["id"]}, headers=h).json()
    resp = client.post(f"/api/deployments/{dep['id']}/plan", headers=h)
    assert resp.status_code == 409 and "preflight" in resp.json()["detail"]


def test_tier2_plan_uses_tier2_playbook_and_private_db(client, db, engineer, runner):
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h, tier=2, servers=tier2())
    resp = client.post(f"/api/deployments/{dep['id']}/plan", headers=h)
    assert resp.status_code == 202, resp.text
    call = runner.calls[-1]
    assert call["playbook"].endswith("tier2.yml")
    ev_ = call["extravars"]
    db_srv = next(s for s in tier2() if s["roles"] == ["db"])
    app_srv = next(s for s in tier2() if "app" in s["roles"])
    assert ev_["lp_db_host"] == db_srv["private_ip"] == ev_["lp_db_bind_address"]
    assert ev_["lp_app_private_ips"] == [app_srv["private_ip"]]
    assert ev_["lp_db_login_scope"] == app_srv["private_ip"]
    assert ev_["lp_shared_files"] is False and ev_["lp_web_private_ips"] == []
    groups = call["inventory"]["all"]["children"]
    assert list(groups["db"]["hosts"]) == [db_srv["hostname"]]
    assert list(groups["app"]["hosts"]) == list(groups["web"]["hosts"]) == [app_srv["hostname"]]


def test_full_flow_plan_approve_execute_then_noop(client, db, engineer, runner):
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)

    # --- plan
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=h)
    assert plan.status_code == 202, plan.text
    plan = client.get(f"/api/runs/{plan.json()['id']}", headers=h).json()
    assert plan["kind"] == "plan" and plan["status"] == "succeeded"
    assert runner.calls[0]["check"] is True
    assert runner.calls[0]["playbook"].endswith("tier1.yml")
    assert [s["status"] for s in plan["steps"]] == ["succeeded"] * len(deploy.STEPS)
    changed = [t for t in plan["result"]["tasks"] if t["status"] == "changed"]
    assert changed and "+b" in changed[0]["diff"]
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).json()["status"] == "planned"

    # Credentials were generated once, encrypted, and masked out of every log.
    creds = db.scalars(select(Secret).where(Secret.kind.in_([SecretKind.db_root_password, SecretKind.admin_password]))).all()
    assert len(creds) == 2
    secret_value = runner.calls[0]["extravars"]["lp_db_root_password"]
    full = json.dumps(plan)
    assert secret_value not in full and MASK in full

    # Extra vars: app order and tier
    ev_ = runner.calls[0]["extravars"]
    assert ev_["lp_tier"] == 1 and ev_["lp_db_host"] == "localhost"
    assert [a["name"] for a in ev_["lp_apps"]] == ["erpnext"]

    # --- approve (the gate) -> execute
    ex = client.post(f"/api/runs/{plan['id']}/approve", headers=h)
    assert ex.status_code == 202, ex.text
    ex = client.get(f"/api/runs/{ex.json()['id']}", headers=h).json()
    assert ex["kind"] == "execute" and ex["status"] == "succeeded"
    assert ex["approved_by_name"] == engineer.full_name and ex["approved_at"]
    installed = ex["result"]["installed"]["erp-01"]
    assert installed["software"]["Node.js"] == "v24.11.0" and installed["software"]["Redis"] == "7.0.15"
    assert installed["apps"][1] == {"app": "erpnext", "version": "16.1.0"}
    assert ex["steps"][-1]["name"] == "Installed software report" and ex["steps"][-1]["status"] == "succeeded"
    assert ex["plan_run_id"] == plan["id"]
    assert runner.calls[1]["check"] is False
    assert runner.calls[1]["extravars"]["lp_db_root_password"] == secret_value  # same creds reused
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).json()["status"] == "succeeded"
    actions = [a.action for a in db.scalars(select(AuditLog))]
    assert "run.approved" in actions

    # The same plan can't be approved twice.
    assert client.post(f"/api/runs/{plan['id']}/approve", headers=h).status_code == 409

    # --- second run on the same server: no changes -> noop
    runner.changed = False
    plan2 = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    ex2 = client.post(f"/api/runs/{plan2['id']}/approve", headers=h).json()
    ex2 = client.get(f"/api/runs/{ex2['id']}", headers=h).json()
    assert ex2["status"] == "succeeded" and ex2["summary"]["noop"] is True and ex2["summary"]["changed"] == 0


def test_failure_stops_and_reports_step(client, db, engineer, runner):
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    runner.fail_in = "bench"
    ex = client.post(f"/api/runs/{plan['id']}/approve", headers=h).json()
    ex = client.get(f"/api/runs/{ex['id']}", headers=h).json()
    assert ex["status"] == "failed"
    assert "step 5 (Python, Node.js, wkhtmltopdf & bench)" in ex["error_summary"]
    statuses = [s["status"] for s in ex["steps"]]
    assert statuses[:4] == ["succeeded"] * 4 and statuses[4] == "failed"
    assert statuses[5:] == ["pending"] * (len(deploy.STEPS) - 5)
    secret_value = runner.calls[-1]["extravars"]["lp_db_root_password"]
    assert secret_value not in json.dumps(ex)
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).json()["status"] == "failed"


def test_production_needs_admin_approval(client, db, admin, engineer, runner):
    eh = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, eh, env="production")
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=eh).json()
    resp = client.post(f"/api/runs/{plan['id']}/approve", headers=eh)
    assert resp.status_code == 403 and "admin" in resp.json()["detail"]
    ah = auth_headers(client, admin.email)
    assert client.post(f"/api/runs/{plan['id']}/approve", headers=ah).status_code == 202


def test_only_latest_successful_plan_can_be_approved(client, db, engineer, runner):
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    old = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    client.post(f"/api/deployments/{dep['id']}/plan", headers=h)
    resp = client.post(f"/api/runs/{old['id']}/approve", headers=h)
    assert resp.status_code == 409 and "newer plan" in resp.json()["detail"]

    runner.fail_in = "common"
    failed = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    assert client.post(f"/api/runs/{failed['id']}/approve", headers=h).status_code == 409


def test_execute_refuses_without_recorded_approval(client, db, engineer, runner):
    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, __import__("uuid").UUID(dep_json["id"]))
    deploy.ensure_credentials(db, dep, engineer)
    run = deploy.create_run(db, dep, RunKind.execute, engineer, status=RunStatus.pending)
    db.commit()
    deploy.execute(db, run, runner=runner)
    assert run.status == RunStatus.failed and "no recorded approval" in run.error_summary
    assert runner.calls == []  # nothing touched the server


def test_stream_emits_logs_state_and_end(client, db, engineer, runner):
    from app.api.runs import run_events

    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    frames = list(run_events(__import__("uuid").UUID(plan["id"]), poll=0.01, max_seconds=5))
    kinds = [f.split("\n", 1)[0] for f in frames if f.startswith("event:")]
    assert "event: log" in kinds and "event: state" in kinds and kinds[-1] == "event: end"
    assert all(runner.calls[0]["extravars"]["lp_db_root_password"] not in f for f in frames)


def test_reveal_secret_cli_is_audited(client, db, engineer, runner, capsys):
    from app import cli

    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    client.post(f"/api/deployments/{dep['id']}/plan", headers=h)
    assert cli.main(["reveal-secret", dep["site_name"], "site_admin_password", "tester"]) == 0
    assert capsys.readouterr().out.strip() == runner.calls[0]["extravars"]["lp_admin_password"]
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "secret.accessed")).all()
    assert any("cli reveal by tester" in str(e.details) for e in entries)
