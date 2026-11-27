"""Phase 5: verification, backups/monitoring vars, resume from a failed step, reports, audit log."""

import json
import uuid
from types import SimpleNamespace

import httpx
from sqlalchemy import select

from app.models import AuditLog, Deployment, Run, RunKind, RunStatus, Secret, SecretKind, Server
from app.services import deploy, hints, report, verify
from app.services.ansible_run import PlaybookOutcome
from app.services.masking import MASK
from tests.conftest import auth_headers
from tests.test_deploy import ready_deployment, runner  # noqa: F401  (fixture)


def _install(client, db, h, runner, **kw):  # noqa: F811
    dep = ready_deployment(client, db, h, **kw)
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    ex = client.post(f"/api/runs/{plan['id']}/approve", headers=h).json()
    return dep, plan, client.get(f"/api/runs/{ex['id']}", headers=h).json()


# --------------------------------------------------------------------------- install vars


def test_install_passes_backup_and_monitoring_vars_and_masks_s3_keys(client, db, engineer, runner, _no_real_queue):  # noqa: F811
    h = auth_headers(client, engineer.email)
    backup = {"enabled": True, "frequency": "daily", "s3_bucket": "acme-backups", "s3_region": "ap-south-1"}
    creds = {"access_key_id": "AKIAEXAMPLEKEY123", "secret_access_key": "very-secret-s3-key-value"}
    dep, plan, ex = _install(client, db, h, runner, backup=backup, backup_credentials=creds)
    assert ex["status"] == "succeeded"
    ev_ = runner.calls[-1]["extravars"]
    assert ev_["lp_backup"]["s3_prefix"] == f"acme/{dep['site_name']}"
    assert ev_["lp_backup"]["retention_days"] == 30 and ev_["lp_backup"]["local_retention_days"] == 7
    assert ev_["lp_backup"]["hour"] == 2
    assert ev_["lp_backup_secret_access_key"] == "very-secret-s3-key-value"
    assert ev_["lp_monitoring_allow_from"] == []
    assert "very-secret-s3-key-value" not in json.dumps(plan) + json.dumps(ex)
    assert [s["name"] for s in ex["steps"]][-4:] == ["Backups (S3) + test backup", deploy.STEPS[-3][1],
                                                      "Monitoring (node_exporter, sysstat)", "Installed software report"]
    # Phase 19B: the hardening role gets the production flag and the client's automatic-updates setting.
    assert ev_["lp_production"] is False and ev_["lp_auto_updates"] == "on"
    # Flow step 6: a verification is queued right after a successful install.
    assert len(_no_real_queue) == 1
    queued = db.get(Run, _no_real_queue[0])
    assert queued.kind == RunKind.verify and queued.status == RunStatus.pending


def test_inventory_marks_primary_app_server(client, db, engineer):
    h = auth_headers(client, engineer.email)
    dep_json = ready_deployment(client, db, h)
    dep = db.get(Deployment, uuid.UUID(dep_json["id"]))
    inv = deploy.build_inventory(dep)
    assert inv["all"]["hosts"]["erp-01"]["lp_primary_app"] is True


# --------------------------------------------------------------------------- failure + resume


def test_failure_has_hint_and_excerpt_then_resume_from_failed_step(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    runner.fail_in = "bench"
    ex = client.post(f"/api/runs/{plan['id']}/approve", headers=h).json()
    ex = client.get(f"/api/runs/{ex['id']}", headers=h).json()
    failure = ex["result"]["failure"]
    assert failure["step"] == 5 and "FAILED" in failure["excerpt"]
    assert MASK in failure["excerpt"]

    # Can't skip past the failed step.
    bad = client.post(f"/api/runs/{ex['id']}/resume", json={"start_at_step": 6}, headers=h)
    assert bad.status_code == 409 and "skip" in bad.json()["detail"]

    runner.fail_in = None
    res = client.post(f"/api/runs/{ex['id']}/resume", json={}, headers=h)
    assert res.status_code == 202, res.text
    res = client.get(f"/api/runs/{res.json()['id']}", headers=h).json()
    assert res["status"] == "succeeded"
    assert res["resumed_from_run_id"] == ex["id"] and res["start_at_step"] == 5
    assert res["approved_by_name"] == engineer.full_name and res["plan_run_id"] == plan["id"]
    tags = runner.calls[-1]["tags"]
    assert tags[0] == "bench" and "common" not in tags and "prepare" not in tags
    statuses = [s["status"] for s in res["steps"]]
    assert statuses[0] == "succeeded"  # prepare always runs
    assert statuses[1:4] == ["skipped"] * 3 and statuses[4] == "succeeded"
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).json()["status"] == "succeeded"
    actions = [a.action for a in db.scalars(select(AuditLog))]
    assert "run.resumed" in actions

    # Only the latest failed install can be resumed, and only once it failed.
    assert client.post(f"/api/runs/{ex['id']}/resume", json={}, headers=h).status_code == 409
    assert client.post(f"/api/runs/{res['id']}/resume", json={}, headers=h).status_code == 409


def test_resume_on_production_needs_admin(client, db, admin, engineer, runner):  # noqa: F811
    ah = auth_headers(client, admin.email)
    dep = ready_deployment(client, db, ah, env="production")
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=ah).json()
    runner.fail_in = "redis"
    ex = client.post(f"/api/runs/{plan['id']}/approve", headers=ah).json()
    # The engineer is assigned to the client (Phase 17), so the refusal is about production, not access.
    client.put(f"/api/users/{engineer.id}/clients", json={"client_ids": [dep["client_id"]]}, headers=ah)
    eh = auth_headers(client, engineer.email)
    runner.fail_in = None
    resp = client.post(f"/api/runs/{ex['id']}/resume", json={}, headers=eh)
    assert resp.status_code == 403
    assert client.post(f"/api/runs/{ex['id']}/resume", json={}, headers=ah).status_code == 202


def test_resume_tags():
    assert deploy.resume_tags(None) is None and deploy.resume_tags(1) is None
    assert deploy.resume_tags(len(deploy.STEPS)) == []
    assert deploy.resume_tags(8) == ["frappe_site", "nginx_ssl", "backups", "hardening", "monitoring"]


def test_hints():
    assert "dpkg" in hints.suggest("E: Could not get lock /var/lib/dpkg/lock-frontend")
    assert "Let's Encrypt" in hints.suggest("Certbot failed: DNS problem: NXDOMAIN looking up A for erp.x.com")
    assert "memory" in hints.suggest("FATAL ERROR: JavaScript heap out of memory")
    assert "pkg_resources" in hints.suggest("ModuleNotFoundError: No module named 'pkg_resources'")
    assert "production services" in hints.suggest("Error 111 connecting to 127.0.0.1:11000. Connection refused.")
    assert "sudo" in hints.suggest("sudo: a password is required")
    assert hints.suggest("something unusual") is None
    assert hints.excerpt("\n".join(str(i) for i in range(100)), 3) == "97\n98\n99"


def test_download_log(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    _, plan, _ = _install(client, db, h, runner)
    r = client.get(f"/api/runs/{plan['id']}/log", headers=h)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert "===== Step 1: Prepare & check OS" in r.text
    assert runner.calls[0]["extravars"]["lp_db_root_password"] not in r.text


# --------------------------------------------------------------------------- verification rules


SUP_OK = [
    "frappe-bench-redis:frappe-bench-redis-cache   RUNNING   pid 1, uptime 1:00:00",
    "frappe-bench-redis:frappe-bench-redis-queue   RUNNING   pid 2, uptime 1:00:00",
    "frappe-bench-web:frappe-bench-frappe-web      RUNNING   pid 3, uptime 1:00:00",
    "frappe-bench-web:frappe-bench-node-socketio   RUNNING   pid 4, uptime 1:00:00",
    "frappe-bench-workers:frappe-bench-frappe-schedule   RUNNING   pid 5, uptime 1:00:00",
    "frappe-bench-workers:frappe-bench-frappe-short-worker-0   RUNNING   pid 6, uptime 1:00:00",
    "frappe-bench-workers:frappe-bench-frappe-long-worker-0    RUNNING   pid 7, uptime 1:00:00",
]


def test_process_check():
    assert verify.process_check(SUP_OK, primary=True)["status"] == "pass"
    assert "2 workers" in verify.process_check(SUP_OK, primary=True)["detail"]
    down = SUP_OK[:-1] + ["frappe-bench-workers:frappe-bench-frappe-long-worker-0  FATAL  Exited too quickly"]
    c = verify.process_check(down, primary=True)
    assert c["status"] == "fail" and "long-worker" in c["detail"]
    no_sched = [ln for ln in SUP_OK if "schedule" not in ln and "redis" not in ln]
    assert verify.process_check(no_sched, primary=True)["status"] == "fail"
    assert verify.process_check(no_sched, primary=False)["status"] == "pass"  # secondary app server
    assert verify.process_check([], primary=True)["status"] == "fail"


def test_db_bind_and_backup_checks():
    srv = Server(hostname="db-01", ssh_user="ubuntu", roles=["db"], private_ip="10.0.0.5")
    assert verify.db_bind_check(["LISTEN 0 80 10.0.0.5:3306 0.0.0.0:*"], srv, 2)["status"] == "pass"
    assert verify.db_bind_check(["LISTEN 0 80 0.0.0.0:3306 0.0.0.0:*"], srv, 2)["status"] == "fail"
    assert verify.db_bind_check(["LISTEN 0 80 127.0.0.1:3306 0.0.0.0:*"], srv, 2)["status"] == "fail"
    assert verify.db_bind_check(["LISTEN 0 80 127.0.0.1:3306 0.0.0.0:*"], srv, 1)["status"] == "pass"

    ok = json.dumps({"ok": True, "finished_at": "2026-11-05T02:00:10+00:00", "files": [{"bytes": 2 * 1024**2}],
                     "s3": "uploaded 1 file(s) to s3://b/p/"})
    assert verify.backup_check(ok, True)["status"] == "pass"
    local = json.dumps({"ok": True, "files": [], "s3": "not configured"})
    assert verify.backup_check(local, True)["status"] == "warn"
    assert verify.backup_check(json.dumps({"ok": False, "error": "boom"}), True)["status"] == "fail"
    assert verify.backup_check("", True)["status"] == "fail"
    assert verify.backup_check("", False)["status"] == "skip"


def _site_transport(login_ok=True, socket_ok=True):
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/api/method/ping":
            return httpx.Response(200, json={"message": "pong"})
        if path == "/api/method/login":
            return httpx.Response(200 if login_ok else 401, json={"message": "Logged In" if login_ok else "Invalid"})
        if path == "/api/method/frappe.auth.get_logged_user":
            return httpx.Response(200, json={"message": "Administrator"})
        if path == "/socket.io/":
            return httpx.Response(200 if socket_ok else 400, text='0{"sid":"x"}' if socket_ok else "bad")
        return httpx.Response(200, json={})
    return httpx.MockTransport(handler)


class FakeVerifyRunner:
    def __init__(self, report_):
        self.report, self.calls = report_, []

    def __call__(self, playbook, inventory, private_key, *, extravars, on_event, timeout):
        self.calls.append({"playbook": playbook, "extravars": extravars})
        on_event({"event": "runner_on_ok", "stdout": "ok: [erp-01]",
                  "event_data": {"host": "erp-01", "task": verify.REPORT_TASK, "res": {"msg": self.report}}})
        return PlaybookOutcome()


GOOD_REPORT = {
    "services": {"nginx": "active", "supervisor": "active", "mariadb": "active", "node_exporter": "active", "fail2ban": "active"},
    "metrics_status": "200",
    "listening": ["LISTEN 0 80 127.0.0.1:3306 0.0.0.0:*"],
    "supervisor": SUP_OK,
    "redis": ["PONG", "PONG"],
    "db_rc": "0", "db_out": "frappe 15.0.0 version-15\nerpnext 15.0.0 version-15",
    "scheduler_rc": "0", "scheduler_out": "False",
    "backup": json.dumps({"ok": True, "finished_at": "now", "files": [{"bytes": 10}], "s3": "uploaded"}),
}


def _verify(client, db, h, runner_, report_, transport, days=60.0):  # noqa: F811
    dep, _, ex = _install(client, db, h, runner_)
    d = db.get(Deployment, uuid.UUID(dep["id"]))
    run = verify.create_run(db, d, None)
    db.commit()
    fake = FakeVerifyRunner(report_)
    verify.execute(db, run, runner=fake, http_client=httpx.Client(transport=transport), cert_days=lambda host: days)
    return d, run, fake


def test_verify_passes_on_healthy_install(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    d, run, fake = _verify(client, db, h, runner, GOOD_REPORT, _site_transport())
    assert run.status == RunStatus.succeeded, run.result
    assert fake.calls[0]["playbook"].endswith("verify.yml")
    ids = {c["id"]: c["status"] for g in run.result["servers"] for c in g["checks"]}
    for cid in ("services", "processes", "redis", "database", "scheduler", "backup", "monitoring", "https",
                "certificate", "login", "socketio", "db_bind"):
        assert ids[cid] == "pass", cid
    admin_pw = db.scalar(select(Secret).where(Secret.kind == SecretKind.admin_password))
    assert admin_pw is not None
    blob = json.dumps(run.result) + "".join(s.log for s in run.steps)
    from app.services import crypto
    assert crypto.decrypt(admin_pw.ciphertext) not in blob


def test_verify_fails_with_clear_checks(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    bad = {**GOOD_REPORT, "scheduler_out": "True", "redis": ["", "PONG"],
           "services": {**GOOD_REPORT["services"], "supervisor": "inactive"}}
    _, run, _ = _verify(client, db, h, runner, bad, _site_transport(login_ok=False), days=5)
    assert run.status == RunStatus.failed
    ids = {c["id"]: c for g in run.result["servers"] for c in g["checks"]}
    assert ids["scheduler"]["status"] == "fail" and "enable-scheduler" in ids["scheduler"]["detail"]
    assert ids["redis"]["status"] == "fail" and ids["services"]["status"] == "fail"
    assert ids["login"]["status"] == "fail" and ids["certificate"]["status"] == "warn"


def test_verify_api_requires_an_install(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    assert client.post(f"/api/deployments/{dep['id']}/verify", headers=h).status_code == 409


# --------------------------------------------------------------------------- report


def test_report_after_install_references_credentials_but_never_prints_them(client, db, engineer, runner):  # noqa: F811
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    assert client.get(f"/api/deployments/{dep['id']}/report", headers=h).status_code == 409
    plan = client.post(f"/api/deployments/{dep['id']}/plan", headers=h).json()
    client.post(f"/api/runs/{plan['id']}/approve", headers=h)
    r = client.get(f"/api/deployments/{dep['id']}/report", headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["deployment"]["url"] == f"https://{dep['site_name']}"
    assert {c["name"] for c in data["credentials"]} >= {"mariadb_root_password", "site_admin_password"}
    assert data["install"]["approved_by"] == engineer.full_name

    md = client.get(f"/api/deployments/{dep['id']}/report.md", headers=h)
    pdf = client.get(f"/api/deployments/{dep['id']}/report.pdf", headers=h)
    assert md.status_code == 200 and md.text.startswith("# Handover report")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    from app.services import crypto
    for s in db.scalars(select(Secret)):
        value = crypto.decrypt(s.ciphertext)
        assert value not in md.text and value.encode() not in pdf.content and value not in r.text
    listed = client.get("/api/reports", headers=h).json()
    assert listed[0]["site_name"] == dep["site_name"]
    actions = [a.action for a in db.scalars(select(AuditLog))]
    assert actions.count("report.downloaded") == 2


def test_ssh_fingerprint():
    assert report.ssh_fingerprint(None) is None
    fp = report.ssh_fingerprint("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl x")
    assert fp.startswith("SHA256:")


# --------------------------------------------------------------------------- audit


def test_audit_log_is_admin_only_and_filterable(client, db, admin, engineer):
    eh = auth_headers(client, engineer.email)
    assert client.get("/api/audit-logs", headers=eh).status_code == 403
    ah = auth_headers(client, admin.email)
    r = client.get("/api/audit-logs", headers=ah).json()
    assert r["total"] >= 2 and all(i["action"] == "auth.login" for i in r["items"])
    r = client.get("/api/audit-logs", params={"action": "auth.", "actor": "ENGINEER"}, headers=ah).json()
    assert r["total"] == 1 and r["items"][0]["actor_email"] == engineer.email


def _evaluate(**report):
    server = SimpleNamespace(roles=["app"], hostname="erp", public_ip="203.0.113.10", private_ip=None, ssh_user="u", ssh_port=22)
    dep = SimpleNamespace(site_name="erp.example.com", backup_config={"enabled": False}, tier=1)
    return {c["id"]: c for c in verify.evaluate_server(server, {**GOOD_REPORT, **report}, None, dep, True)}


def test_scheduler_check_reads_frappe_v16_lowercase():
    assert _evaluate(scheduler_out="false")["scheduler"]["status"] == "pass"
    assert _evaluate(scheduler_out="true")["scheduler"]["status"] == "fail"
    assert _evaluate(scheduler_out="False")["scheduler"]["status"] == "pass"


def test_bench_commands_check():
    assert _evaluate(bench_sudo_rc="0")["bench_commands"]["status"] == "pass"
    failed = _evaluate(bench_sudo_rc="1", bench_sudo_err="sudo: a password is required")["bench_commands"]
    assert failed["status"] == "fail" and "password is required" in failed["detail"]
