"""Phase 16: day-2 operations, maintenance windows, SSL renewal status, a second bench, major upgrades.

Fake Ansible runs; the rules are the point: nothing changes without a recorded approval of a fresh plan, production
needs an admin, production waits for the client's maintenance window unless an admin overrides, a failed change rolls
back by itself, and a major upgrade reaches production only after a trial on a non-production copy."""

import json
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Client, Deployment, Run, RunKind, RunStatus, Secret, SecretKind
from app.models.security import SiteCertificate
from app.services import day2, maintenance, migration, preflight, security_monitor
from app.services.ansible_run import PlaybookOutcome
from app.services.masking import MASK
from tests.conftest import auth_headers
from tests.test_deploy import ev
from tests.test_phase15_migration import FakeMigration, facts, installed, new_migration, two_setups

ANSIBLE = Path(get_settings().ansible_dir)


def site_facts(apps=("frappe", "erpnext"), **kw):
    return facts(site="erp.acme.com", apps=apps, **kw)


class FakeDay2:
    """Plays day2.yml: the plan report, or the change's tasks and result (with a scripted failure and rollback)."""

    def __init__(self):
        self.calls = []
        self.facts = site_facts()
        self.remotes = {"erpnext": {"remote": "upstream", "branch": "version-15", "behind": 3, "dirty": False,
                                    "log": ["abc123 fix: invoice rounding", "def456 fix: stock", "aaa111 chore"]},
                        "frappe": {"remote": "upstream", "branch": "version-15", "behind": 0, "dirty": False}}
        self.ls_remote = {"ok": True, "head": "f" * 40}
        self.site_apps = {}
        self.fail_at = None

    def __call__(self, playbook, inventory, private_key, *, extravars, on_event, timeout, check=False, tags=None):
        self.calls.append({"playbook": Path(playbook).name, "inventory": inventory, "extravars": extravars})
        out = PlaybookOutcome()
        host = next(iter(inventory["all"]["hosts"]))
        op = extravars["lp_day2"]["op"]
        if extravars["lp_day2_mode"] == "plan":
            remotes = {extravars["lp_day2"]["app"]: self.ls_remote} if op == "app_install" else self.remotes
            on_event(ev("runner_on_ok", task=day2.PLAN_TASK, host=host, res={"msg": {
                "facts": json.dumps(self.facts), "remotes": json.dumps(remotes), "site_apps": json.dumps(self.site_apps)}}))
            return out
        for name in ("Backup - record every app's commit (rollback point)", "Backup - back up the site(s) with files",
                     "Change - install the app on the site (bench install-app)", "Migrate - rebuild assets",
                     "Check - every bench process RUNNING"):
            on_event(ev("playbook_on_task_start", task=name, host=host))
            on_event(ev("runner_on_ok", task=name, host=host, stdout=f"ok: [{host}] {name} pw={extravars.get('lp_db_root_password')}"))
            if self.fail_at and name.startswith(self.fail_at):
                on_event(ev("runner_on_failed", task=name, host=host, res={"msg": "install-app failed: ImportError"}))
                for rb in ("Rollback - app code back to the recorded commits", "Rollback - restore the databases from the backup taken first"):
                    on_event(ev("playbook_on_task_start", task=rb, host=host))
                    on_event(ev("runner_on_ok", task=rb, host=host, stdout=f"ok: [{host}] {rb}"))
                on_event(ev("runner_on_ok", task=day2.RESULT_TASK, host=host, res={"msg": {
                    "rolled_back": True, "rollback_ok": True, "backup": ["x-database.sql.gz"], "commits_before": {"frappe": "1" * 40}}}))
                out.failed[host] = "Change - install the app on the site (bench install-app): install-app failed. Rolled back."
                return out
        on_event(ev("runner_on_ok", task=day2.RESULT_TASK, host=host, res={"msg": {
            "rolled_back": False, "backup": ["x-database.sql.gz", "x-files.tar"],
            "commits_before": {"frappe": "1" * 40}, "commits_after": {"frappe": "1" * 40, "acme_custom": "2" * 40}}}))
        return out


@pytest.fixture
def d2(monkeypatch):
    from app.db import SessionLocal
    from app.workers import tasks

    fake = FakeDay2()
    fake.queued = []

    def enqueue(run_id, eta=None):
        fake.queued.append((run_id, eta))
        if eta is None:
            with SessionLocal() as s:
                day2.execute(s, s.get(Run, run_id), runner=fake)
        return "day2-task"

    monkeypatch.setattr(tasks, "enqueue_day2", enqueue)
    monkeypatch.setattr(day2, "_resolve", lambda host: ["203.0.113.60"])
    return fake


def installed_target(client, db, h, env="staging"):
    c, src, tgt = two_setups(client, db, h, target_env=env)
    return c, tgt


def plan(client, h, dep_id, **body):
    r = client.post(f"/api/deployments/{dep_id}/day2-plan", json=body, headers=h)
    assert r.status_code == 202, r.text
    return client.get(f"/api/runs/{r.json()['id']}", headers=h).json()


# --------------------------------------------------------------------------- role and scripts


def test_role_wiring_and_shared_server_mode():
    apply = (ANSIBLE / "roles" / "day2" / "tasks" / "apply.yml").read_text(encoding="utf-8")
    tasks = yaml.safe_load(apply)
    block = next(t for t in tasks if t.get("name") == "Day-2 change")
    names = [t["name"] for t in block["block"]]
    assert names.index("Backup - back up the site(s) with files") < names.index("Change - note that changes start here") \
        < names.index("Change - install the app on the site (bench install-app)")
    assert any(t["name"].startswith("Rollback -") for t in block["rescue"])
    assert block["rescue"][-1]["ansible.builtin.fail"]  # the run still fails after rolling back
    assert block["always"][0]["name"].startswith("Cleanup")
    # Every task carrying the MariaDB root password is no_log.
    for t in block["block"] + block["rescue"][1]["block"]:
        if "lp_db_root_password" in json.dumps(t) or "lp_new_site_admin_password" in json.dumps(t):
            assert t.get("no_log") is True, t["name"]
    for prefix in day2.STEP_OF:
        assert f"- name: {prefix} -" in apply, prefix
    # Shared-server mode: no MariaDB changes, own bench dir, own backup job, first bench's Node default kept.
    tier1 = (ANSIBLE / "playbooks" / "tier1.yml").read_text(encoding="utf-8")
    assert "role: mariadb, tags: [mariadb], when: not (lp_shared_server" in tier1
    resolve = (ANSIBLE / "tasks" / "resolve_versions.yml").read_text(encoding="utf-8")
    assert "lp_bench_dir | default(common.bench_dir, true)" in resolve and "last_backup-" in resolve
    backups = (ANSIBLE / "roles" / "backups" / "tasks" / "main.yml").read_text(encoding="utf-8")
    assert 'name: "launchpad-backup{{ lp_backup_suffix }}"' in backups and "LP_BACKUP_CONFIG" in backups
    bench = (ANSIBLE / "roles" / "bench" / "tasks" / "main.yml").read_text(encoding="utf-8")
    assert "- not (lp_shared_server | default(false) | bool)" in bench
    assert "common.frappe_user" not in (ANSIBLE / "tasks" / "report_versions.yml").read_text(encoding="utf-8")


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x",
                        "PATH": __import__("os").environ["PATH"], "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")})


def test_git_helper_records_and_resets(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("lp_day2_git", ANSIBLE / "roles" / "day2" / "files" / "lp_day2_git.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    bench = tmp_path / "bench"
    app = bench / "apps" / "erpnext"
    app.mkdir(parents=True)
    (bench / "sites").mkdir()
    _git(app, "init", "-q")
    (app / "a.txt").write_text("1")
    _git(app, "add", ".")
    _git(app, "commit", "-qm", "one")
    (bench / "sites" / "apps.txt").write_text("erpnext\n")
    before = mod.commits({"bench_path": str(bench)})["commits"]
    (app / "a.txt").write_text("2")
    _git(app, "commit", "-qam", "two")
    new_app = bench / "apps" / "acme_custom"
    new_app.mkdir()
    (bench / "sites" / "apps.txt").write_text("erpnext\nacme_custom\n")
    out = mod.reset({"bench_path": str(bench), "commits": before})
    assert out["code_changed"] and not new_app.exists()
    assert (bench / "sites" / "apps.txt").read_text().split() == ["erpnext"]
    assert mod.commits({"bench_path": str(bench)})["commits"] == before
    assert mod.clean("fatal: https://user:token@github.com/x") == "fatal: https://github.com/x"


# --------------------------------------------------------------------------- inputs


def test_clean_params(db, client, engineer):
    h = auth_headers(client, engineer.email)
    c, tgt = installed_target(client, db, h)
    dep = db.get(Deployment, uuid.UUID(tgt["id"]))
    with pytest.raises(day2.Day2Error, match="repository URL and branch"):
        day2.clean_params(dep, "app_install", {"app": "acme_custom"})
    with pytest.raises(day2.Day2Error, match="Frappe itself"):
        day2.clean_params(dep, "app_remove", {"app": "frappe"})
    with pytest.raises(day2.Day2Error, match="https://"):
        day2.clean_params(dep, "app_install", {"app": "acme_custom", "repo": "ftp://x", "branch": "main"})
    p = day2.clean_params(dep, "app_install", {"app": "hrms"})
    assert p["repo"] == "hrms" and p["branch"] == "version-15" and p["site"] == "erp.acme.com"
    with pytest.raises(day2.Day2Error, match="isn't a site"):
        day2.clean_params(dep, "update", {"site": "other.acme.com"})
    with pytest.raises(day2.Day2Error, match="Not on this bench"):
        day2.clean_params(dep, "site_add", {"site_name": "hr.acme.com", "apps": ["hrms"]})
    dep.tier = 3
    with pytest.raises(day2.Day2Error, match="Tier 3"):
        day2.clean_params(dep, "site_add", {"site_name": "hr.acme.com"})


# --------------------------------------------------------------------------- plan -> approve -> execute


def test_app_install_plan_approve_execute(client, db, engineer, d2):
    h = auth_headers(client, engineer.email)
    c, tgt = installed_target(client, db, h)
    run = plan(client, h, tgt["id"], op="app_install", app="acme_custom", repo="https://github.com/acme/acme_custom", branch="main")
    assert run["status"] == "succeeded" and run["result"]["summary"] == {"changes": 2, "blockers": 0}
    assert d2.calls[-1]["extravars"]["lp_day2_mode"] == "plan" and "lp_db_root_password" not in d2.calls[-1]["extravars"]

    r = client.post(f"/api/day2/runs/{run['id']}/approve", json={}, headers=h)
    assert r.status_code == 202, r.text
    got = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert got["status"] == "succeeded", got["error_summary"]
    assert got["plan_run_id"] == run["id"] and got["approved_by_name"]
    pw = d2.calls[-1]["extravars"]["lp_db_root_password"]
    assert pw and pw not in json.dumps(got) and MASK in "".join(s["log"] for s in got["steps"])
    assert {s["name"]: s["status"] for s in got["steps"]}["Automatic rollback (only if something failed)"] == "skipped"
    assert got["result"]["verify_run_id"]
    dep = db.get(Deployment, uuid.UUID(tgt["id"]))
    db.refresh(dep)
    assert {"name": "acme_custom", "repo": "https://github.com/acme/acme_custom", "branch": "main"} in dep.apps
    # The same plan can't be approved twice.
    assert client.post(f"/api/day2/runs/{run['id']}/approve", json={}, headers=h).status_code == 409


def test_blockers_and_nothing_to_change(client, db, engineer, d2):
    h = auth_headers(client, engineer.email)
    c, tgt = installed_target(client, db, h)
    run = plan(client, h, tgt["id"], op="app_install", app="erpnext")
    assert "already installed" in run["result"]["blockers"][0]
    r = client.post(f"/api/day2/runs/{run['id']}/approve", json={}, headers=h)
    assert r.status_code == 409 and "blockers" in r.json()["detail"]
    d2.remotes = {"erpnext": {"branch": "version-15", "behind": 0}, "frappe": {"branch": "version-15", "behind": 0}}
    run = plan(client, h, tgt["id"], op="update")
    assert run["result"]["summary"]["changes"] == 0
    r = client.post(f"/api/day2/runs/{run['id']}/approve", json={}, headers=h)
    assert r.status_code == 409 and "Nothing to change" in r.json()["detail"]
    d2.remotes = {"erpnext": {"branch": "version-15", "behind": 2, "dirty": True}}
    run = plan(client, h, tgt["id"], op="update")
    assert "local changes" in run["result"]["blockers"][0]


def test_minor_update_lists_commits(client, db, engineer, d2):
    h = auth_headers(client, engineer.email)
    c, tgt = installed_target(client, db, h)
    run = plan(client, h, tgt["id"], op="update")
    changes = run["result"]["changes"]
    assert changes[0]["what"].startswith("erpnext: 3 new commit") and "abc123 fix: invoice rounding" in changes[0]["commits"]
    assert "bench update" in changes[-1]["what"] and run["result"]["notices"]


def test_failure_rolls_back(client, db, engineer, d2):
    h = auth_headers(client, engineer.email)
    c, tgt = installed_target(client, db, h)
    run = plan(client, h, tgt["id"], op="app_install", app="hrms")
    d2.fail_at = "Change"
    r = client.post(f"/api/day2/runs/{run['id']}/approve", json={}, headers=h)
    got = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert got["status"] == "failed" and "Rolled back to the state before the change" in got["error_summary"]
    assert "Apply the change" in got["error_summary"]
    steps = {s["name"]: s["status"] for s in got["steps"]}
    assert steps["Apply the change"] == "failed" and steps["Automatic rollback (only if something failed)"] == "succeeded"
    assert got["result"]["rolled_back"] and got["result"]["rollback_ok"]
    dep = db.get(Deployment, uuid.UUID(tgt["id"]))
    db.refresh(dep)
    assert not any(a["name"] == "hrms" for a in dep.apps)


def test_execute_refuses_without_approval(client, db, engineer, d2):
    h = auth_headers(client, engineer.email)
    c, tgt = installed_target(client, db, h)
    run = Run(deployment_id=uuid.UUID(tgt["id"]), kind=RunKind.day2, status=RunStatus.approved, params={"op": "update", "site": "erp.acme.com"})
    db.add(run)
    db.commit()
    day2.execute(db, run, runner=d2)
    assert run.status == RunStatus.failed and "recorded approval" in run.error_summary


def test_site_add_dns_blocker_and_success(client, db, engineer, d2, monkeypatch):
    h = auth_headers(client, engineer.email)
    c, tgt = installed_target(client, db, h)
    d2.facts = site_facts(site_exists=False)
    monkeypatch.setattr(day2, "_resolve", lambda host: [])
    run = plan(client, h, tgt["id"], op="site_add", site_name="hr.acme.com", apps=["erpnext"], ssl=True)
    assert any("doesn't resolve" in b for b in run["result"]["blockers"])
    monkeypatch.setattr(day2, "_resolve", lambda host: ["203.0.113.60"])
    run = plan(client, h, tgt["id"], op="site_add", site_name="hr.acme.com", apps=["erpnext"], ssl=True)
    assert not run["result"]["blockers"], run["result"]
    r = client.post(f"/api/day2/runs/{run['id']}/approve", json={}, headers=h)
    got = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert got["status"] == "succeeded", got["error_summary"]
    admin_pw = d2.calls[-1]["extravars"]["lp_new_site_admin_password"]
    assert admin_pw not in json.dumps(got)
    dep = db.get(Deployment, uuid.UUID(tgt["id"]))
    db.refresh(dep)
    assert dep.extra_sites[0]["site_name"] == "hr.acme.com" and dep.extra_sites[0]["ssl"]
    assert db.scalar(select(Secret).where(Secret.name == "site_admin_password:hr.acme.com"))
    assert "hr.acme.com" in day2.sites(dep)
    # Its certificate is checked daily and shows on the dashboard.
    security_monitor.check_certificates(db, cert_days=lambda host: 10.0 if host == "hr.acme.com" else 80.0)
    db.commit()
    rows = client.get("/api/dashboard/certificates", headers=h).json()
    hr = next(r for r in rows if r["site_name"] == "hr.acme.com")
    assert hr["renewal"] == "failing" and rows[0]["site_name"] == "hr.acme.com"


def test_production_needs_admin(client, db, admin, engineer, d2):
    h = auth_headers(client, engineer.email)
    c, tgt = installed_target(client, db, h, env="production")
    run = plan(client, h, tgt["id"], op="update")
    r = client.post(f"/api/day2/runs/{run['id']}/approve", json={}, headers=h)
    assert r.status_code == 403
    ha = auth_headers(client, admin.email)
    r = client.post(f"/api/day2/runs/{run['id']}/approve", json={}, headers=ha)
    assert r.status_code == 202


# --------------------------------------------------------------------------- maintenance windows


def test_windows_validation_and_math():
    client = Client(name="x", code="x", timezone="Asia/Kolkata",
                    maintenance_windows=maintenance.validate([{"days": [5], "start": "22:00", "minutes": 240}], "Asia/Kolkata"))
    with pytest.raises(maintenance.WindowError, match="HH:MM"):
        maintenance.validate([{"days": [1], "start": "25:00", "minutes": 60}], "UTC")
    with pytest.raises(maintenance.WindowError, match="time zone"):
        maintenance.validate([], "Mars/Base")
    # Saturday 2026-11-28 22:00 IST = 16:30 UTC.
    sat = datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc)
    assert maintenance.current(client, sat) is not None
    start, end = maintenance.next_window(client, datetime(2026, 11, 25, 9, 0, tzinfo=timezone.utc))
    assert start == datetime(2026, 11, 28, 16, 30, tzinfo=timezone.utc) and end - start == timedelta(hours=4)
    # Sunday 01:30 IST is still inside Saturday's window (it crosses midnight).
    assert maintenance.current(client, datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc))


def test_production_waits_for_the_window(client, db, admin, engineer, d2):
    h, ha = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    c, tgt = installed_target(client, db, h, env="production")
    r = client.put(f"/api/clients/{c['id']}/maintenance-windows", json={"timezone": "UTC", "windows": [
        {"days": [0, 1, 2, 3, 4, 5, 6], "start": "03:00", "minutes": 30}]}, headers=h)
    assert r.status_code == 403
    now = datetime.now(timezone.utc)
    # A window that is certainly not open now: starts in 3 hours, every day.
    start = (now + timedelta(hours=3)).strftime("%H:%M")
    r = client.put(f"/api/clients/{c['id']}/maintenance-windows", json={"timezone": "UTC", "windows": [
        {"days": [0, 1, 2, 3, 4, 5, 6], "start": start, "minutes": 60}]}, headers=ha)
    assert r.status_code == 200 and r.json()["maintenance_windows"][0]["start"] == start
    assert db.scalar(select(AuditLog).where(AuditLog.action == "client.updated"))

    run = plan(client, h, tgt["id"], op="update")
    r = client.post(f"/api/day2/runs/{run['id']}/approve", json={}, headers=ha)
    assert r.status_code == 202
    waiting = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert waiting["status"] == "approved" and waiting["params"]["mw_waits"]
    eta = d2.queued[-1][1]
    assert eta is not None and eta > now + timedelta(hours=2)
    # If a worker picks it up after the window closed, it refuses.
    row = db.get(Run, uuid.UUID(waiting["id"]))
    assert "ended" in maintenance.check_at_start(row, now=eta + timedelta(hours=2))
    assert maintenance.check_at_start(row, now=eta + timedelta(minutes=5)) is None



def test_admin_override_and_engineer_refused(client, db, admin, engineer, d2):
    h, ha = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    c, tgt = installed_target(client, db, h, env="staging")
    cl = db.get(Client, uuid.UUID(c["id"]))
    start = (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%H:%M")
    cl.maintenance_windows = [{"days": [0, 1, 2, 3, 4, 5, 6], "start": start, "minutes": 60}]
    dep = db.get(Deployment, uuid.UUID(tgt["id"]))
    for s in dep.servers:
        s.environment = "production"
    db.commit()
    from app.models import User

    with pytest.raises(maintenance.WindowError, match="Only an admin"):
        maintenance.gate(dep, db.get(User, engineer.id), override=True)
    run = plan(client, h, tgt["id"], op="update")
    r = client.post(f"/api/day2/runs/{run['id']}/approve", json={"override_window": True}, headers=ha)
    assert r.status_code == 202
    got = client.get(f"/api/runs/{r.json()['id']}", headers=ha).json()
    assert got["params"]["mw_override"] is True and got["status"] == "succeeded"
    approved = db.scalars(select(AuditLog).where(AuditLog.action == "run.approved")).all()[-1]
    assert approved.details["mw_override"] is True


def test_install_approval_waits_for_the_window(client, db, admin, engineer, monkeypatch):
    from app.workers import tasks
    from tests.test_deploy import FakeRunner

    queued = []
    monkeypatch.setattr(tasks, "enqueue_deploy", lambda run_id, eta=None: queued.append((run_id, eta)) or "t")
    h, ha = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    from tests.test_deploy import ready_deployment

    dep = ready_deployment(client, db, h, env="production")
    d = db.get(Deployment, uuid.UUID(dep["id"]))
    d.client.maintenance_windows = [{"days": [0, 1, 2, 3, 4, 5, 6], "start": (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%H:%M"),
                                     "minutes": 60}]
    plan_run = Run(deployment_id=d.id, kind=RunKind.plan, status=RunStatus.succeeded, finished_at=datetime.now(timezone.utc))
    db.add(plan_run)
    db.commit()
    r = client.post(f"/api/runs/{plan_run.id}/approve", headers=ha)
    assert r.status_code == 202, r.text
    assert r.json()["params"]["mw_waits"] is True and queued[-1][1] is not None


# --------------------------------------------------------------------------- second bench


def test_second_bench_on_the_same_server(client, db, engineer):
    h = auth_headers(client, engineer.email)
    c, tgt = installed_target(client, db, h)
    host = db.get(Deployment, uuid.UUID(tgt["id"]))
    host.servers[0].os_version = "24.04"
    db.commit()
    body = {"site_name": "erp16.acme.com", "frappe_version": "version-16", "apps": [{"name": "erpnext"}]}
    r = client.post(f"/api/deployments/{tgt['id']}/second-bench", json=body, headers=h)
    assert r.status_code == 201, r.text
    out = r.json()
    new = db.get(Deployment, uuid.UUID(out["deployment"]["id"]))
    assert new.host_deployment_id == host.id and new.bench_path == "/home/frappe/frappe-bench-v16" and new.tier == 1
    assert new.servers[0].public_ip == host.servers[0].public_ip
    assert any("MariaDB" in w for w in out["warnings"])
    # Same MariaDB root password as the host (one MariaDB on the server).
    from app.services import secrets as sec
    roots = {s.deployment_id: sec.read(db, s, purpose="test") for s in db.scalars(select(Secret).where(Secret.name == "mariadb_root_password"))}
    assert roots[new.id] == roots[host.id]
    from app.services import deploy
    ev_ = deploy.build_extravars(new, {"mariadb_root_password": "x", "site_admin_password": "y"})
    assert ev_["lp_shared_server"] is True and ev_["lp_bench_dir"] == "frappe-bench-v16"
    assert "lp_shared_server" not in deploy.build_extravars(host, {"mariadb_root_password": "x", "site_admin_password": "y"})
    # Preflight: the busy ports of the first bench don't fail the second.
    outcome = PlaybookOutcome(reports={new.servers[0].hostname: {
        "distribution": "Ubuntu", "distribution_version": "24.04", "sudo_ok": True, "vcpus": 4, "memtotal_mb": 8192,
        "root_size_bytes": 80 * 1024**3, "listening": ["0.0.0.0:80", "0.0.0.0:443", "127.0.0.1:3306", "127.0.0.1:6379"]}})
    res = preflight.evaluate(new, outcome, resolver=lambda host: {"203.0.113.60"})
    ports = next(ch for ch in res["servers"][0]["checks"] if ch["id"] == "ports")
    assert ports["status"] == "pass" and "Shared server" in ports["detail"]
    # Same bench dir twice, or a second bench of a second bench, is refused.
    r = client.post(f"/api/deployments/{tgt['id']}/second-bench", json={**body, "site_name": "x16.acme.com"}, headers=h)
    assert r.status_code == 422 and "already a bench" in r.json()["detail"]
    r = client.post(f"/api/deployments/{new.id}/second-bench", json={**body, "site_name": "y16.acme.com", "bench_dir": "b3"}, headers=h)
    assert r.status_code == 422 and "first bench" in r.json()["detail"]


# --------------------------------------------------------------------------- major upgrade (blue/green via migration)


@pytest.fixture
def mig(monkeypatch):
    from app.db import SessionLocal
    from app.workers import tasks

    fake = FakeMigration()

    def enqueue(run_id, eta=None):
        if eta is None:
            with SessionLocal() as s:
                migration.execute(s, s.get(Run, run_id), runner=fake)
        return "m"

    monkeypatch.setattr(tasks, "enqueue_migration", enqueue)
    return fake


def test_major_upgrade_needs_a_non_production_trial(client, db, admin, engineer, mig):
    from tests.test_inventory import inv, server

    h, ha = auth_headers(client, engineer.email), auth_headers(client, admin.email)
    c, src, prod = two_setups(client, db, h, target_env="production", target_version="version-16")
    mig.source = facts(frappe="15.40.1")
    mig.target = facts(site="erp.acme.com", frappe="16.2.0", counts={})
    m = new_migration(client, h, src, prod)
    chk = client.post(f"/api/migrations/{m['id']}/check", headers=h).json()
    assert client.get(f"/api/migrations/{m['id']}", headers=h).json()["purpose"] == "upgrade"
    r = client.post(f"/api/migrations/{m['id']}/approve", json={"check_run_id": chk["id"]}, headers=ha)
    assert r.status_code == 409 and "non-production" in r.json()["detail"]

    # Trial: the same source site restored into a non-production v16 copy, migrated and checked.
    stg = client.post("/api/deployments", json={**inv(name="v16 staging", site_name="erp-stg.acme.com", frappe_version="version-16",
                                                      servers=[server("stg-01", public_ip="203.0.113.70")]),
                                               "client_id": c["id"]}, headers=h).json()
    installed(db, stg["id"])
    t = new_migration(client, h, src, stg)
    mig.target = facts(site="erp-stg.acme.com", frappe="16.2.0", counts={})
    mig.after = facts(site="erp-stg.acme.com", frappe="16.2.0")
    tchk = client.post(f"/api/migrations/{t['id']}/check", headers=h).json()
    tr = client.post(f"/api/migrations/{t['id']}/approve", json={"check_run_id": tchk["id"]}, headers=h)
    assert client.get(f"/api/runs/{tr.json()['id']}", headers=h).json()["status"] == "succeeded"

    mig.target = facts(site="erp.acme.com", frappe="16.2.0", counts={})
    chk = client.post(f"/api/migrations/{m['id']}/check", headers=h).json()
    r = client.post(f"/api/migrations/{m['id']}/approve", json={"check_run_id": chk["id"]}, headers=ha)
    assert r.status_code == 202, r.text


def test_renewal_states():
    assert security_monitor.renewal(80, None, True)[0] == "ok"
    assert security_monitor.renewal(25, None, True)[0] == "due"
    assert security_monitor.renewal(9, None, True)[0] == "failing"
    assert security_monitor.renewal(None, "timeout", True)[0] == "check_failed"
    assert security_monitor.renewal(9, None, False)[0] == "expiring"
