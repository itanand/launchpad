import pytest
from sqlalchemy import select

from app.models import AuditLog, Deployment, Secret, SecretKind, Server
from app.services import crypto, preflight, ssh_keys
from app.services.masking import MASK, Masker
from app.services.preflight import FAIL, PASS, SKIP, WARN, PlaybookOutcome
from tests.conftest import auth_headers
from tests.test_clients_deployments import make_client
from tests.test_inventory import inv, tier2

GOOD = {
    "distribution": "Ubuntu",
    "distribution_version": "24.04",
    "vcpus": "2",
    "memtotal_mb": "7936",
    "root_size_bytes": str(80 * 1024**3),
    "sudo_ok": "True",
    "listening": ["LISTEN 0 4096 0.0.0.0:22 0.0.0.0:*", "LISTEN 0 4096 [::]:22 [::]:*"],
    "peers": [],
}


def srv(**kw):
    base = dict(hostname="erp-01", public_ip="203.0.113.10", private_ip=None, ssh_port=22, ssh_user="ubuntu",
                roles=["web", "app", "db"], vcpu=2, ram_gb=8, disk_gb=80)
    base.update(kw)
    return Server(**base)


def statuses(checks):
    return {c["id"]: c["status"] for c in checks}


# ------------------------------------------------------------------ keys + masking

def test_generated_key_is_ed25519_openssh():
    private, public = ssh_keys.generate_keypair("launchpad-acme")
    assert private.startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert public.startswith("ssh-ed25519 ") and public.endswith(" launchpad-acme")
    fp = ssh_keys.fingerprint(public)
    assert fp.startswith("SHA256:") and len(fp) == 50


def test_masker_masks_known_secrets_keys_and_assignments():
    m = Masker(["hunter2-secret"])
    text = "pw hunter2-secret\n-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----\ndb_root_password=xyz123 ok"
    out = m(text)
    assert "hunter2-secret" not in out and "abc" not in out and "xyz123" not in out
    assert out.count(MASK) == 3 and out.endswith(" ok")


def test_client_gets_key_on_create_private_never_exposed(client, db, engineer):
    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    assert c["has_ssh_key"] is True

    key = client.get(f"/api/clients/{c['id']}/ssh-key", headers=h)
    assert key.status_code == 200
    body = key.json()
    assert body["public_key"].startswith("ssh-ed25519 ") and body["comment"] == "launchpad-acme"
    assert "PRIVATE" not in key.text

    secret = db.scalar(select(Secret).where(Secret.kind == SecretKind.ssh_private_key))
    assert b"PRIVATE KEY" not in secret.ciphertext
    assert crypto.decrypt(secret.ciphertext).startswith("-----BEGIN OPENSSH PRIVATE KEY-----")


def test_rotate_is_admin_only_and_changes_key(client, admin, engineer):
    eh = auth_headers(client, engineer.email)
    c = make_client(client, eh)
    before = client.get(f"/api/clients/{c['id']}/ssh-key", headers=eh).json()["public_key"]
    assert client.post(f"/api/clients/{c['id']}/ssh-key/rotate", headers=eh).status_code == 403
    assert client.post(f"/api/clients/{c['id']}/ssh-key", headers=eh).status_code == 409

    ah = auth_headers(client, admin.email)
    after = client.post(f"/api/clients/{c['id']}/ssh-key/rotate", headers=ah).json()["public_key"]
    assert after != before


# ------------------------------------------------------------------ evaluation rules

def test_all_good_passes():
    checks = preflight.evaluate_server(srv(), GOOD, None, tier=1)
    assert set(statuses(checks).values()) == {PASS}


def test_unreachable_fails_ssh_and_skips_rest_with_hint():
    checks = preflight.evaluate_server(srv(), None, "Failed to connect: Permission denied (publickey).", tier=2)
    s = statuses(checks)
    assert s["ssh"] == FAIL and s["os"] == SKIP and s["network"] == SKIP
    assert "authorized_keys" in checks[0]["detail"]

    checks = preflight.evaluate_server(srv(), None, "ssh: connect to host 1.2.3.4 port 22: Connection timed out", tier=1)
    assert "security group" in checks[0]["detail"]


@pytest.mark.parametrize(
    "patch,cid,status,fragment",
    [
        ({"distribution_version": "20.04"}, "os", FAIL, "version-15 needs Ubuntu 22.04, Ubuntu 24.04"),
        ({"distribution": "Debian", "distribution_version": "12"}, "os", FAIL, "Found Debian 12"),
        ({"distribution_version": "22.04"}, "os", PASS, "Ubuntu 22.04"),
        ({"sudo_ok": "False"}, "sudo", FAIL, "NOPASSWD"),
        ({"vcpus": "1"}, "cpu", WARN, "inventory says 2"),
        ({"memtotal_mb": "1500"}, "ram", FAIL, "Minimum is 2 GB"),
        ({"memtotal_mb": "3900"}, "ram", WARN, "inventory says 8 GB"),
        ({"root_size_bytes": str(20 * 1024**3)}, "disk", FAIL, "Minimum is 24 GB"),
        ({"listening": ["LISTEN 0 511 0.0.0.0:80 0.0.0.0:*", "LISTEN 0 80 127.0.0.1:3306 0.0.0.0:*"]}, "ports", FAIL, "80 (HTTP), 3306 (MariaDB)"),
    ],
)
def test_rules(patch, cid, status, fragment):
    checks = {c["id"]: c for c in preflight.evaluate_server(srv(), {**GOOD, **patch}, None, tier=1)}
    assert checks[cid]["status"] == status, checks[cid]
    assert fragment in checks[cid]["detail"]


def test_disk_falls_back_to_df_and_never_reports_fake_zero():
    via_df = {c["id"]: c for c in preflight.evaluate_server(srv(disk_gb=24), {**GOOD, "root_size_bytes": "0", "root_df_bytes": str(23 * 1024**3)}, None, tier=1)}
    assert via_df["disk"]["status"] == PASS and "23 GB" in via_df["disk"]["detail"]
    unknown = {c["id"]: c for c in preflight.evaluate_server(srv(), {**GOOD, "root_size_bytes": "0"}, None, tier=1)}
    assert unknown["disk"]["status"] == WARN and "Couldn't measure" in unknown["disk"]["detail"]


def test_os_support_depends_on_frappe_version():
    jammy = {**GOOD, "distribution_version": "22.04"}
    v15 = {c["id"]: c for c in preflight.evaluate_server(srv(), jammy, None, tier=1, frappe_version="version-15")}
    v16 = {c["id"]: c for c in preflight.evaluate_server(srv(), jammy, None, tier=1, frappe_version="version-16")}
    assert v15["os"]["status"] == PASS
    assert v16["os"]["status"] == FAIL and "version-16 needs Ubuntu 24.04" in v16["os"]["detail"]
    noble = {c["id"]: c for c in preflight.evaluate_server(srv(), GOOD, None, tier=1, frappe_version="version-16")}
    assert noble["os"]["status"] == PASS


def test_public_versions_endpoint(client):
    """No login needed; used by the landing page."""
    data = client.get("/api/versions").json()["versions"]
    by = {v["value"]: v for v in data}
    assert [p["os"] for p in by["version-15"]["platforms"]] == ["Ubuntu 22.04", "Ubuntu 24.04"]
    assert [p["os"] for p in by["version-16"]["platforms"]] == ["Ubuntu 24.04"]
    v15_jammy = by["version-15"]["platforms"][0]
    assert v15_jammy["python"] == "3.10" and v15_jammy["mariadb"] == "10.6"
    v16 = by["version-16"]["platforms"][0]
    assert (v16["python"], v16["node"], v16["mariadb"], v16["redis"]) == ("3.14", "24", "11.8", "6+")


def test_two_gb_instance_measured_ram_passes_with_warning():
    """A '2 GB' instance reports ~1.9 GiB; it must not fail the 2 GB minimum."""
    checks = {c["id"]: c for c in preflight.evaluate_server(srv(ram_gb=2), {**GOOD, "memtotal_mb": "1910"}, None, tier=1)}
    assert checks["ram"]["status"] == WARN and "recommended" in checks["ram"]["detail"]


def test_ports_depend_on_role():
    report = {**GOOD, "listening": ["LISTEN 0 511 0.0.0.0:80 0.0.0.0:*"]}
    db_only = {c["id"]: c for c in preflight.evaluate_server(srv(roles=["db"]), report, None, tier=2)}
    assert db_only["ports"]["status"] == PASS  # port 80 isn't needed on the DB server


def test_private_network_check():
    ok = {**GOOD, "peers": [["10.0.0.20", False]]}
    bad = {**GOOD, "peers": "[['10.0.0.20', True]]"}  # ansible may stringify
    assert statuses(preflight.evaluate_server(srv(), ok, None, tier=2))["network"] == PASS
    checks = {c["id"]: c for c in preflight.evaluate_server(srv(), bad, None, tier=2)}
    assert checks["network"]["status"] == FAIL and "10.0.0.20" in checks["network"]["detail"]


def test_dns_check():
    dep = Deployment(site_name="erp.acme.example", ssl_enabled=True, tier=1)
    web = srv()
    assert preflight.dns_check(dep, web, lambda _: {"203.0.113.10"})["status"] == PASS
    wrong = preflight.dns_check(dep, web, lambda _: {"198.51.100.1"})
    assert wrong["status"] == FAIL and "not the web server" in wrong["detail"]
    missing = preflight.dns_check(dep, web, lambda _: set())
    assert missing["status"] == FAIL and "A record" in missing["detail"]
    dep.ssl_enabled = False
    assert preflight.dns_check(dep, web, lambda _: set())["status"] == WARN


def test_listening_ports_parser():
    lines = ["LISTEN 0 4096 0.0.0.0:22 0.0.0.0:*", "LISTEN 0 511 [::]:443 [::]:*", "garbage"]
    assert preflight.listening_ports(lines) == {22, 443}


def test_inventory_includes_peers_for_multi_server_tiers():
    dep = Deployment(tier=2)
    a = srv(hostname="app-01", private_ip="10.0.0.10", roles=["web", "app"])
    b = srv(hostname="db-01", public_ip=None, private_ip="10.0.0.20", roles=["db"])
    a.id, b.id = 1, 2
    dep.servers = [a, b]
    hosts = preflight.build_inventory(dep)["all"]["hosts"]
    assert hosts["app-01"]["lp_peers"] == ["10.0.0.20"]
    assert hosts["db-01"]["ansible_host"] == "10.0.0.20"
    assert hosts["app-01"]["ansible_user"] == "ubuntu"
    # Never let Ansible auto-pick python3.14 (deadsnakes) for its modules.
    assert all(h["ansible_python_interpreter"] == "/usr/bin/python3" for h in hosts.values())


# ------------------------------------------------------------------ API flow

@pytest.fixture
def run_inline(monkeypatch):
    """Run the Celery task synchronously with a fake ansible runner."""
    from app.db import SessionLocal
    from app.models import Run
    from app.workers import tasks

    state = {"outcome": None, "calls": []}

    def fake_runner(playbook, inventory, private_key, on_line=None):
        state["calls"].append((playbook, inventory))
        if on_line:
            on_line(f"leaked key? {private_key[:60]}")
        out = state["outcome"]
        out.stdout = f"PLAY [Launchpad preflight]\n{private_key}\nok: done"
        return out

    def enqueue(run_id):
        with SessionLocal() as s:
            preflight.execute(s, s.get(Run, run_id), runner=fake_runner)
        return "task-123"

    monkeypatch.setattr(tasks, "enqueue_preflight", enqueue)
    monkeypatch.setattr(preflight, "resolve", lambda _: {"203.0.113.10"})
    return state


def _deployment(client, h, **kw):
    c = make_client(client, h)
    dep = client.post("/api/deployments", json={**inv(**kw), "client_id": c["id"]}, headers=h)
    assert dep.status_code == 201, dep.text
    return dep.json()


def test_preflight_end_to_end_pass(client, db, engineer, run_inline):
    h = auth_headers(client, engineer.email)
    dep = _deployment(client, h)
    run_inline["outcome"] = PlaybookOutcome(reports={"erp-01": GOOD})

    resp = client.post(f"/api/deployments/{dep['id']}/preflight", headers=h)
    assert resp.status_code == 202, resp.text
    run = client.get(f"/api/runs/{resp.json()['id']}", headers=h).json()
    assert run["status"] == "succeeded"
    assert run["summary"]["passed"] is True
    server = run["result"]["servers"][0]
    assert server["hostname"] == "erp-01"
    assert {c["id"] for c in server["checks"]} == {"ssh", "os", "sudo", "cpu", "ram", "disk", "ports", "dns"}

    # Logs are masked: the private key never appears.
    log = run["steps"][0]["log"]
    assert "PRIVATE KEY" not in log and MASK in log

    got = client.get(f"/api/deployments/{dep['id']}", headers=h).json()
    assert got["status"] == "preflight_passed"
    assert got["servers"][0]["os_name"] == "Ubuntu" and got["servers"][0]["os_version"] == "24.04"

    actions = [a.action for a in db.scalars(select(AuditLog))]
    assert "run.started" in actions and "secret.accessed" in actions

    assert len(client.get("/api/runs", headers=h).json()) == 1



def test_preflight_failure_reported(client, engineer, run_inline):
    h = auth_headers(client, engineer.email)
    dep = _deployment(client, h)
    run_inline["outcome"] = PlaybookOutcome(unreachable={"erp-01": "Permission denied (publickey)"})
    run = client.post(f"/api/deployments/{dep['id']}/preflight", headers=h).json()
    run = client.get(f"/api/runs/{run['id']}", headers=h).json()
    assert run["status"] == "failed"
    assert run["result"]["servers"][0]["checks"][0]["status"] == "fail"
    assert client.get(f"/api/deployments/{dep['id']}", headers=h).json()["status"] == "validated"


def test_preflight_tier2_passes_peers(client, engineer, run_inline):
    h = auth_headers(client, engineer.email)
    dep = _deployment(client, h, tier=2, servers=tier2())
    reports = {"app-01": {**GOOD, "peers": [["10.0.0.20", False]]}, "db-01": {**GOOD, "peers": [["10.0.0.10", False]]}}
    run_inline["outcome"] = PlaybookOutcome(reports=reports)
    run = client.post(f"/api/deployments/{dep['id']}/preflight", headers=h).json()
    run = client.get(f"/api/runs/{run['id']}", headers=h).json()
    assert run["status"] == "succeeded", run["result"]
    _, inventory = run_inline["calls"][0]
    assert inventory["all"]["hosts"]["app-01"]["lp_peers"] == ["10.0.0.20"]


def test_preflight_queue_down_returns_503(client, engineer, monkeypatch):
    from app.workers import tasks

    def boom(_):
        raise ConnectionError("redis down")

    monkeypatch.setattr(tasks, "enqueue_preflight", boom)
    h = auth_headers(client, engineer.email)
    dep = _deployment(client, h)
    resp = client.post(f"/api/deployments/{dep['id']}/preflight", headers=h)
    assert resp.status_code == 503
    runs = client.get(f"/api/deployments/{dep['id']}/runs", headers=h).json()
    assert runs[0]["status"] == "failed"
    # A failed enqueue doesn't block the next attempt.
    monkeypatch.setattr(tasks, "enqueue_preflight", lambda _: "t")
    assert client.post(f"/api/deployments/{dep['id']}/preflight", headers=h).status_code == 202
    assert client.post(f"/api/deployments/{dep['id']}/preflight", headers=h).status_code == 409  # still pending
