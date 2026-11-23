"""Phase 18: app hosting (hosting servers, apps, deploys, rollbacks, actions, previews, webhooks, add-ons, health),
with fake Ansible runs. The rules are the point: hosting servers never mix with Frappe, variables are write-only and
masked, production deploys wait for an admin, and a failed deploy never takes the live release down."""

import hashlib
import hmac
import json
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Deployment, DeploymentStatus, Run, RunKind, RunStatus, Secret
from app.models.base import utcnow
from app.models.hosting import HostingApp, HostingAppState, HostingRelease
from app.services import alerts, deploy, hosting, monthly_report
from app.services.ansible_run import PlaybookOutcome
from tests.conftest import auth_headers
from tests.test_deploy import ev
from tests.test_existing_setups import new_project, stage

ANSIBLE = Path(get_settings().ansible_dir)


# --------------------------------------------------------------------------- helpers


def make_client(client, h, code="acme"):
    c = client.post("/api/clients", json={"name": f"{code.title()} Corp", "code": code}, headers=h)
    assert c.status_code == 201, c.text
    return c.json()


def make_setup(client, h, stage_name="Staging", code="acme", servers=None):
    c = make_client(client, h, code)
    p = new_project(client, h, c["id"], name="Web")
    body = {"client_id": c["id"], "project_id": p["id"], "stage_id": stage(p, stage_name)["id"], "name": f"{code}-web-{stage_name.lower()}",
            "acme_email": "ops@acme.example",
            "servers": servers or [{"hostname": "host-01", "public_ip": "203.0.113.20", "vcpu": 2, "ram_gb": 4, "disk_gb": 40}]}
    r = client.post("/api/hosting/setups", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def mark_prepared(db, setup_id):
    """As if Prepare ran: a succeeded execute run."""
    dep = db.get(Deployment, uuid.UUID(setup_id))
    run = Run(deployment_id=dep.id, kind=RunKind.execute, status=RunStatus.succeeded, approved_at=utcnow(),
              finished_at=utcnow())
    dep.status = DeploymentStatus.succeeded
    db.add(run)
    db.commit()


def app_body(setup, **kw):
    return {"server_id": setup["servers"][0]["id"], "name": "shop", "repo_url": "https://github.com/acme/shop.git",
            "branch": "main", "platform": "nextjs", "domains": ["shop.acme.example"], **kw}


class FakeHostingRunner:
    """Fake runner for hosting_app.yml: emits the deploy steps, a result, or logs; can fail at the health check."""

    def __init__(self):
        self.calls = []
        self.fail_health = False
        self.commit = "a1b2c3d4e5f6"

    def __call__(self, playbook, inventory, private_key, *, extravars, on_event, timeout, check=False, tags=None):
        self.calls.append({"playbook": Path(playbook).name, "extravars": json.loads(json.dumps(extravars)), "inventory": inventory})
        host = next(iter(inventory["all"]["hosts"]))
        out = PlaybookOutcome()
        action = extravars["lp_app_action"]
        env_values = list(extravars["lp_app_env_runtime"].values()) + list(extravars["lp_app_env_build"].values())
        if action == "deploy":
            for t in ("Clone - get the code (main)", "Build - build the image", "Start - run the new container",
                      "Health - wait for the app"):
                on_event(ev("playbook_on_task_start", task=t, host=host))
                # A noisy build prints a variable's value: it must be masked.
                on_event(ev("runner_on_ok", task=t, host=host, stdout=f"ok: [{host}] {t} {' '.join(env_values)}"))
                if t.startswith("Health") and self.fail_health:
                    on_event(ev("runner_on_failed", task="Failed - stop here", host=host,
                                res={"msg": "The new release didn't start or didn't pass its health check"}))
                    out.failed[host] = "health"
                    out.rc, out.status = 2, "failed"
                    return out
            for t in ("Switch - point Caddy at the new container", "Cleanup - stop the previous container"):
                on_event(ev("playbook_on_task_start", task=t, host=host))
                on_event(ev("runner_on_ok", task=t, host=host, stdout=f"changed: [{host}]"))
            on_event(ev("runner_on_ok", task=hosting.RESULT_TASK, host=host,
                        res={"msg": {"commit": self.commit, "image": extravars["lp_app"]["image_tag"],
                                     "slot": extravars["lp_app"]["slot"], "port": 20000}}))
        elif action == "logs":
            on_event(ev("runner_on_ok", task=hosting.LOGS_TASK, host=host,
                        res={"msg": {"lines": ["2026-11-24T10:00:00Z listening on 3000", "token=s3cr3t-value-123"]}}))
        else:
            on_event(ev("playbook_on_task_start", task=f"{action} the app container", host=host))
            on_event(ev("runner_on_ok", task=f"{action} the app container", host=host, stdout=f"changed: [{host}]"))
        return out


@pytest.fixture
def hrun(monkeypatch):
    """Approved app runs execute inline (as the worker would)."""
    from app.db import SessionLocal
    from app.workers import tasks

    fake = FakeHostingRunner()
    fake.queued = []

    def enqueue(run_id):
        fake.queued.append(run_id)
        with SessionLocal() as s:
            hosting.execute(s, s.get(Run, run_id), runner=fake)
        return "hosting-task"

    monkeypatch.setattr(tasks, "enqueue_hosting", enqueue)
    return fake


def _app(db, app_id) -> HostingApp:
    db.expire_all()
    return db.get(HostingApp, uuid.UUID(app_id))


# --------------------------------------------------------------------------- 18A hosting servers


def test_hosting_setup_registers_hosting_only_servers_and_plans_the_hosting_playbook(client, db, engineer, monkeypatch):
    h = auth_headers(client, engineer.email)
    setup = make_setup(client, h)
    assert setup["servers"][0]["roles"] == ["hosting"] and setup["ready"] is False and setup["production"] is False
    dep = db.get(Deployment, uuid.UUID(setup["id"]))
    assert dep.kind == "hosting" and dep.frappe_version == "hosting"
    # Hosting setups aren't Frappe deployments: not in the deployments list, no verify/scan/restore test.
    assert all(d["id"] != setup["id"] for d in client.get("/api/deployments", headers=h).json())
    assert [d["id"] for d in client.get("/api/deployments?kind=hosting", headers=h).json()] == [setup["id"]]
    assert client.post(f"/api/deployments/{setup['id']}/security-scan", headers=h).status_code == 409
    assert client.post(f"/api/deployments/{setup['id']}/verify", headers=h).status_code == 409
    assert client.post(f"/api/deployments/{setup['id']}/restore-tests", headers=h).status_code == 409
    # The prepare plan uses playbooks/hosting.yml with the hosting steps and no Frappe credentials.
    assert deploy.playbook_path(dep.tier, dep.kind).endswith("hosting.yml")
    assert [k for k, _ in deploy.steps_for(dep)] == ["prepare", "hosting_server", "monitoring"]
    deploy.ensure_credentials(db, dep, engineer)
    assert db.scalars(select(Secret).where(Secret.deployment_id == dep.id)).all() == []
    assert hosting.extravars(dep)["lp_acme_email"] == "ops@acme.example"


def test_hosting_server_role_rules(client, engineer):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    p = new_project(client, h, c["id"], name="Web")
    bad = {"client_id": c["id"], "project_id": p["id"], "stage_id": stage(p, "UAT")["id"], "name": "mixed",
           "servers": [{"hostname": "erp-01", "public_ip": "203.0.113.30", "roles": ["hosting", "app"]}]}
    r = client.post("/api/hosting/setups", json=bad, headers=h)
    assert r.status_code == 422 and "only the hosting role" in r.text
    # And a Frappe deployment can't include a hosting server.
    from app.schemas.inventory import ServerSpec
    from app.services import inventory

    srv = ServerSpec(hostname="erp-01", public_ip="203.0.113.10", roles=["web", "app", "db", "hosting"], vcpu=4, ram_gb=8, disk_gb=80)
    issues = inventory.tier_issues(1, [srv])
    assert issues and "hosting role" in issues[0].message


def test_preflight_wants_80_and_443_free_and_hosting_ubuntu():
    from app.core import standards
    from app.services import preflight

    assert [p for p, _ in preflight.required_ports(["hosting"])] == [80, 443]
    assert standards.supported_ubuntu("hosting") == ["22.04", "24.04"]


def test_hosting_playbook_and_roles_are_wired():
    book = yaml.safe_load((ANSIBLE / "playbooks/hosting.yml").read_text())[0]
    assert [r["role"] for r in book["roles"]] == ["hosting_server"]
    assert book["tasks"][0]["ansible.builtin.import_role"]["tasks_from"] == "agent.yml"
    tasks = yaml.safe_load((ANSIBLE / "roles/hosting_server/tasks/main.yml").read_text())
    names = " | ".join(t["name"] for t in tasks)
    for word in ("Docker - engine", "Caddy - main configuration", "Firewall - deny everything else", "log rotation",
                 "image cleanup"):
        assert word in names
    v = yaml.safe_load((ANSIBLE / "versions.yml").read_text())["hosting"]
    assert v["keep_images"] == 5 and "{version}" in v["images"]["node"]
    app_tasks = yaml.safe_load((ANSIBLE / "roles/hosting_app/tasks/deploy.yml").read_text())
    names = [t["name"] for t in app_tasks]
    # Order: add-ons, clone, build, start, health/switch (in one block with rescue), cleanup, result.
    assert names.index("Clone") < names.index("Build") < names.index("Release") < names.index(hosting.RESULT_TASK)
    release = next(t for t in app_tasks if t["name"] == "Release")
    assert [t["name"].split(" - ")[0] for t in release["block"]] == ["Start", "Health", "Switch", "Switch", "Switch"]
    assert any("Failed - remove the new container" == t["name"] for t in release["rescue"])
    for platform in hosting.PRESETS:
        assert (ANSIBLE / f"roles/hosting_app/templates/Dockerfile.{platform}.j2").exists()
    # Secrets are written with no_log.
    secret_tasks = [t for t in app_tasks if "variables" in t["name"]]
    for block in (t for t in app_tasks if "block" in t):
        secret_tasks += [x for x in block["block"] if "variables" in x["name"] or "deploy key" in x["name"]]
    assert secret_tasks and all(t.get("no_log") for t in secret_tasks if "remove" not in t["name"])


# --------------------------------------------------------------------------- 18B apps


def test_app_needs_a_prepared_server_and_clean_settings(client, db, engineer):
    h = auth_headers(client, engineer.email)
    setup = make_setup(client, h)
    r = client.post(f"/api/hosting/setups/{setup['id']}/apps", json=app_body(setup), headers=h)
    assert r.status_code == 422 and "isn't prepared" in r.json()["detail"]
    mark_prepared(db, setup["id"])
    for bad, msg in [({"name": "Shop!"}, "lowercase"), ({"repo_url": "ftp://x/y"}, "https://"),
                     ({"platform": "python"}, "start command"), ({"start_command": "npm start\nrm -rf /"}, "single line"),
                     ({"root_dir": "../etc"}, "folder inside"), ({"domains": ["10.0.0.1"]}, "domain name"),
                     ({"previews_enabled": True}, "wildcard")]:
        r = client.post(f"/api/hosting/setups/{setup['id']}/apps", json=app_body(setup, **bad), headers=h)
        assert r.status_code == 422 and msg in r.text, (bad, r.text)
    r = client.post(f"/api/hosting/setups/{setup['id']}/apps", json=app_body(setup), headers=h)
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["host_port"] == 20000 and a["container_port"] == 3000 and a["status"] == "new"
    assert a["resolved"]["build_command"] == "npm run build" and "next start" in a["resolved"]["start_command"]
    assert a["dns"][0]["domain"] == "shop.acme.example"
    # Domain clash, name clash, and the next app gets the next port pair.
    r = client.post(f"/api/hosting/setups/{setup['id']}/apps", json=app_body(setup, name="shop2"), headers=h)
    assert r.status_code == 422 and "already used by the app shop" in r.text
    r = client.post(f"/api/hosting/setups/{setup['id']}/apps", json=app_body(setup, domains=["x.acme.example"]), headers=h)
    assert r.status_code == 422 and "already exists" in r.text
    r = client.post(f"/api/hosting/setups/{setup['id']}/apps",
                    json=app_body(setup, name="api", platform="python", domains=["api.acme.example"],
                                  start_command='uvicorn main:app --host 0.0.0.0 --port "$PORT"',
                                  repo_url="git@github.com:acme/api.git"), headers=h)
    assert r.status_code == 201, r.text
    api = r.json()
    assert api["host_port"] == 20002 and api["container_port"] == 8000
    assert api["needs_deploy_key"] and api["deploy_public_key"].startswith("ssh-ed25519 ")


def test_env_vars_are_write_only_encrypted_and_flagged(client, db, engineer):
    h = auth_headers(client, engineer.email)
    setup = make_setup(client, h)
    mark_prepared(db, setup["id"])
    a = client.post(f"/api/hosting/setups/{setup['id']}/apps", json=app_body(setup), headers=h).json()
    r = client.put(f"/api/hosting/apps/{a['id']}/env", headers=h, json={
        "entries": [{"key": "API_SECRET", "value": "very-secret-value-1"}],
        "dotenv": "# comment\nNEXT_PUBLIC_API_URL=https://api.acme.example\nexport QUOTED=\"hello world\"\n"})
    assert r.status_code == 200, r.text
    assert r.json()["env"] == [{"key": "API_SECRET", "build_time": False}, {"key": "NEXT_PUBLIC_API_URL", "build_time": True},
                               {"key": "QUOTED", "build_time": False}]
    out = client.get(f"/api/hosting/apps/{a['id']}", headers=h)
    assert "very-secret-value-1" not in out.text and "hello world" not in out.text
    secret = db.scalar(select(Secret).where(Secret.name == f"app_env:{a['id']}"))
    assert secret is not None and b"very-secret-value-1" not in secret.ciphertext
    # Keep a value by sending no value; drop a key by leaving it out.
    r = client.put(f"/api/hosting/apps/{a['id']}/env", headers=h, json={"entries": [
        {"key": "API_SECRET"}, {"key": "NEXT_PUBLIC_API_URL", "build_time": True}]})
    assert [e["key"] for e in r.json()["env"]] == ["API_SECRET", "NEXT_PUBLIC_API_URL"]
    assert hosting.read_env(db, _app(db, a["id"]), "test") == {"API_SECRET": "very-secret-value-1",
                                                              "NEXT_PUBLIC_API_URL": "https://api.acme.example"}
    for bad in ({"entries": [{"key": "PORT", "value": "1"}]}, {"entries": [{"key": "NEW"}]},
                {"entries": [{"key": "A", "value": "x\ny"}]}, {"dotenv": "not a line"}):
        assert client.put(f"/api/hosting/apps/{a['id']}/env", headers=h, json=bad).status_code == 422, bad
    assert db.scalar(select(AuditLog).where(AuditLog.action == "hosting.env_updated")) is not None


# --------------------------------------------------------------------------- 18C deploys


def _ready_app(client, db, h, **kw):
    setup = make_setup(client, h, **{k: v for k, v in kw.items() if k in ("stage_name",)})
    mark_prepared(db, setup["id"])
    a = client.post(f"/api/hosting/setups/{setup['id']}/apps", json=app_body(setup), headers=h)
    assert a.status_code == 201, a.text
    client.put(f"/api/hosting/apps/{a.json()['id']}/env", headers=h, json={"entries": [
        {"key": "API_SECRET", "value": "very-secret-value-1"}, {"key": "NEXT_PUBLIC_X", "value": "public-build-1", "build_time": True}]})
    return setup, a.json()


def test_deploy_builds_switches_and_records_the_release(client, db, engineer, hrun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    r = client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    assert r.status_code == 202, r.text
    run = db.get(Run, uuid.UUID(r.json()["id"]))
    db.refresh(run)
    assert run.status == RunStatus.succeeded, run.error_summary
    assert run.approved_by_id == engineer.id  # non-production: the request is the recorded approval
    call = hrun.calls[-1]
    assert call["playbook"] == "hosting_app.yml" and call["extravars"]["lp_app_action"] == "deploy"
    lp_app = call["extravars"]["lp_app"]
    assert lp_app["slot"] == 0 and lp_app["live_slot"] is None and lp_app["ports"] == [20000, 20001]
    assert lp_app["image"] == "node:20-bookworm-slim" and lp_app["domains"] == ["shop.acme.example"]
    assert call["extravars"]["lp_app_env_build"] == {"NEXT_PUBLIC_X": "public-build-1"}
    assert call["extravars"]["lp_app_env_runtime"] == {"API_SECRET": "very-secret-value-1"}
    assert call["extravars"]["lp_git_key"] == ""  # public https repo
    logs = "".join(s.log for s in run.steps)
    assert "very-secret-value-1" not in logs and "public-build-1" not in logs and "********" in logs
    app = _app(db, a["id"])
    rel = db.get(HostingRelease, app.current_release_id)
    assert app.status == "live" and app.active_slot == 0 and rel.status == "live" and rel.commit_sha == hrun.commit
    # The second deploy goes to the other slot; the first release is superseded but kept for rollback.
    r2 = client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    assert hrun.calls[-1]["extravars"]["lp_app"]["slot"] == 1
    assert hrun.calls[-1]["extravars"]["lp_app"]["keep_images"] == [rel.image_tag]
    app = _app(db, a["id"])
    assert app.active_slot == 1
    db.refresh(rel)
    assert rel.status == "superseded"
    out = client.get(f"/api/hosting/apps/{a['id']}", headers=h).json()
    assert [x["can_rollback"] for x in out["releases"]] == [False, True]
    assert out["releases"][0]["requested_by"] == engineer.email and r2.status_code == 202


def test_failed_health_check_keeps_the_previous_release_live(client, db, engineer, hrun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    good = _app(db, a["id"]).current_release_id
    hrun.fail_health = True
    r = client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    run = db.get(Run, uuid.UUID(r.json()["id"]))
    db.refresh(run)
    assert run.status == RunStatus.failed and "health check" in run.error_summary
    failed_step = next(s for s in run.steps if s.status.value == "failed")
    assert failed_step.name == "Health check"
    app = _app(db, a["id"])
    assert app.status == "live" and app.active_slot == 0 and app.current_release_id == good
    assert db.scalars(select(HostingRelease).where(HostingRelease.status == "failed")).one().error


def test_rollback_reuses_a_kept_image_without_building(client, db, engineer, hrun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    first = _app(db, a["id"]).current_release_id
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    r = client.post(f"/api/hosting/apps/{a['id']}/rollback/{first}", headers=h)
    assert r.status_code == 202, r.text
    call = hrun.calls[-1]["extravars"]
    first_rel = db.get(HostingRelease, first)
    assert call["lp_app"]["rollback"] is True and call["lp_app"]["image_tag"] == first_rel.image_tag
    run = db.get(Run, uuid.UUID(r.json()["id"]))
    db.refresh(run)
    assert [s.status.value for s in run.steps[1:3]] == ["skipped", "skipped"]
    app = _app(db, a["id"])
    rb = db.get(HostingRelease, app.current_release_id)
    assert rb.kind == "rollback" and rb.rollback_of_id == first and rb.status == "live"
    # Can't roll back to what's live, or to a release that never went live.
    assert client.post(f"/api/hosting/apps/{a['id']}/rollback/{rb.id}", headers=h).status_code == 409


def test_production_deploy_waits_for_an_admin(client, db, engineer, admin, hrun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h, stage_name="Production")
    assert setup["production"] is True
    # Engineers can't change production settings or variables.
    assert client.put(f"/api/hosting/apps/{a['id']}/env", headers=h, json={"entries": []}).status_code == 403
    r = client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    assert r.status_code == 202 and r.json()["status"] == "awaiting_approval"
    assert hrun.calls == [] and hrun.queued == []
    assert client.post(f"/api/hosting/runs/{r.json()['id']}/approve", headers=h).status_code == 403
    ha = auth_headers(client, admin.email)
    ok = client.post(f"/api/hosting/runs/{r.json()['id']}/approve", headers=ha)
    assert ok.status_code == 202, ok.text
    run = db.get(Run, uuid.UUID(r.json()["id"]))
    db.refresh(run)
    assert run.status == RunStatus.succeeded and run.approved_by_id == admin.id
    # Actions on production: admin only (logs are read-only and allowed).
    assert client.post(f"/api/hosting/apps/{a['id']}/actions", json={"action": "restart"}, headers=h).status_code == 403
    assert client.post(f"/api/hosting/apps/{a['id']}/actions", json={"action": "logs"}, headers=h).status_code == 202
    # A waiting deploy can be cancelled.
    w = client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=ha).json()
    assert client.post(f"/api/hosting/runs/{w['id']}/cancel", headers=ha).json()["status"] == "cancelled"


def test_actions_logs_stop_start_and_remove(client, db, engineer, hrun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    assert client.post(f"/api/hosting/apps/{a['id']}/actions", json={"action": "restart"}, headers=h).status_code == 409  # not deployed
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    r = client.post(f"/api/hosting/apps/{a['id']}/actions", json={"action": "logs", "lines": 50}, headers=h)
    run = db.get(Run, uuid.UUID(r.json()["id"]))
    db.refresh(run)
    assert run.result["lines"][0].endswith("listening on 3000") and "s3cr3t-value-123" not in json.dumps(run.result)
    assert hrun.calls[-1]["extravars"]["lp_logs_lines"] == 50 and hrun.calls[-1]["extravars"]["lp_app_env_runtime"] == {}
    client.post(f"/api/hosting/apps/{a['id']}/actions", json={"action": "stop"}, headers=h)
    assert _app(db, a["id"]).status == "stopped"
    client.post(f"/api/hosting/apps/{a['id']}/actions", json={"action": "start"}, headers=h)
    assert _app(db, a["id"]).status == "live"
    bad = client.post(f"/api/hosting/apps/{a['id']}/actions", json={"action": "remove", "confirm": "nope"}, headers=h)
    assert bad.status_code == 422
    client.post(f"/api/hosting/apps/{a['id']}/actions", json={"action": "remove", "confirm": "shop", "remove_data": True}, headers=h)
    assert hrun.calls[-1]["extravars"]["lp_remove_data"] is True
    app = _app(db, a["id"])
    assert app.status == "removed"
    # The domain and name are free again.
    r = client.post(f"/api/hosting/setups/{setup['id']}/apps", json=app_body(setup), headers=h)
    assert r.status_code == 201 and r.json()["host_port"] == 20000


def test_private_repo_uses_the_deploy_key_and_masks_it(client, db, engineer, hrun):
    h = auth_headers(client, engineer.email)
    setup = make_setup(client, h)
    mark_prepared(db, setup["id"])
    a = client.post(f"/api/hosting/setups/{setup['id']}/apps", headers=h,
                    json=app_body(setup, repo_url="git@github.com:acme/private.git", platform="static")).json()
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    key = hrun.calls[-1]["extravars"]["lp_git_key"]
    assert key.startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    run = db.scalars(select(Run).where(Run.kind == RunKind.app_deploy)).one()
    assert key not in "".join(s.log for s in run.steps)


# --------------------------------------------------------------------------- 18D previews, webhooks, add-ons, health


def _gh(client, app_id, secret, event, payload):
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(f"/api/hosting/webhooks/{app_id}", content=body,
                       headers={"X-GitHub-Event": event, "X-Hub-Signature-256": sig, "Content-Type": "application/json"})


@pytest.fixture
def public_url():
    s = get_settings()
    old = s.launchpad_public_url
    s.launchpad_public_url = "https://launchpad.example"
    yield
    s.launchpad_public_url = old


def test_webhook_push_deploys_only_the_branch_with_auto_deploy(client, db, engineer, hrun, public_url):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    secret = client.post(f"/api/hosting/apps/{a['id']}/webhook", headers=h).json()["secret"]
    assert client.post(f"/api/hosting/apps/{a['id']}/webhook", headers=h).status_code == 409  # shown once
    push = {"ref": "refs/heads/main", "after": "f" * 40}
    assert _gh(client, a["id"], "wrong", "push", push).status_code == 401
    assert _gh(client, a["id"], secret, "push", push).json()["result"] == "ignored: auto-deploy is off"
    body = {**app_body(setup), "auto_deploy": True}
    body.pop("server_id")
    assert client.put(f"/api/hosting/apps/{a['id']}", json=body, headers=h).status_code == 200
    assert _gh(client, a["id"], secret, "push", {"ref": "refs/heads/dev", "after": "1" * 40}).json()["result"].startswith("ignored")
    r = _gh(client, a["id"], secret, "push", push)
    assert r.json()["result"] == "deploying", r.text
    run = db.get(Run, uuid.UUID(r.json()["run_id"]))
    db.refresh(run)
    assert run.status == RunStatus.succeeded and run.params["trigger"] == "webhook" and run.approved_by_id is None
    assert _app(db, a["id"]).releases[0].trigger == "webhook"
    assert _gh(client, a["id"], secret, "ping", {}).json() == {"result": "pong"}


def test_webhook_on_production_waits_for_approval(client, db, engineer, admin, hrun, public_url):
    ha = auth_headers(client, admin.email)
    setup, a = _ready_app(client, db, ha, stage_name="Production")
    body = {**app_body(setup), "auto_deploy": True}
    body.pop("server_id")
    client.put(f"/api/hosting/apps/{a['id']}", json=body, headers=ha)
    secret = client.post(f"/api/hosting/apps/{a['id']}/webhook", headers=ha).json()["secret"]
    r = _gh(client, a["id"], secret, "push", {"ref": "refs/heads/main", "after": "f" * 40})
    assert r.json()["result"] == "awaiting approval" and hrun.calls == []


def test_pull_request_previews_deploy_and_are_removed(client, db, engineer, hrun, public_url):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    body = {**app_body(setup), "previews_enabled": True, "preview_domain": "preview.acme.example"}
    body.pop("server_id")
    assert client.put(f"/api/hosting/apps/{a['id']}", json=body, headers=h).status_code == 200
    secret = client.post(f"/api/hosting/apps/{a['id']}/webhook", headers=h).json()["secret"]
    pr = {"action": "opened", "number": 12, "pull_request": {"number": 12, "head": {"ref": "feature/cart"}}}
    r = _gh(client, a["id"], secret, "pull_request", pr)
    assert r.json()["preview"] == "pr-12-shop.preview.acme.example", r.text
    preview = db.scalars(select(HostingApp).where(HostingApp.parent_app_id == uuid.UUID(a["id"]))).one()
    assert preview.branch == "feature/cart" and preview.status == "live" and preview.host_port == 20002
    # The preview uses the parent's variables.
    assert hrun.calls[-1]["extravars"]["lp_app_env_runtime"] == {"API_SECRET": "very-secret-value-1"}
    assert hrun.calls[-1]["extravars"]["lp_app"]["name"] == "shop-pr-12"
    # A push to the PR updates the same preview; closing removes it.
    _gh(client, a["id"], secret, "pull_request", {**pr, "action": "synchronize"})
    assert db.scalars(select(HostingApp).where(HostingApp.parent_app_id == uuid.UUID(a["id"]))).all().__len__() == 1
    r = _gh(client, a["id"], secret, "pull_request", {"action": "closed", "number": 12, "pull_request": {"number": 12}})
    assert r.json()["result"] == "removing preview"
    db.expire_all()
    assert db.get(HostingApp, preview.id).status == "removed"
    # A branch preview from the UI, too.
    r = client.post(f"/api/hosting/apps/{a['id']}/previews", json={"branch": "Feature/Big Thing"}, headers=h)
    assert r.status_code == 422  # not a valid branch name (space)
    r = client.post(f"/api/hosting/apps/{a['id']}/previews", json={"branch": "feature/big-thing"}, headers=h)
    assert r.status_code == 202, r.text
    assert hrun.calls[-1]["extravars"]["lp_app"]["domains"] == ["br-feature-big-thing-shop.preview.acme.example"]


def test_previews_refused_on_production(client, db, admin, hrun):
    ha = auth_headers(client, admin.email)
    setup, a = _ready_app(client, db, ha, stage_name="Production")
    body = {**app_body(setup), "previews_enabled": True, "preview_domain": "preview.acme.example"}
    body.pop("server_id")
    client.put(f"/api/hosting/apps/{a['id']}", json=body, headers=ha)
    r = client.post(f"/api/hosting/apps/{a['id']}/previews", json={"branch": "dev"}, headers=ha)
    assert r.status_code == 409 and "non-production" in r.text


def test_addons_get_a_password_and_the_app_gets_its_url(client, db, engineer, hrun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    r = client.post(f"/api/hosting/apps/{a['id']}/addons", json={"kind": "postgres"}, headers=h)
    assert r.status_code == 202, r.text
    assert hrun.calls[-1]["extravars"]["lp_app_action"] == "addons"
    pw = hrun.calls[-1]["extravars"]["lp_addons"][0]["password"]
    assert hrun.calls[-1]["extravars"]["lp_addons"][0]["image"] == "postgres:16-alpine"
    assert client.post(f"/api/hosting/apps/{a['id']}/addons", json={"kind": "postgres"}, headers=h).status_code == 409
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    env = hrun.calls[-1]["extravars"]["lp_app_env_runtime"]
    assert env["DATABASE_URL"] == f"postgresql://app:{pw}@lp-shop-postgres:5432/app"
    out = client.get(f"/api/hosting/apps/{a['id']}", headers=h)
    assert pw not in out.text and out.json()["addons"][0]["status"] == "running"


def test_app_facts_drive_health_alerts_and_the_monthly_report(client, db, engineer, hrun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    app = _app(db, a["id"])
    now = utcnow()
    facts = {"collected_at": now.isoformat(), "apps": [
        {"name": "shop", "container": "lp-shop-0", "running": True, "restarts": 0, "cpu_pct": 3.5, "mem_mb": 480.0,
         "http_status": 502, "healthy": False, "detail": None}, {"name": "unknown-app", "running": True}]}
    assert hosting.ingest_facts(db, app.server, facts) == 1
    db.commit()
    fs = {f.rule: f for f in alerts.findings(db, now) if f.fingerprint.endswith(str(app.id))}
    assert fs["app_down"].state == "firing" and fs["app_down"].severity == "critical" and "502" in fs["app_down"].title
    assert fs["app_memory"].state == "firing" and fs["app_memory"].severity == "warning"  # 480 of 512 MB
    # Stale facts are unknown; a stopped app is ok.
    fs = {f.rule: f for f in alerts.findings(db, now + timedelta(hours=1)) if f.fingerprint.endswith(str(app.id))}
    assert fs["app_down"].state == "unknown"
    app.status = "stopped"
    db.commit()
    fs = {f.rule: f for f in alerts.findings(db, now) if f.fingerprint.endswith(str(app.id))}
    assert fs["app_down"].state == "ok"
    state = db.scalar(select(HostingAppState).where(HostingAppState.app_id == app.id))
    assert state.cpu_pct == 3.5
    # Monthly report: a Hosted apps section with the deploys.
    from app.models import Client

    dep = db.get(Deployment, uuid.UUID(setup["id"]))
    dep.servers[0].monthly_cost_usd = 24.0
    db.commit()
    r = monthly_report.build(db, db.get(Client, dep.client_id), now)
    assert r["hosting"]["apps"][0] == {"app": "shop", "domains": ["shop.acme.example"], "status": "stopped", "deploys": 1,
                                       "rollbacks": 0, "failed": 0, "down_incidents": 0}
    assert r["hosting"]["monthly_cost"] == 24.0
    titles = [s["title"] for s in monthly_report.sections(r)]
    assert "Hosted apps" in titles and "Security" not in titles


def test_agent_sends_app_facts(client, db, engineer, hrun):
    from app.services import monitoring

    agent_src = (ANSIBLE / "roles/monitoring/files/lp_agent.py").read_text()
    assert 'APP_FACTS = "/var/lib/launchpad/apps.json"' in agent_src and 'body["apps"] = apps' in agent_src
    assert "apps" in monitoring.Report.model_fields


def test_app_facts_script_parses_docker_stats():
    import importlib.util

    spec = importlib.util.spec_from_file_location("lp_app_facts", ANSIBLE / "roles/hosting_server/files/lp_app_facts.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    stats = mod.parse_stats('{"Name":"lp-shop-0","CPUPerc":"1.25%","MemUsage":"120.5MiB / 512MiB"}\nnot json\n')
    assert stats == {"lp-shop-0": {"cpu_pct": 1.25, "mem_mb": 120.5}}
    assert mod.parse_size_mb("1.5GiB / 2GiB") == 1536.0


def test_dotenv_parser():
    assert hosting.parse_dotenv('A=1\n# x\n\nexport B="two words"\nC=3 # note\nD=\'q\'') == {"A": "1", "B": "two words", "C": "3", "D": "q"}
    with pytest.raises(hosting.HostingError):
        hosting.parse_dotenv("=bad")


def test_github_and_gitlab_events_are_normalised():
    assert hosting.parse_event("github", "push", {"ref": "refs/tags/v1"}) is None
    assert hosting.parse_event("github", "push", {"ref": "refs/heads/main", "after": "abc"})["branch"] == "main"
    assert hosting.parse_event("gitlab", "Merge Request Hook", {"object_kind": "merge_request", "object_attributes": {
        "iid": 7, "source_branch": "fix", "action": "open"}}) == {"type": "pr_open", "branch": "fix", "number": 7}
    assert hosting.parse_event("gitlab", "Merge Request Hook", {"object_kind": "merge_request", "object_attributes": {
        "iid": 7, "action": "merge"}}) == {"type": "pr_close", "number": 7}
    assert hosting.verify_gitlab("abc", "abc") and not hosting.verify_gitlab("abc", None)


def test_agent_watches_docker_and_caddy_on_hosting_servers():
    import importlib.util

    spec = importlib.util.spec_from_file_location("lp_agent_h", ANSIBLE / "roles/monitoring/files/lp_agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.services_for(["hosting"]) == ["docker", "caddy"]
    assert mod.services_for(["web", "app", "db"]) == ["mariadb", "redis", "supervisor", "nginx"]
