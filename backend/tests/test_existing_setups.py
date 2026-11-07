"""Projects/stages and existing (monitor-only) client setups: the scan, the agent-only install, and
the guarantees that keep Launchpad from changing a client's running setup."""

import importlib.util
import json
import uuid
from pathlib import Path

import pytest
import yaml
from sqlalchemy import func, select

from app.core.config import get_settings
from app.models import Deployment, Run, RunKind, Secret, SecretKind
from app.services import deploy, existing, preflight
from app.services.ansible_run import PlaybookOutcome
from tests.conftest import auth_headers
from tests.test_clients_deployments import make_client
from tests.test_deploy import ev, inv

ANSIBLE = Path(get_settings().ansible_dir)


# --------------------------------------------------------------------------- helpers


def new_project(client, h, client_id, **kw):
    r = client.post(f"/api/clients/{client_id}/projects", json={"name": "ERPNext rollout", **kw}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def stage(project, name):
    return next(s for s in project["stages"] if s["name"] == name)


def existing_body(c, project, stage_name="UAT", **kw):
    return {
        "client_id": c["id"], "project_id": project["id"], "stage_id": stage(project, stage_name)["id"],
        "name": "Acme live ERP", "site_name": "erp.acme.com",
        "servers": [{"hostname": "acme-erp", "public_ip": "203.0.113.20", "ssh_user": "ubuntu", "roles": ["web", "app", "db"]}],
        **kw,
    }


def make_existing(client, h, stage_name="UAT", **kw):
    c = make_client(client, h)
    assert client.get(f"/api/clients/{c['id']}/ssh-key", headers=h).json()["exists"]  # made with the client
    project = new_project(client, h, c["id"])
    r = client.post("/api/existing-setups", json=existing_body(c, project, stage_name, **kw), headers=h)
    assert r.status_code == 201, r.text
    return c, project, r.json()


def bench(path="/home/frappe/frappe-bench", user="frappe", **kw):
    return {"path": path, "name": path.rsplit("/", 1)[1], "user": user, "sites": ["erp.acme.com"],
            "apps": [{"app": "frappe", "version": "15.40.1"}, {"app": "erpnext", "version": "15.35.0"}],
            "frappe_version": "15.40.1", "python": "3.11.6",
            "ports": {"redis_cache": 13000, "redis_queue": 11000, "redis_socketio": 12000, "webserver_port": 8000, "socketio_port": 9000},
            "supervisor_conf": True, "nginx_conf": True, "siblings": [path.rsplit("/", 1)[1], ".bashrc"], **kw}


def scan_report(benches=None, python="3.10.12", sudo=True):
    return {"distribution": "Ubuntu", "distribution_version": "22.04", "vcpus": "4", "memtotal_mb": "8000", "sudo_ok": sudo,
            "scan": json.dumps({"python3": python, "benches": [bench()] if benches is None else benches,
                                "listening": [22, 80, 443, 3306, 6379, 8000, 9000, 11000, 12000, 13000],
                                "services": {"mariadb": True, "nginx": True, "supervisor": True}})}


@pytest.fixture
def scan(monkeypatch):
    """Run an existing setup's preflight (the scan) inline with a scripted report."""
    from app.db import SessionLocal
    from app.workers import tasks

    state = {"report": scan_report(), "calls": [], "unreachable": {}}

    def fake(playbook, inventory, private_key, on_line=None):
        state["calls"].append(playbook)
        out = PlaybookOutcome(rc=0, status="successful", stdout="scan done")
        out.reports = {h: state["report"] for h in inventory["all"]["hosts"]} if state["report"] else {}
        out.unreachable = dict(state["unreachable"])
        return out

    def enqueue(run_id):
        with SessionLocal() as s:
            preflight.execute(s, s.get(Run, run_id), runner=fake)
        return "scan-task"

    monkeypatch.setattr(tasks, "enqueue_preflight", enqueue)
    return state


class AgentRunner:
    """Stands in for ansible-runner on the agent-only playbook."""

    def __init__(self):
        self.calls = []

    def __call__(self, playbook, inventory, private_key, *, extravars, check, on_event, timeout, tags=None):
        self.calls.append({"playbook": playbook, "inventory": inventory, "extravars": extravars, "check": check, "tags": tags})
        on_event(ev("playbook_on_task_start", task="Check the system Python (the agent needs 3.8 or newer)"))
        on_event(ev("runner_on_ok", task="Check the system Python (the agent needs 3.8 or newer)", stdout="ok: [acme-erp]"))
        on_event(ev("playbook_on_task_start", role="monitoring", task="Install the agent"))
        on_event(ev("runner_on_ok", role="monitoring", task="Install the agent", res={"changed": True}, stdout="changed: [acme-erp]"))
        return PlaybookOutcome(rc=0, status="successful", stdout="")


@pytest.fixture
def agent_runner(monkeypatch):
    from app.db import SessionLocal
    from app.workers import tasks

    fake = AgentRunner()

    def enqueue(run_id):
        with SessionLocal() as s:
            deploy.execute(s, s.get(Run, run_id), runner=fake)
        return "deploy-task"

    monkeypatch.setattr(tasks, "enqueue_deploy", enqueue)
    monkeypatch.setattr(get_settings(), "launchpad_public_url", "https://launchpad.example.com")
    return fake


# --------------------------------------------------------------------------- projects and stages


def test_projects_get_default_stages_and_can_be_edited(client, engineer, admin):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    p = new_project(client, h, c["id"])
    assert [(s["name"], s["is_production"]) for s in p["stages"]] == [
        ("Production", True), ("UAT", False), ("Staging", False), ("Development", False)]
    assert client.post(f"/api/clients/{c['id']}/projects", json={"name": "erpnext ROLLOUT"}, headers=h).status_code == 409
    custom = new_project(client, h, c["id"], name="HR portal", stages=[{"name": "Live", "is_production": True}, {"name": "QA"}])
    assert [s["name"] for s in custom["stages"]] == ["Live", "QA"]
    assert client.post(f"/api/clients/{c['id']}/projects", json={"name": "Dup", "stages": [{"name": "A"}, {"name": "a"}]},
                       headers=h).status_code == 422

    p = client.post(f"/api/projects/{p['id']}/stages", json={"name": "Training"}, headers=h).json()
    assert p["stages"][-1]["name"] == "Training" and p["stages"][-1]["position"] == 4
    assert client.post(f"/api/projects/{p['id']}/stages", json={"name": "uat"}, headers=h).status_code == 409
    uat = stage(p, "UAT")
    assert client.patch(f"/api/stages/{uat['id']}", json={"name": "Pre-prod"}, headers=h).status_code == 200
    # Production-ness decides who approves runs, so only an admin changes it.
    assert client.patch(f"/api/stages/{uat['id']}", json={"is_production": True}, headers=h).status_code == 403
    assert client.delete(f"/api/stages/{stage(p, 'Production')['id']}", headers=h).status_code == 403
    ha = auth_headers(client, admin.email)
    assert stage(client.patch(f"/api/stages/{uat['id']}", json={"is_production": True}, headers=ha).json(), "Pre-prod")["is_production"]
    listed = client.get(f"/api/clients/{c['id']}/projects", headers=h).json()
    assert [x["name"] for x in listed] == ["ERPNext rollout", "HR portal"]


def test_stages_and_projects_with_setups_cant_be_removed(client, db, engineer):
    h = auth_headers(client, engineer.email)
    _, project, dep = make_existing(client, h)
    assert client.delete(f"/api/stages/{dep['stage_id']}", headers=h).status_code == 409
    assert client.delete(f"/api/projects/{project['id']}", headers=h).status_code == 409
    listed = client.get(f"/api/clients/{project['client_id']}/projects", headers=h).json()[0]
    assert listed["setup_count"] == 1 and stage(listed, "UAT")["setup_count"] == 1
    assert client.delete(f"/api/stages/{stage(project, 'Staging')['id']}", headers=h).status_code == 200


def test_install_deployments_can_belong_to_a_stage(client, db, engineer, admin):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    p = new_project(client, h, c["id"])
    servers = [{"hostname": "erp-01", "public_ip": "203.0.113.10", "roles": ["web", "app", "db"], "vcpu": 4, "ram_gb": 8, "disk_gb": 80}]
    body = {**inv(servers=servers), "client_id": c["id"], "project_id": p["id"], "stage_id": stage(p, "Production")["id"]}
    d = client.post("/api/deployments", json=body, headers=h)
    assert d.status_code == 201, d.text
    out = d.json()
    assert out["kind"] == "install" and out["stage_name"] == "Production" and out["project_name"] == "ERPNext rollout"
    # Servers are "staging", but the production stage still means only an admin approves.
    assert out["is_production"] is True
    assert deploy.requires_admin(db.get(Deployment, uuid.UUID(out["id"])))
    # Moving out of production is an admin decision.
    move = {"project_id": p["id"], "stage_id": stage(p, "UAT")["id"]}
    assert client.patch(f"/api/deployments/{out['id']}/assignment", json=move, headers=h).status_code == 403
    moved = client.patch(f"/api/deployments/{out['id']}/assignment", json=move, headers=auth_headers(client, admin.email)).json()
    assert moved["stage_name"] == "UAT" and moved["is_production"] is False
    assert client.patch(f"/api/deployments/{out['id']}/assignment", json={"bench_path": "/opt/x"}, headers=h).status_code == 422


# --------------------------------------------------------------------------- registering an existing setup


def test_register_existing_setup_validates_and_stores_no_passwords(client, db, engineer):
    h = auth_headers(client, engineer.email)
    c, project, dep = make_existing(client, h, stage_name="Production")
    assert dep["kind"] == "existing" and dep["status"] == "validated" and dep["frappe_version"] == "unknown"
    assert dep["servers"][0]["environment"] == "production" and dep["is_production"] is True
    assert dep["bench_path"] is None  # left for the scan to find
    assert db.scalar(select(func.count()).select_from(Secret).where(Secret.deployment_id == uuid.UUID(dep["id"]))) == 0
    assert [d["id"] for d in client.get("/api/deployments?kind=existing", headers=h).json()] == [dep["id"]]
    assert client.get("/api/deployments?kind=install", headers=h).json() == []

    other = make_client(client, h, name="Other Co", code="other")
    other_project = new_project(client, h, other["id"])
    bad = [
        {**existing_body(c, project), "site_name": "erp.acme.com"},  # duplicate site
        {**existing_body(c, other_project)},  # another client's project
        {**existing_body(c, project), "stage_id": stage(other_project, "UAT")["id"]},  # another project's stage
    ]
    assert [client.post("/api/existing-setups", json=b, headers=h).status_code for b in bad] == [409, 422, 422]
    invalid = [
        {**existing_body(c, project, site_name="b.acme.com"), "servers": [{"hostname": "db1", "public_ip": "203.0.113.9", "roles": ["db"]}]},
        existing_body(c, project, site_name="c.acme.com", bench_path="relative/path"),
        existing_body(c, project, site_name="d.acme.com", bench_path="/home/frappe/../root"),
        existing_body(c, project, site_name="e.acme.com", bench_user="Bad User"),
    ]
    assert [client.post("/api/existing-setups", json=b, headers=h).status_code for b in invalid] == [422, 422, 422, 422]


def test_existing_setup_is_always_removable(client, db, engineer):
    h = auth_headers(client, engineer.email)
    _, _, dep = make_existing(client, h)
    d = db.get(Deployment, uuid.UUID(dep["id"]))
    d.status = "succeeded"
    db.commit()
    assert client.delete(f"/api/deployments/{dep['id']}", headers=h).status_code == 204


# --------------------------------------------------------------------------- the read-only scan


def test_scan_finds_the_bench_and_suggests_a_free_one(client, db, engineer, scan):
    h = auth_headers(client, engineer.email)
    _, _, dep = make_existing(client, h)
    r = client.post(f"/api/deployments/{dep['id']}/preflight", headers=h)
    assert r.status_code == 202, r.text
    assert scan["calls"][0].endswith("discover.yml")  # never preflight.yml or a tier playbook
    run = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert run["status"] == "succeeded", run
    checks = {c["id"]: c["status"] for c in run["result"]["servers"][0]["checks"]}
    assert checks == {"ssh": "pass", "os": "pass", "sudo": "pass", "python": "pass", "bench": "pass"}
    out = client.get(f"/api/deployments/{dep['id']}", headers=h).json()
    assert out["status"] == "preflight_passed"
    assert (out["bench_path"], out["bench_user"], out["frappe_version"]) == ("/home/frappe/frappe-bench", "frappe", "15.40.1")
    found = out["discovery"]["servers"]["acme-erp"]
    assert {a["app"] for a in found["benches"][0]["apps"]} == {"frappe", "erpnext"} and out["apps"] == []
    assert found["monitored_bench"] == "/home/frappe/frappe-bench"
    assert found["new_bench"]["name"] == "frappe-bench-2" and found["new_bench"]["path"] == "/home/frappe/frappe-bench-2"
    assert found["new_bench"]["ports"] == {"redis_cache": 13001, "redis_queue": 11001, "redis_socketio": 12001,
                                           "webserver_port": 8001, "socketio_port": 9001}


def test_scan_fails_clearly_when_the_bench_is_unclear(client, db, engineer, scan):
    h = auth_headers(client, engineer.email)
    _, _, dep = make_existing(client, h)
    scan["report"] = scan_report(benches=[bench(), bench("/home/erp/frappe-bench", "erp")])
    run = client.get(f"/api/runs/{client.post(f'/api/deployments/{dep['id']}/preflight', headers=h).json()['id']}", headers=h).json()
    assert run["status"] == "failed"
    b = next(c for c in run["result"]["servers"][0]["checks"] if c["id"] == "bench")
    assert b["status"] == "fail" and "Several benches" in b["detail"] and "/home/erp/frappe-bench" in b["detail"]
    assert client.post(f"/api/deployments/{dep['id']}/plan", headers=h).status_code == 409  # can't plan before a passing scan

    # Picking one fixes it; a wrong owner is caught.
    client.patch(f"/api/deployments/{dep['id']}/assignment", json={"bench_path": "/home/erp/frappe-bench", "bench_user": "frappe"}, headers=h)
    run = client.get(f"/api/runs/{client.post(f'/api/deployments/{dep['id']}/preflight', headers=h).json()['id']}", headers=h).json()
    assert "belongs to erp" in next(c for c in run["result"]["servers"][0]["checks"] if c["id"] == "bench")["detail"]
    client.patch(f"/api/deployments/{dep['id']}/assignment", json={"bench_user": "erp"}, headers=h)
    run = client.get(f"/api/runs/{client.post(f'/api/deployments/{dep['id']}/preflight', headers=h).json()['id']}", headers=h).json()
    assert run["status"] == "succeeded"


def test_scan_reports_old_python_missing_sudo_and_unreachable(client, db, engineer, scan):
    h = auth_headers(client, engineer.email)
    _, _, dep = make_existing(client, h)
    scan["report"] = scan_report(python="3.6.9", sudo=False, benches=[bench(python="3.8.10")])
    run = client.get(f"/api/runs/{client.post(f'/api/deployments/{dep['id']}/preflight', headers=h).json()['id']}", headers=h).json()
    checks = {c["id"]: c for c in run["result"]["servers"][0]["checks"]}
    assert checks["python"]["status"] == "fail" and checks["sudo"]["status"] == "fail"
    assert checks["bench_python"]["status"] == "warn"
    scan["report"], scan["unreachable"] = None, {"acme-erp": "Permission denied (publickey)"}
    run = client.get(f"/api/runs/{client.post(f'/api/deployments/{dep['id']}/preflight', headers=h).json()['id']}", headers=h).json()
    checks = {c["id"]: c for c in run["result"]["servers"][0]["checks"]}
    assert checks["ssh"]["status"] == "fail" and "authorized_keys" in checks["ssh"]["detail"]
    assert checks["bench"]["status"] == "skip"


# --------------------------------------------------------------------------- agent-only install


def test_agent_install_runs_only_the_agent_playbook(client, db, engineer, scan, agent_runner):
    h = auth_headers(client, engineer.email)
    _, _, dep = make_existing(client, h)
    client.post(f"/api/deployments/{dep['id']}/preflight", headers=h)
    plan = client.post(f"/api/deployments/{dep['id']}/plan?scope=monitoring", headers=h)
    assert plan.status_code == 202, plan.text
    call = agent_runner.calls[-1]
    assert call["playbook"].endswith("agent.yml") and call["check"] is True and call["tags"] is None
    xv = call["extravars"]
    assert xv["lp_bench_user"] == "frappe" and xv["lp_bench_path"] == "/home/frappe/frappe-bench"
    assert not any("password" in k or "admin" in k or k.startswith("lp_backup") for k in xv)
    assert "lp_agent_token" in call["inventory"]["all"]["hosts"]["acme-erp"]
    p = client.get(f"/api/runs/{plan.json()['id']}", headers=h).json()
    assert [s["name"] for s in p["steps"]] == [name for _, name in existing.STEPS]
    assert all(s["status"] == "succeeded" for s in p["steps"])

    ex = client.post(f"/api/runs/{p['id']}/approve", headers=h)
    assert ex.status_code == 202, ex.text
    assert agent_runner.calls[-1]["check"] is False and agent_runner.calls[-1]["playbook"].endswith("agent.yml")
    assert client.get(f"/api/runs/{ex.json()['id']}", headers=h).json()["status"] == "succeeded"
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).json()["status"] == "succeeded"
    # No verification (it logs in as Administrator) and no Launchpad-made database passwords.
    assert db.scalar(select(func.count()).select_from(Run).where(Run.kind == RunKind.verify)) == 0
    kinds = set(db.scalars(select(Secret.kind).where(Secret.deployment_id == uuid.UUID(dep["id"]))))
    assert SecretKind.db_root_password not in kinds and SecretKind.admin_password not in kinds

    assert client.post(f"/api/deployments/{dep['id']}/verify", headers=h).status_code == 409
    r = client.post(f"/api/deployments/{dep['id']}/restore-tests", json={}, headers=h)
    assert r.status_code == 409 and "root password" in r.json()["detail"]


def test_production_stage_agent_install_needs_an_admin(client, db, engineer, admin, scan, agent_runner):
    h = auth_headers(client, engineer.email)
    _, _, dep = make_existing(client, h, stage_name="Production")
    client.post(f"/api/deployments/{dep['id']}/preflight", headers=h)
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    assert client.post(f"/api/runs/{plan['id']}/approve", headers=h).status_code == 403
    assert client.post(f"/api/runs/{plan['id']}/approve", headers=auth_headers(client, admin.email)).status_code == 202


# --------------------------------------------------------------------------- pure helpers


def test_new_bench_suggestion_skips_taken_names_and_ports():
    benches = [bench(), bench("/home/frappe/frappe-bench-2", siblings=["frappe-bench", "frappe-bench-2", "frappe-bench-3"],
                              ports={"redis_cache": 13001, "redis_queue": 11001, "webserver_port": 8001})]
    s = existing.suggest_new_bench(benches, [8002, 22], "/home/frappe")
    assert s["name"] == "frappe-bench-4"
    assert s["ports"]["webserver_port"] == 8003 and s["ports"]["redis_queue"] == 11003  # 8002 is listening
    assert existing.suggest_new_bench([], [], "/home/erp")["path"] == "/home/erp/frappe-bench"


def test_pick_bench_and_tier():
    one = [bench()]
    assert existing.pick_bench(one, None, None)[0]["path"] == "/home/frappe/frappe-bench"
    assert existing.pick_bench([], None, None)[0] is None
    assert "No bench at /x" in existing.pick_bench(one, None, "/x")[1]
    assert existing.tier_for([{"roles": ["web", "app", "db"]}]) == 1
    assert existing.tier_for([{"roles": ["app"]}, {"roles": ["db"]}]) == 2
    assert existing.tier_for([{"roles": ["web"]}, {"roles": ["app"]}, {"roles": ["db"]}]) == 3
    assert existing.valid_bench_path("/home/erp/bench-1") and not existing.valid_bench_path("/home/a b")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_agent_and_probe_follow_the_configured_bench():
    agent = _load(ANSIBLE / "roles" / "monitoring" / "files" / "lp_agent.py", "lp_agent_existing")
    agent.configure_bench("erp", "/home/erp/erp-bench/")
    assert agent.PROBE[:5] == ["sudo", "-n", "-u", "erp", "/home/erp/erp-bench/env/bin/python"]
    assert agent.COMMON_SITE_CONFIG == "/home/erp/erp-bench/sites/common_site_config.json"
    agent.configure_bench(None, None)
    assert agent.PROBE[3] == "frappe" and "/home/frappe/frappe-bench/" in agent.PROBE[4]
    probe = _load(ANSIBLE / "roles" / "monitoring" / "files" / "lp_frappe_probe.py", "lp_probe_existing")
    assert probe._bench_from_python("/home/erp/erp-bench/env/bin/python") == "/home/erp/erp-bench"
    assert probe._bench_from_python("/home/erp/erp-bench/env/bin/python3.11") == "/home/erp/erp-bench"
    assert probe._bench_from_python("/usr/bin/python3") is None


def test_discover_script_parses_ports_and_benches(tmp_path, monkeypatch):
    import sys
    import types

    monkeypatch.setitem(sys.modules, "pwd", sys.modules.get("pwd") or types.ModuleType("pwd"))  # Windows dev machines
    disc = _load(ANSIBLE / "playbooks" / "files" / "lp_discover.py", "lp_discover")
    assert disc.port_of("redis://127.0.0.1:13000") == 13000 and disc.port_of(8000) == 8000 and disc.port_of("9000") == 9000
    assert disc.port_of("redis://localhost") is None and disc.port_of(True) is None


# --------------------------------------------------------------------------- playbooks


def test_agent_playbook_changes_nothing_but_the_agent():
    play = yaml.safe_load((ANSIBLE / "playbooks" / "agent.yml").read_text(encoding="utf-8"))[0]
    assert "roles" not in play
    assert play["tasks"] == [{"name": "Launchpad agent only", "ansible.builtin.import_role": {"name": "monitoring", "tasks_from": "agent.yml"}}]
    text = (ANSIBLE / "roles" / "monitoring" / "tasks" / "agent.yml").read_text(encoding="utf-8")
    text += (ANSIBLE / "playbooks" / "agent.yml").read_text(encoding="utf-8")
    for forbidden in ("ansible.builtin.apt", "community.general.ufw", "node_exporter", "mysql_", "bench setup", "supervisorctl restart",
                      "supervisorctl reread", "nginx -s", "ansible.builtin.package"):
        assert forbidden not in text, forbidden
    main = (ANSIBLE / "roles" / "monitoring" / "tasks" / "main.yml").read_text(encoding="utf-8")
    assert "import_tasks: agent.yml" in main


def test_discover_playbook_is_read_only():
    play = yaml.safe_load((ANSIBLE / "playbooks" / "discover.yml").read_text(encoding="utf-8"))[0]
    assert play["become"] is False
    for task in play["tasks"]:
        module = next(k for k in task if k.startswith("ansible.builtin."))
        assert module in {"ansible.builtin.setup", "ansible.builtin.command", "ansible.builtin.script", "ansible.builtin.debug"}
        if module in ("ansible.builtin.command", "ansible.builtin.script"):
            assert task["changed_when"] is False
    assert any(t["name"] == existing.REPORT_TASK for t in play["tasks"])
