"""Phase 15: site migration onto Launchpad, with a fake Ansible run of migration.yml.

What matters: the compatibility check blocks what can't work; nothing changes without a recorded approval; the final
migration needs a trial first; production needs an admin; checksums and record counts decide the result; secrets never
reach a log; the backup goes server to server or through the client's S3, never through Launchpad."""

import json
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Deployment, DeploymentStatus, Run, RunKind, RunStatus, Secret, SecretKind
from app.models.migration import SiteMigration
from app.services import deploy, migration
from app.services.ansible_run import PlaybookOutcome
from app.services.masking import MASK
from tests.conftest import auth_headers
from tests.test_clients_deployments import make_client
from tests.test_deploy import ev
from tests.test_inventory import inv, server

ANSIBLE = Path(get_settings().ansible_dir)
COUNTS = {"User": 12, "Customer": 340, "Sales Invoice": 5120, "GL Entry": 40211, "File": 830}


def facts(site="erp.acme.example", frappe="15.40.1", apps=("frappe", "erpnext"), counts=None, **kw):
    out = {"site": site, "site_exists": True, "bench_path": "/home/frappe/frappe-bench",
           "bench_apps": [{"app": a, "version": frappe if a == "frappe" else "15.35.0"} for a in apps],
           "apps": [{"app": a, "version": frappe if a == "frappe" else "15.35.0"} for a in apps],
           "frappe_version": frappe, "counts": COUNTS if counts is None else counts, "files": {"public": 120, "private": 45},
           "db_bytes": 800 * 1024**2, "disk_free_bytes": 60 * 1024**3, "scheduler_enabled": True, "maintenance_mode": False,
           "encrypted": True}
    out.update(kw)
    return out


MANIFEST = {"ok": True, "staging": "/home/frappe/lp-migration-x", "files": [
    {"kind": "database", "name": "20261125_010101-erp_acme_example-database.sql.gz", "bytes": 120_000_000, "sha256": "a" * 64, "members": None},
    {"kind": "public", "name": "20261125_010101-erp_acme_example-files.tar", "bytes": 50_000_000, "sha256": "b" * 64, "members": 120},
    {"kind": "private", "name": "20261125_010101-erp_acme_example-private-files.tar", "bytes": 9_000_000, "sha256": "c" * 64, "members": 45},
    {"kind": "config", "name": "20261125_010101-erp_acme_example-site_config_backup.json", "bytes": 400, "sha256": "d" * 64, "members": None},
]}


class FakeMigration:
    """Plays migration.yml: emits the report tasks the real playbook emits, per side and stage."""

    def __init__(self):
        self.calls = []
        self.source = facts()
        self.target = facts(site="erp.acme.com", counts={"User": 1, "Customer": 0})
        self.after = facts(site="erp.acme.com")
        self.received_ok = True
        self.fail_task = None
        self.s3_list = {"ok": True, "files": [{"kind": "database", "name": "x-database.sql.gz", "bytes": 100_000_000}]}

    def report(self, on_event, host, msg):
        on_event(ev("runner_on_ok", task=migration.REPORT_TASK, host=host, res={"msg": msg}))

    def task(self, on_event, host, name):
        on_event(ev("playbook_on_task_start", task=name, host=host))
        on_event(ev("runner_on_ok", task=name, host=host, stdout=f"ok: [{host}] {name}"))

    def __call__(self, playbook, inventory, private_key, *, extravars, on_event, timeout, check=False, tags=None):
        self.calls.append({"playbook": Path(playbook).name, "inventory": inventory, "extravars": extravars, "key": private_key})
        out = PlaybookOutcome()
        groups = inventory["all"]["children"]
        src = next(iter(groups["source"]["hosts"]), None)
        tgt = next(iter(groups["target"]["hosts"]))
        mode = extravars["lp_mig_mode"]
        if mode == "check":
            if src:
                self.report(on_event, src, {"side": "source", "stage": "check", "rc": 0, "facts": json.dumps(self.source)})
            self.report(on_event, tgt, {"side": "target", "stage": "check", "rc": 0, "facts": json.dumps(self.target),
                                        "db_free_bytes": str(50 * 1024**3)})
            if not src and extravars["lp_mig_transfer"] == "s3":
                self.report(on_event, tgt, {"side": "s3", "stage": "listed", "result": json.dumps(self.s3_list)})
        elif mode == "migrate":
            if src:
                self.task(on_event, src, "Source - fresh backup with files and checksums")
                on_event(ev("runner_on_ok", task="Source - fresh backup with files and checksums", host=src,
                            stdout=f"db root {extravars.get('lp_db_root_password')} key {extravars.get('lp_mig_key_private', '')}"))
                self.report(on_event, src, {"side": "source", "stage": "backup", "result": MANIFEST})
                self.report(on_event, src, {"side": "source", "stage": "at_backup", "facts": json.dumps(self.source)})
            for name in ("Transfer - rsync from the source", "Target backup - back up the target site before it is replaced",
                         "Restore - restore the database and files (bench restore)", "Migrate - run the database migrations (bench migrate)"):
                self.task(on_event, tgt, name)
                if self.fail_task and name.startswith(self.fail_task):
                    on_event(ev("runner_on_failed", task=name, host=tgt, res={"msg": "bench restore exited 1"}))
                    out.failed[tgt] = "bench restore exited 1"
                    return out
                if name.startswith("Transfer"):
                    files = MANIFEST["files"] if src else [{"kind": "database", "name": "x-database.sql.gz", "bytes": 1, "sha256": "e" * 64}]
                    self.report(on_event, tgt, {"side": "target", "stage": "received",
                                                "result": {"ok": self.received_ok, "files": files,
                                                           "problems": [] if self.received_ok else ["x: checksum differs from the source"]}})
                    if not self.received_ok:
                        out.failed[tgt] = "The backup on the target doesn't match the source"
                        return out
            self.task(on_event, tgt, "Check - site facts after the migration")
            self.report(on_event, tgt, {"side": "target", "stage": "processes", "not_running": [], "total": 9})
            self.report(on_event, tgt, {"side": "target", "stage": "after", "facts": json.dumps(self.after)})
            self.task(on_event, tgt, "Cleanup - remove the staged backup on the target")
        else:
            for host, side in ((src, "source"), (tgt, "target")):
                self.task(on_event, host, "Rollback - bring the source back (maintenance off, scheduler resumed)")
                self.report(on_event, host, {"side": side, "stage": "rolled_back",
                                             "facts": json.dumps(facts(maintenance_mode=side == "target"))})
        return out


@pytest.fixture
def mig_runner(monkeypatch):
    from app.db import SessionLocal
    from app.workers import tasks

    fake = FakeMigration()
    fake.queued = []

    def enqueue(run_id, eta=None):
        fake.queued.append((run_id, eta))
        if eta is None:
            with SessionLocal() as s:
                migration.execute(s, s.get(Run, run_id), runner=fake)
        return "migration-task"

    monkeypatch.setattr(tasks, "enqueue_migration", enqueue)
    return fake


def installed(db, dep_id, env_production=False):
    d = db.get(Deployment, uuid.UUID(dep_id))
    d.status = DeploymentStatus.succeeded
    deploy.ensure_credentials(db, d, None)  # as the plan does
    db.add(Run(deployment_id=d.id, kind=RunKind.execute, status=RunStatus.succeeded))
    if env_production:
        for s in d.servers:
            s.environment = "production"
    db.commit()
    return d


def two_setups(client, db, h, target_env="staging", source_env="staging", target_version="version-15"):
    c = make_client(client, h)
    src = client.post("/api/deployments", json={**inv(name="Old server", site_name="erp.acme.example",
                                                       servers=[server("old-01", public_ip="203.0.113.50", environment=source_env)]),
                                                "client_id": c["id"]}, headers=h)
    tgt = client.post("/api/deployments", json={**inv(name="Launchpad Tier 1", site_name="erp.acme.com", frappe_version=target_version,
                                                       servers=[server("new-01", public_ip="203.0.113.60", private_ip="10.0.0.6",
                                                                       environment=target_env)]),
                                                "client_id": c["id"]}, headers=h)
    assert src.status_code == 201 and tgt.status_code == 201, (src.text, tgt.text)
    installed(db, src.json()["id"])
    installed(db, tgt.json()["id"])
    return c, src.json(), tgt.json()


def new_migration(client, h, src, tgt, **kw):
    body = {"target_deployment_id": tgt["id"], "source_kind": "setup", "source_deployment_id": src["id"], **kw}
    r = client.post("/api/migrations", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def check(client, h, mig):
    r = client.post(f"/api/migrations/{mig['id']}/check", headers=h)
    assert r.status_code == 202, r.text
    return client.get(f"/api/runs/{r.json()['id']}", headers=h).json()


# --------------------------------------------------------------------------- playbook and role


def test_playbook_and_role_wiring():
    play = yaml.safe_load((ANSIBLE / "playbooks" / "migration.yml").read_text(encoding="utf-8"))
    hosts = [p["hosts"] for p in play]
    assert hosts.index("source") < hosts.index("target") < len(hosts) - 1 - hosts[::-1].index("source")
    assert next(p for p in play if p["name"].endswith("source backup"))["any_errors_fatal"] is True
    for f in ("scripts.yml", "facts.yml", "source.yml", "target.yml", "source_cleanup.yml", "rollback.yml", "s3_list.yml"):
        assert (ANSIBLE / "roles" / "site_migration" / "tasks" / f).exists(), f
    target = (ANSIBLE / "roles" / "site_migration" / "tasks" / "target.yml").read_text(encoding="utf-8")
    # The root password and the source's keys never show in events; the dump is removed whatever happens.
    restore = target[target.index("Restore - restore the database"):target.index("Restore - result")]
    assert "no_log: true" in restore and "--db-root-password" in restore
    assert target.count("no_log: true") >= 5
    assert "always:" in target and "Cleanup - remove the staged backup on the target" in target
    assert "Target backup - back up the target site before it is replaced" in target
    source = (ANSIBLE / "roles" / "site_migration" / "tasks" / "source.yml").read_text(encoding="utf-8")
    assert 'from="{{ lp_mig_target_ips | join(",") }}",restrict' in source
    for name in migration.MIGRATE_STEP_OF:
        assert f"- name: {name} -" in (source + target + (ANSIBLE / "roles" / "site_migration" / "tasks" / "source_cleanup.yml").read_text(encoding="utf-8")), name


def test_lp_migrate_script_kinds_and_verify(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("lp_migrate", ANSIBLE / "roles" / "site_migration" / "files" / "lp_migrate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.kind_of("x-database.sql.gz") == "database"
    assert mod.kind_of("x-private-files.tar") == "private"
    assert mod.kind_of("x-files.tgz") == "public"
    assert mod.kind_of("x-site_config_backup.json") == "config"
    (tmp_path / "x-database.sql.gz").write_bytes(b"dump")
    good = mod.describe(str(tmp_path / "x-database.sql.gz"), "database")
    assert mod.verify({"staging": str(tmp_path), "files": [good]})["ok"]
    bad = mod.verify({"staging": str(tmp_path), "files": [{**good, "sha256": "0" * 64}]})
    assert not bad["ok"] and "checksum" in bad["problems"][0]
    assert not mod.verify({"staging": str(tmp_path), "files": [{**good, "name": "gone.sql.gz"}]})["ok"]


# --------------------------------------------------------------------------- create


def test_create_validates_source_and_target(client, db, engineer):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    bad = client.post("/api/migrations", json={"target_deployment_id": tgt["id"], "source_kind": "setup",
                                               "source_deployment_id": tgt["id"], "source_site": "erp.acme.com"}, headers=h)
    assert bad.status_code == 422 and "same site" in bad.json()["detail"]
    bad = client.post("/api/migrations", json={"target_deployment_id": tgt["id"], "target_site": "other.acme.com",
                                               "source_deployment_id": src["id"]}, headers=h)
    assert bad.status_code == 422 and "isn't a site of the target" in bad.json()["detail"]
    other = make_client(client, h, name="Other", code="other")
    o = client.post("/api/deployments", json={**inv(site_name="erp.other.com"), "client_id": other["id"]}, headers=h).json()
    bad = client.post("/api/migrations", json={"target_deployment_id": tgt["id"], "source_deployment_id": o["id"]}, headers=h)
    assert bad.status_code == 422 and "same client" in bad.json()["detail"]
    # S3 sources need the declared version, a prefix and keys (or the target's backup keys).
    bad = client.post("/api/migrations", json={"target_deployment_id": tgt["id"], "source_kind": "s3",
                                               "s3": {"prefix": "acme/old"}}, headers=h)
    assert bad.status_code == 422 and "Frappe version" in bad.json()["detail"]
    bad = client.post("/api/migrations", json={"target_deployment_id": tgt["id"], "source_kind": "s3",
                                               "declared": {"frappe_version": "15.40.1", "apps": ["erpnext"]},
                                               "s3": {"prefix": "acme/old"}}, headers=h)
    assert bad.status_code == 422 and "S3 keys" in bad.json()["detail"]

    mig = new_migration(client, h, src, tgt)
    assert mig["status"] == "draft" and mig["source_site"] == "erp.acme.example" and mig["target_site"] == "erp.acme.com"
    assert mig["transfer"] == "direct" and [i["id"] for i in mig["checklist"]][:3] == ["trial", "notice", "final"]
    assert db.scalar(select(AuditLog).where(AuditLog.action == "migration.created"))


def test_target_must_be_installed(client, db, engineer):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    src = client.post("/api/deployments", json={**inv(site_name="erp.acme.example"), "client_id": c["id"]}, headers=h).json()
    tgt = client.post("/api/deployments", json={**inv(site_name="erp.acme.com", servers=[server("new-01")]), "client_id": c["id"]}, headers=h).json()
    r = client.post("/api/migrations", json={"target_deployment_id": tgt["id"], "source_deployment_id": src["id"]}, headers=h)
    assert r.status_code == 422 and "Install the target first" in r.json()["detail"]


# --------------------------------------------------------------------------- check -> approve -> migrate


def test_check_finds_blockers(client, db, engineer, mig_runner):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    mig = new_migration(client, h, src, tgt)
    mig_runner.source = facts(apps=("frappe", "erpnext", "acme_custom"))
    mig_runner.target = facts(site="erp.acme.com", frappe="14.70.0", disk_free_bytes=1 * 1024**3)
    run = check(client, h, mig)
    assert run["status"] == "succeeded"
    codes = {b["code"] for b in run["result"]["blockers"]}
    assert {"downgrade", "app_missing"} <= codes
    assert client.get(f"/api/migrations/{mig['id']}", headers=h).json()["status"] == "blocked"
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"]}, headers=h)
    assert r.status_code == 409 and "blockers" in r.json()["detail"]

    # A major upgrade one step up is a warning (the trial rule comes with Phase 16); two steps is a blocker.
    mig_runner.source = facts(frappe="14.70.0")
    mig_runner.target = facts(site="erp.acme.com", frappe="15.40.1", counts={})
    run = check(client, h, mig)
    assert not run["result"]["blockers"] and "major_upgrade" in {w["code"] for w in run["result"]["warnings"]}
    mig_runner.source = facts(frappe="13.1.0")
    assert "major_jump" in {b["code"] for b in check(client, h, mig)["result"]["blockers"]}


def test_trial_then_final_migration_and_checks(client, db, engineer, mig_runner):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    mig = new_migration(client, h, src, tgt)
    run = check(client, h, mig)
    assert run["status"] == "succeeded" and not run["result"]["blockers"]
    assert "target_has_data" not in {w["code"] for w in run["result"]["warnings"]}
    assert mig_runner.calls[-1]["extravars"]["lp_mig_mode"] == "check"
    # Read-only check: no root password, no temporary key.
    assert "lp_db_root_password" not in mig_runner.calls[-1]["extravars"]

    final = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"], "final": True}, headers=h)
    assert final.status_code == 409 and "trial" in final.json()["detail"]

    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"]}, headers=h)
    assert r.status_code == 202, r.text
    trial = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert trial["status"] == "succeeded", trial["error_summary"]
    assert trial["approved_by_name"] and trial["plan_run_id"] == run["id"]
    call = mig_runner.calls[-1]
    ev_ = call["extravars"]
    assert ev_["lp_mig_mode"] == "migrate" and ev_["lp_mig_final"] is False and ev_["lp_mig_transfer"] == "direct"
    assert ev_["lp_mig_target_ips"] == ["203.0.113.60", "10.0.0.6"] and ev_["lp_mig_source_address"] == "203.0.113.50"
    assert ev_["lp_mig_key_public"].endswith(f"launchpad-migration-{ev_['lp_mig_token']}")
    assert ev_["lp_mig_key_private"] != call["key"]  # a fresh key, not the client's
    assert set(call["inventory"]["all"]["children"]["source"]["hosts"]) == {"source-old-01"}
    assert set(call["inventory"]["all"]["children"]["target"]["hosts"]) == {"target-new-01"}
    # Secrets are masked in every step log.
    logs = "".join(s["log"] for s in trial["steps"])
    assert ev_["lp_db_root_password"] not in logs and ev_["lp_mig_key_private"].splitlines()[1] not in logs and MASK in logs
    checks = {c["id"]: c for c in trial["result"]["servers"][0]["checks"]}
    assert all(checks[k]["status"] == "pass" for k in ("mig_transfer", "mig_restore", "mig_counts", "mig_files", "mig_scheduler",
                                                         "mig_workers"))
    assert trial["result"]["verify_run_id"]
    detail = client.get(f"/api/migrations/{mig['id']}", headers=h).json()
    assert detail["status"] == "trial_done" and detail["can_final"]
    assert next(i for i in detail["checklist"] if i["id"] == "trial")["done"]

    # Final: counts must match exactly (the source is in maintenance mode).
    run = check(client, h, mig)
    mig_runner.after = facts(site="erp.acme.com", counts={**COUNTS, "Sales Invoice": 5119})
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"], "final": True}, headers=h)
    final = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert mig_runner.calls[-1]["extravars"]["lp_mig_final"] is True
    assert final["status"] == "failed" and "post-migration check" in final["error_summary"]
    counts = next(c for c in final["result"]["servers"][0]["checks"] if c["id"] == "mig_counts")
    assert counts["status"] == "fail" and "Sales Invoice: 5120 → 5119" in counts["detail"]

    run = check(client, h, mig)
    mig_runner.after = facts(site="erp.acme.com")
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"], "final": True}, headers=h)
    assert client.get(f"/api/runs/{r.json()['id']}", headers=h).json()["status"] == "succeeded"
    detail = client.get(f"/api/migrations/{mig['id']}", headers=h).json()
    assert detail["status"] == "migrated"
    done = {i["id"]: i["done"] for i in detail["checklist"]}
    assert done["final"] and done["checks"] and not done["dns"]

    # The handover report includes the migration.
    rep = client.get(f"/api/deployments/{tgt['id']}/report.md", headers=h)
    assert rep.status_code == 200 and "Site migration" in rep.text and "Record counts on key DocTypes" in rep.text


def test_failure_stops_at_the_step_and_marks_failed(client, db, engineer, mig_runner):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    mig = new_migration(client, h, src, tgt)
    run = check(client, h, mig)
    mig_runner.fail_task = "Restore"
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"]}, headers=h)
    got = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert got["status"] == "failed" and "Restore on the target" in got["error_summary"]
    steps = {s["name"]: s["status"] for s in got["steps"]}
    assert steps["Restore on the target"] == "failed" and steps["Migrate and rebuild"] == "skipped"
    assert client.get(f"/api/migrations/{mig['id']}", headers=h).json()["status"] == "failed"


def test_checksum_mismatch_fails_the_transfer(client, db, engineer, mig_runner):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    mig = new_migration(client, h, src, tgt)
    run = check(client, h, mig)
    mig_runner.received_ok = False
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"]}, headers=h)
    got = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert got["status"] == "failed" and "Transfer and verify checksums" in got["error_summary"]


def test_approval_rules(client, db, admin, engineer, mig_runner):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h, target_env="production")
    mig = new_migration(client, h, src, tgt)
    old = check(client, h, mig)
    new = check(client, h, mig)
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": old["id"]}, headers=h)
    assert r.status_code == 409 and "newer check" in r.json()["detail"]
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": new["id"]}, headers=h)
    assert r.status_code == 403 and "admin" in r.json()["detail"]
    # Stale checks can't be approved.
    for rid, hours in ((old["id"], 26), (new["id"], 25)):
        row = db.get(Run, uuid.UUID(rid))
        row.created_at = row.created_at - timedelta(hours=hours)
    db.commit()
    ha = auth_headers(client, admin.email)
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": new["id"]}, headers=ha)
    assert r.status_code == 409 and "24 hours" in r.json()["detail"]
    fresh = check(client, h, mig)
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": fresh["id"]}, headers=ha)
    assert r.status_code == 202
    approved = db.scalar(select(AuditLog).where(AuditLog.action == "run.approved"))
    assert approved.details["production"] is True and approved.details["plan"] == fresh["id"]


def test_execute_refuses_without_approval(db, client, engineer, mig_runner):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    mig = new_migration(client, h, src, tgt)
    row = db.get(SiteMigration, uuid.UUID(mig["id"]))
    run = Run(deployment_id=row.target_deployment_id, kind=RunKind.migration, status=RunStatus.approved, params={"migration_id": mig["id"]})
    db.add(run)
    db.commit()
    migration.execute(db, run, runner=mig_runner)
    assert run.status == RunStatus.failed and "recorded approval" in run.error_summary and not mig_runner.calls


def test_rollback_brings_the_source_back(client, db, engineer, mig_runner):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    mig = new_migration(client, h, src, tgt)
    r = client.post(f"/api/migrations/{mig['id']}/rollback", json={}, headers=h)
    assert r.status_code == 409 and "Nothing to roll back" in r.json()["detail"]
    run = check(client, h, mig)
    client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"]}, headers=h)
    r = client.post(f"/api/migrations/{mig['id']}/rollback", json={"lock_target": True}, headers=h)
    assert r.status_code == 202, r.text
    got = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert got["status"] == "succeeded" and got["approved_by_name"]
    assert mig_runner.calls[-1]["extravars"]["lp_mig_mode"] == "rollback"
    assert got["result"]["source_maintenance"] is False and got["result"]["target_maintenance"] is True
    assert client.get(f"/api/migrations/{mig['id']}", headers=h).json()["status"] == "rolled_back"


def test_s3_source_and_own_keys_masked(client, db, engineer, mig_runner):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    body = {"target_deployment_id": tgt["id"], "source_kind": "s3", "source_site": "erp.acme.example",
            "declared": {"frappe_version": "15.38.0", "apps": ["erpnext"]},
            "s3": {"bucket": "acme-old-backups", "region": "ap-south-1", "prefix": "exports/2026-11"},
            "s3_access_key_id": "AKIAEXAMPLEKEY123456", "s3_secret_access_key": "s3cr3t/very-secret-key-value"}
    r = client.post("/api/migrations", json=body, headers=h)
    assert r.status_code == 201, r.text
    mig = r.json()
    assert mig["transfer"] == "s3" and mig["has_own_s3_keys"] and "s3cr3t" not in r.text
    stored = db.scalars(select(Secret).where(Secret.kind == SecretKind.other)).all()
    assert {s.name for s in stored} == {f"migration:{mig['id']}:s3_access_key_id", f"migration:{mig['id']}:s3_secret_access_key"}
    # Migration secrets never collide with the target's own backup keys.
    assert all(s.deployment_id is None for s in stored)
    run = check(client, h, mig)
    assert run["status"] == "succeeded", run["error_summary"]
    ev_ = mig_runner.calls[-1]["extravars"]
    assert ev_["lp_mig_s3"]["prefix"] == "exports/2026-11" and ev_["lp_mig_s3"]["secret_access_key"] == "s3cr3t/very-secret-key-value"
    assert not mig_runner.calls[-1]["inventory"]["all"]["children"]["source"]["hosts"]
    assert "declared" in {w["code"] for w in run["result"]["warnings"]}
    r = client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"]}, headers=h)
    got = client.get(f"/api/runs/{r.json()['id']}", headers=h).json()
    assert got["status"] == "succeeded", got["error_summary"]
    assert "s3cr3t" not in json.dumps(got)
    counts = next(c for c in got["result"]["servers"][0]["checks"] if c["id"] == "mig_counts")
    assert counts["status"] == "skip"
    detail = client.get(f"/api/migrations/{mig['id']}", headers=h).json()
    assert detail["status"] == "migrated" and not detail["can_rollback"]
    assert [i["id"] for i in detail["checklist"]][0] == "final"
    assert not client.post(f"/api/migrations/{mig['id']}/approve", json={"check_run_id": run["id"], "final": True}, headers=h).is_success


def test_cutover_ticks_and_dns(client, db, engineer, monkeypatch):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    mig = new_migration(client, h, src, tgt)
    r = client.post(f"/api/migrations/{mig['id']}/cutover", json={"item": "trial", "done": True}, headers=h)
    assert r.status_code == 422 and "from the runs" in r.json()["detail"]
    r = client.post(f"/api/migrations/{mig['id']}/cutover", json={"item": "notice", "done": True, "note": "Mailed on Monday"}, headers=h)
    assert r.status_code == 200
    item = next(i for i in r.json() if i["id"] == "notice")
    assert item["done"] and item["by"] and item["note"] == "Mailed on Monday"

    monkeypatch.setattr(migration.socket, "getaddrinfo", lambda host, port, proto=0: [(0, 0, 0, "", ("203.0.113.60", 443))])
    d = client.get(f"/api/migrations/{mig['id']}/dns", headers=h).json()
    assert d["points_to_target"] and not d["points_to_source"] and d["target_ips"] == ["203.0.113.60"]


def test_exclusive_with_installs(client, db, engineer, mig_runner):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    mig = new_migration(client, h, src, tgt)
    db.add(Run(deployment_id=uuid.UUID(src["id"]), kind=RunKind.execute, status=RunStatus.running))
    db.commit()
    r = client.post(f"/api/migrations/{mig['id']}/check", headers=h)
    assert r.status_code == 409 and "already running" in r.json()["detail"]


def test_delete_removes_own_secrets(client, db, engineer):
    h = auth_headers(client, engineer.email)
    c, src, tgt = two_setups(client, db, h)
    mig = new_migration(client, h, src, tgt, transfer="s3", s3={"bucket": "acme-moves"},
                        s3_access_key_id="AKIAEXAMPLEKEY123456", s3_secret_access_key="secret-value-123")
    assert client.delete(f"/api/migrations/{mig['id']}", headers=h).status_code == 204
    assert not db.scalars(select(Secret).where(Secret.kind == SecretKind.other)).all()


def test_every_ansible_yaml_file_parses():
    """Task files loaded with include_role/tasks_from are not covered by ansible-playbook --syntax-check."""
    bad = []
    for f in sorted(ANSIBLE.glob("**/*.yml")):
        try:
            yaml.safe_load(f.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            bad.append(f"{f.relative_to(ANSIBLE)}: {str(exc).splitlines()[0]}")
    assert not bad, bad
