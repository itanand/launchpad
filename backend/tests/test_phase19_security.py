"""Phase 19A security scan: the fact script's parsers, the rules, scoring, the online lookups (faked),
site checks (faked HTTP), the run end to end with a fake runner, the API and the reports."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditLog, Deployment, Run, RunKind, RunStatus
from app.services import security
from app.services.ansible_run import PlaybookOutcome
from tests.conftest import auth_headers
from tests.test_deploy import ev, ready_deployment

ANSIBLE = Path(get_settings().ansible_dir)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


facts_script = _load("lp_security_facts", ANSIBLE / "playbooks" / "files" / "lp_security_facts.py")


# --------------------------------------------------------------------------- fact script parsers


def test_parse_sshd_keeps_only_known_keys():
    out = facts_script.parse_sshd("port 22\nPasswordAuthentication no\npermitrootlogin prohibit-password\nciphers aes\n")
    assert out == {"port": "22", "passwordauthentication": "no", "permitrootlogin": "prohibit-password"}


def test_parse_ufw_status_verbose():
    text = """Status: active
Logging: on (low)
Default: deny (incoming), allow (outgoing), disabled (routed)
New profiles: skip

To                         Action      From
--                         ------      ----
22/tcp                     ALLOW IN    Anywhere
Nginx Full                 ALLOW IN    Anywhere
3306/tcp                   ALLOW IN    10.0.0.5
22/tcp (v6)                ALLOW IN    Anywhere (v6)
"""
    out = facts_script.parse_ufw(text)
    assert out["active"] and out["default_incoming"] == "deny"
    assert {"to": "Nginx Full", "from": "Anywhere"} in out["allow"]
    assert {"to": "3306/tcp", "from": "10.0.0.5"} in out["allow"]
    assert {"to": "22/tcp", "from": "Anywhere"} in out["allow"]


def test_parse_ss_with_processes_and_ipv6():
    text = ('LISTEN 0 4096 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=3))\n'
            'LISTEN 0 80 127.0.0.1:3306 0.0.0.0:* users:(("mariadbd",pid=2,fd=20))\n'
            'LISTEN 0 511 [::]:443 [::]:* users:(("nginx",pid=3,fd=7))\n'
            'LISTEN 0 511 *:9100 *:*\n')
    out = facts_script.parse_ss(text)
    assert out[0] == {"addr": "0.0.0.0", "port": 22, "process": "sshd"}
    assert out[1]["process"] == "mariadbd" and out[1]["addr"] == "127.0.0.1"
    assert out[2]["addr"] == "::" and out[2]["port"] == 443
    assert out[3] == {"addr": "*", "port": 9100, "process": ""}


def test_parse_apt_upgradable_flags_security_pocket():
    text = ("Listing...\n"
            "openssl/noble-updates,noble-security 3.0.13-0ubuntu3.5 amd64 [upgradable from: 3.0.13-0ubuntu3.4]\n"
            "vim/noble-updates 2:9.1.0016-1ubuntu7.4 amd64 [upgradable from: 2:9.1.0016-1ubuntu7.3]\n")
    out = facts_script.parse_apt_upgradable(text)
    assert [(p["name"], p["security"]) for p in out] == [("openssl", True), ("vim", False)]


def test_parse_sudoers_and_accounts():
    text = ("root ALL=(ALL:ALL) ALL\n%sudo ALL=(ALL:ALL) ALL\nubuntu ALL=(ALL) NOPASSWD:ALL\n"
            "frappe ALL=(ALL) NOPASSWD: /usr/bin/supervisorctl\n# deploy ALL=(ALL) NOPASSWD:ALL\nDefaults env_reset\n")
    assert facts_script.parse_sudoers(text) == [{"who": "ubuntu", "all": True}, {"who": "frappe", "all": False}]
    assert facts_script.parse_passwd_uid0("root:x:0:0::/root:/bin/bash\ntoor:x:0:0::/:/bin/sh\nu:x:1000:1000::/h:/bin/sh") == ["root", "toor"]
    assert facts_script.parse_shadow_empty("root:*:1::::::\nbob::1::::::\n") == ["bob"]
    assert facts_script.truthy("1") and facts_script.truthy(True) and not facts_script.truthy(0) and not facts_script.truthy(None)


# --------------------------------------------------------------------------- rules

SERVER = SimpleNamespace(hostname="erp-01", ssh_user="ubuntu", ssh_port=22, roles=["web", "app", "db"],
                         public_ip="203.0.113.10", private_ip=None, environment="staging")


def good_system(**over) -> dict:
    sysf = {
        "sshd": {"passwordauthentication": "no", "kbdinteractiveauthentication": "no", "permitrootlogin": "no",
                 "permitemptypasswords": "no", "maxauthtries": "4", "x11forwarding": "no"},
        "ufw": {"active": True, "default_incoming": "deny",
                "allow": [{"to": "22/tcp", "from": "Anywhere"}, {"to": "Nginx Full", "from": "Anywhere"}]},
        "listening": [{"addr": "0.0.0.0", "port": 22, "process": "sshd"}, {"addr": "0.0.0.0", "port": 443, "process": "nginx"},
                      {"addr": "0.0.0.0", "port": 80, "process": "nginx"}, {"addr": "127.0.0.1", "port": 3306, "process": "mariadbd"},
                      {"addr": "127.0.0.1", "port": 13000, "process": "redis-server"}],
        "services": {"fail2ban": "active"},
        "unattended_installed": True,
        "apt_periodic": {"APT::Periodic::Unattended-Upgrade": "1", "Unattended-Upgrade::Automatic-Reboot": "false"},
        "upgradable": {"total": 0, "security": 0, "packages": []},
        "apt_lists_age_days": 1.0,
        "reboot_required": False, "reboot_packages": [],
        "uid0": ["root"], "shadow_readable": True, "empty_passwords": [],
        "sudo_nopasswd": [{"who": "ubuntu", "all": True}, {"who": "frappe", "all": False}],
        "ntp_synchronized": True,
        "redis_conf": {"present": True, "requirepass": False, "protected_mode": True},
        "mariadb_users": {"checked": True, "risky": []},
    }
    sysf.update(over)
    return sysf


def good_bench(**over) -> dict:
    bench = {
        "found": True, "path": "/home/frappe/frappe-bench", "site": "erp.example.com",
        "versions": {"frappe": "15.40.1", "erpnext": "15.38.0"},
        "site_config": {"exists": True, "mode": "0o600", "other_read": False, "reachable": True},
        "private_dir": {"exists": True, "mode": "0o750", "other_read": False, "reachable": True},
        "developer_mode": False, "allow_tests": False,
        "settings": {"checked": True, "values": {
            "enable_two_factor_auth": "1", "allow_consecutive_login_attempts": "5", "enable_password_policy": "1",
            "minimum_password_score": "3", "session_expiry": "12:00", "disable_signup": "1", "encrypt_backup": "1"}},
        "python_packages": [{"name": "requests", "version": "2.31.0"}],
    }
    bench.update(over)
    return bench


def dep_stub(production=False, ssl=True):
    return SimpleNamespace(site_name="erp.example.com", ssl_enabled=ssl, stage=None,
                           servers=[SimpleNamespace(environment="production" if production else "staging")])


def by_id(checks):
    return {c["id"]: c for c in checks}


def evaluate(sysf=None, bench=None, production=False, root=True, server=SERVER):
    facts = {"system": sysf if sysf is not None else good_system(), "bench": bench if bench is not None else good_bench(), "is_root": root}
    srv = SimpleNamespace(**{**vars(server), "environment": "production" if production else "staging"})
    return by_id(security.evaluate_server(srv, {"facts": json.dumps(facts)}, None, dep_stub(production)))


def test_hardened_server_passes_everything():
    c = evaluate()
    bad = {k: v["detail"] for k, v in c.items() if v["status"] not in ("pass", "skip")}
    assert bad == {}
    assert "fix" in c["firewall"] and c["firewall"]["fix"] == ""  # fixes only shown on findings
    assert c["firewall"]["severity"] == "critical" and c["firewall"]["category"] == "network"


def test_weak_ssh_is_flagged_with_fix():
    c = evaluate(good_system(sshd={"passwordauthentication": "yes", "permitrootlogin": "yes", "permitemptypasswords": "yes",
                                   "maxauthtries": "6", "x11forwarding": "yes"}))
    assert c["ssh_password_auth"]["status"] == "fail" and "PasswordAuthentication" in c["ssh_password_auth"]["fix"]
    assert c["ssh_password_auth"]["fix_tag"] == "ssh"
    assert c["ssh_root_login"]["status"] == "fail"
    assert c["ssh_empty_passwords"]["status"] == "fail"
    assert c["ssh_max_auth_tries"]["status"] == "warn" and c["ssh_x11"]["status"] == "warn"
    c = evaluate(good_system(sshd={**good_system()["sshd"], "permitrootlogin": "prohibit-password"}))
    assert c["ssh_root_login"]["status"] == "warn"


def test_no_sudo_skips_root_only_checks():
    c = evaluate(good_system(sshd={}, shadow_readable=False), root=False)
    assert c["reach"]["status"] == "warn"
    assert c["ssh_password_auth"]["status"] == "skip" and c["empty_passwords"]["status"] == "skip"


def test_firewall_off_exposes_database_and_ports():
    sysf = good_system(ufw={"active": False, "default_incoming": "", "allow": []}, iptables_input_policy="ACCEPT",
                       listening=[{"addr": "0.0.0.0", "port": 22, "process": "sshd"},
                                  {"addr": "0.0.0.0", "port": 3306, "process": "mariadbd"},
                                  {"addr": "0.0.0.0", "port": 8000, "process": "gunicorn"},
                                  {"addr": "0.0.0.0", "port": 6379, "process": "redis-server"}])
    c = evaluate(sysf)
    assert c["firewall"]["status"] == "fail"
    assert c["db_exposure"]["status"] == "fail" and "mariadbd 3306" in c["db_exposure"]["detail"]
    assert c["exposed_ports"]["status"] == "fail" and "8000 (gunicorn)" in c["exposed_ports"]["detail"]
    assert c["redis_auth"]["status"] == "fail"


def test_firewall_guards_wildcard_database_but_warns():
    sysf = good_system(listening=[{"addr": "0.0.0.0", "port": 22, "process": "sshd"},
                                  {"addr": "0.0.0.0", "port": 3306, "process": "mariadbd"},
                                  {"addr": "0.0.0.0", "port": 9100, "process": "node_exporter"}])
    sysf["ufw"]["allow"].append({"to": "9100/tcp", "from": "198.51.100.7"})
    c = evaluate(sysf)
    assert c["db_exposure"]["status"] == "warn"
    assert c["exposed_ports"]["status"] == "pass" and "firewall blocks 9100" in c["exposed_ports"]["detail"]
    # ...unless a rule opens it to everyone.
    sysf["ufw"]["allow"].append({"to": "3306", "from": "Anywhere"})
    assert evaluate(sysf)["db_exposure"]["status"] == "fail"


def test_private_bind_database_passes_on_tier2_db_server():
    db_server = SimpleNamespace(**{**vars(SERVER), "roles": ["db"], "private_ip": "10.0.0.6"})
    sysf = good_system(listening=[{"addr": "0.0.0.0", "port": 22, "process": "sshd"},
                                  {"addr": "10.0.0.6", "port": 3306, "process": "mariadbd"}])
    c = evaluate(sysf, bench={"found": False}, server=db_server)
    assert c["db_exposure"]["status"] == "pass"
    assert "developer_mode" not in c  # no bench on the DB server


def test_update_policy_differs_for_production():
    # Unattended upgrades: right for staging, a warning on production (D27), and auto-reboot fails there.
    assert evaluate()["auto_updates"]["status"] == "pass"
    assert evaluate(production=True)["auto_updates"]["status"] == "warn"
    reboot = good_system(apt_periodic={"APT::Periodic::Unattended-Upgrade": "1", "Unattended-Upgrade::Automatic-Reboot": "true"})
    assert evaluate(reboot, production=True)["auto_updates"]["status"] == "fail"
    off = good_system(apt_periodic={"APT::Periodic::Unattended-Upgrade": "0"})
    assert evaluate(off, production=True)["auto_updates"]["status"] == "pass"
    assert evaluate(off)["auto_updates"]["status"] == "warn"


def test_pending_security_updates_and_stale_lists():
    up = {"total": 5, "security": 2, "packages": [{"name": "openssl", "security": True}, {"name": "libc6", "security": True},
                                                 {"name": "vim", "security": False}]}
    c = evaluate(good_system(upgradable=up, reboot_required=True, reboot_packages=["linux-image-6.8"]))
    assert c["security_updates"]["status"] == "fail" and "openssl, libc6" in c["security_updates"]["detail"]
    assert c["reboot_required"]["status"] == "warn" and "linux-image" in c["reboot_required"]["detail"]
    stale = evaluate(good_system(apt_lists_age_days=30))["security_updates"]
    assert stale["status"] == "warn" and "30 days old" in stale["detail"]


def test_accounts_and_sudo():
    c = evaluate(good_system(uid0=["root", "toor"], empty_passwords=["bob"], sudo_nopasswd=[{"who": "deploy", "all": True}]))
    assert c["uid0"]["status"] == "fail" and "toor" in c["uid0"]["detail"]
    assert c["empty_passwords"]["status"] == "fail"
    assert c["sudo_nopasswd"]["status"] == "warn" and "deploy" in c["sudo_nopasswd"]["detail"]


def test_frappe_settings_and_permissions():
    weak = good_bench(developer_mode=True, allow_tests=True,
                      site_config={"exists": True, "mode": "0o644", "other_read": True, "reachable": True},
                      private_dir={"exists": True, "mode": "0o755", "other_read": True, "reachable": False},
                      settings={"checked": True, "values": {"session_expiry": "240:00"}})
    c = evaluate(bench=weak, production=True)
    assert c["site_config_perms"]["status"] == "fail"
    assert c["private_files_perms"]["status"] == "pass"  # parent folder blocks other users
    assert c["developer_mode"]["status"] == "fail" and c["allow_tests"]["status"] == "fail"
    for cid in ("two_factor", "login_lockout", "password_policy", "session_expiry", "signup", "backup_encryption"):
        assert c[cid]["status"] == "warn", cid
    # Not production: developer mode is a warning.
    assert evaluate(bench=weak)["developer_mode"]["status"] == "warn"
    unread = evaluate(bench=good_bench(settings={"checked": False, "error": "couldn't query the site database"}))
    assert unread["two_factor"]["status"] == "skip" and "couldn't query" in unread["two_factor"]["detail"]


def test_unreachable_and_empty_facts():
    out = security.evaluate_server(SERVER, None, "Permission denied (publickey)", dep_stub())
    assert out[0]["id"] == "reach" and out[0]["status"] == "fail" and "authorized_keys" in out[0]["detail"]
    out = security.evaluate_server(SERVER, {"facts": "", "facts_error": "python3 missing"}, None, dep_stub())
    assert out[0]["status"] == "fail" and "python3 missing" in out[0]["detail"]
    # Ansible may hand the JSON back already parsed.
    out = security.evaluate_server(SERVER, {"facts": {"system": good_system(), "bench": {"found": False}, "is_root": True}}, None, dep_stub())
    assert by_id(out)["firewall"]["status"] == "pass"


def test_score_weighs_by_severity_and_ignores_skips():
    groups = [{"checks": [security.check("firewall", "pass", ""), security.check("ssh_x11", "fail", ""),
                          security.check("fail2ban", "warn", ""), security.check("mariadb_users", "skip", ""),
                          security.check("reach", "pass", "")]}]
    s = security.summarize(groups)
    # firewall 10 + x11 0/1 + fail2ban 1.5/3 = 11.5 / 14
    assert s["score"] == round(100 * 11.5 / 14) and s["grade"] == "B"
    assert s["failed_by_severity"]["low"] == 1 and s["fail"] == 1 and not s["passed"]
    assert security.grade(95) == "A" and security.grade(30) == "F" and security.grade(None) is None


# --------------------------------------------------------------------------- online lookups


def mock_http(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_latest_patch_and_version_check():
    security._CACHE.clear()  # noqa: SLF001

    def handler(req):
        assert "api.github.com/repos/frappe/frappe/tags" in str(req.url)
        return httpx.Response(200, json=[{"name": "v16.1.0"}, {"name": "v15.45.2"}, {"name": "v15.9.9"}, {"name": "v15.45.2-beta"}])

    http = mock_http(handler)
    assert security.latest_patch("frappe", 15, http) == "15.45.2"
    c = security.version_check({"frappe": "15.40.1"}, {"frappe": "15.45.2"})
    assert c["status"] == "warn" and "15.45.2" in c["detail"]
    assert security.version_check({"frappe": "15.45.2"}, {"frappe": "15.45.2"})["status"] == "pass"
    assert security.version_check({"frappe": "15.x.x-develop"}, {"frappe": None})["status"] == "skip"


def test_osv_lookup_and_deps_check():
    security._CACHE.clear()  # noqa: SLF001
    sent = {}

    def handler(req):
        sent.update(json.loads(req.content))
        return httpx.Response(200, json={"results": [{"vulns": [{"id": "GHSA-1"}, {"id": "PYSEC-2"}]}, {}]})

    pkgs = [{"name": "requests", "version": "2.19.0"}, {"name": "six", "version": "1.16.0"}]
    vulns = security.osv_vulnerabilities(pkgs, mock_http(handler))
    assert vulns == {"requests==2.19.0": ["GHSA-1", "PYSEC-2"]}
    # Only names and versions leave Launchpad.
    assert sent["queries"][0] == {"package": {"name": "requests", "ecosystem": "PyPI"}, "version": "2.19.0"}
    c = security.deps_check(pkgs, vulns)
    assert c["status"] == "fail" and "GHSA-1" in c["detail"]
    assert security.deps_check(pkgs, {})["status"] == "pass"
    assert security.deps_check(pkgs, None)["status"] == "skip"
    down = security.osv_vulnerabilities([{"name": "x", "version": "1"}], mock_http(lambda r: httpx.Response(503)))
    assert down is None


# --------------------------------------------------------------------------- site checks


def site_handler(redirect=True, hsts="max-age=31536000", server="nginx", listed=False):
    def handler(req):
        url = str(req.url)
        if url.startswith("http://"):
            return httpx.Response(301, headers={"location": "https://erp.example.com/"}) if redirect else httpx.Response(200, text="hi")
        if "/private/" in url:
            return httpx.Response(200, text="<h1>Index of /private/files/</h1>") if listed else httpx.Response(403)
        h = {"server": server, "x-frame-options": "SAMEORIGIN", "x-content-type-options": "nosniff",
             "referrer-policy": "same-origin"}
        if hsts:
            h["strict-transport-security"] = hsts
        return httpx.Response(200, headers=h, text="login")
    return handler


def test_site_checks_good_and_bad():
    dep = dep_stub()
    good = by_id(security.site_checks(dep, mock_http(site_handler()), lambda h: 60, lambda h: False))
    assert all(c["status"] == "pass" for c in good.values()), {k: v["detail"] for k, v in good.items()}
    bad = by_id(security.site_checks(dep, mock_http(site_handler(redirect=False, hsts="", server="nginx/1.24.0", listed=True)),
                                     lambda h: 5, lambda h: True))
    assert bad["http_redirect"]["status"] == "fail" and bad["hsts"]["status"] == "fail"
    assert bad["server_tokens"]["status"] == "warn" and bad["tls_versions"]["status"] == "fail"
    assert bad["certificate"]["status"] == "warn" and bad["private_files_public"]["status"] == "fail"
    plain = by_id(security.site_checks(dep_stub(ssl=False), mock_http(site_handler()), lambda h: 60, lambda h: None))
    assert plain["https_enabled"]["status"] == "fail" and "hsts" not in plain


# --------------------------------------------------------------------------- the run, API and reports


class FakeScanRunner:
    def __init__(self, facts=None, unreachable=None):
        self.calls = []
        self.facts = facts
        self.unreachable = unreachable or {}

    def __call__(self, playbook, inventory, private_key, *, extravars, on_event, timeout, **kw):
        self.calls.append({"playbook": playbook, "extravars": extravars, "inventory": inventory})
        for host in inventory["all"]["hosts"]:
            if host in self.unreachable:
                continue
            facts = self.facts or {"system": good_system(upgradable={"total": 1, "security": 1,
                                                                     "packages": [{"name": "openssl", "security": True}]}),
                                   "bench": good_bench(), "is_root": True}
            on_event(ev("runner_on_ok", task=security.REPORT_TASK, host=host, stdout=f"ok: [{host}]",
                        res={"msg": {"sudo_ok": True, "facts": json.dumps(facts), "facts_error": ""}}))
        return PlaybookOutcome(rc=0, status="successful", stdout="", unreachable=dict(self.unreachable))


def online_http():
    def handler(req):
        url = str(req.url)
        if "osv.dev" in url:
            n = len(json.loads(req.content)["queries"])
            return httpx.Response(200, json={"results": [{} for _ in range(n)]})
        if "api.github.com" in url:
            tag = "v15.38.0" if "/erpnext/" in url else "v15.40.1"
            return httpx.Response(200, json=[{"name": tag}, {"name": "v14.99.0"}])
        return site_handler()(req)
    return mock_http(handler)


@pytest.fixture
def scans(monkeypatch):
    """Run queued security scans inline with a fake runner and faked HTTP."""
    from app.db import SessionLocal
    from app.workers import tasks

    fake = FakeScanRunner()
    security._CACHE.clear()  # noqa: SLF001

    def enqueue(run_id):
        with SessionLocal() as s:
            security.execute(s, s.get(Run, run_id), runner=fake, http_client=online_http(),
                             cert_days=lambda h: 80, tls_probe=lambda h: False)
        return "scan-task"

    monkeypatch.setattr(tasks, "enqueue_security_scan", enqueue)
    return fake


def test_scan_end_to_end(client, db, engineer, scans):
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    resp = client.post(f"/api/deployments/{dep['id']}/security-scan", headers=h)
    assert resp.status_code == 202, resp.text
    run = client.get(f"/api/runs/{resp.json()['id']}", headers=h).json()
    assert run["kind"] == "security_scan" and run["status"] == "succeeded", run
    call = scans.calls[-1]
    assert call["playbook"].endswith("security_scan.yml")
    assert call["extravars"] == {"lp_site_name": dep["site_name"], "lp_bench_path": "/home/frappe/frappe-bench"}

    groups = {g["hostname"]: {c["id"]: c for c in g["checks"]} for g in run["result"]["servers"]}
    assert set(groups) == {"erp-01", dep["site_name"]}
    server = groups["erp-01"]
    assert server["security_updates"]["status"] == "fail"
    assert server["frappe_patch"]["status"] == "pass" and server["python_deps"]["status"] == "pass"
    assert groups[dep["site_name"]]["certificate"]["status"] == "pass"
    s = run["result"]["summary"]
    assert 0 < s["score"] < 100 and s["failed_by_severity"]["high"] == 1
    assert [st["status"] for st in run["steps"]] == ["succeeded"] * 3

    # One scan at a time; the audit log records who started it.
    started = db.scalars(select(AuditLog).where(AuditLog.action == "run.started")).all()
    assert any((a.details or {}).get("kind") == "security_scan" for a in started)

    ov = client.get("/api/security/overview", headers=h).json()
    assert ov[0]["last_scan"]["score"] == s["score"] and ov[0]["last_scan"]["grade"] == s["grade"]


def test_scan_reports_hide_ips_for_customers(client, db, engineer, scans):
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    run_id = client.post(f"/api/deployments/{dep['id']}/security-scan", headers=h).json()["id"]
    md = client.get(f"/api/runs/{run_id}/security-report.md", headers=h)
    assert md.status_code == 200 and f"# Security scan: {dep['site_name']}" in md.text
    assert "## Findings to fix" in md.text and "Security updates installed" in md.text and "203.0.113.10" in md.text
    customer = client.get(f"/api/runs/{run_id}/security-report.md?customer=true", headers=h).text
    assert "203.0.113.10" not in customer and "Findings to fix" in customer
    pdf = client.get(f"/api/runs/{run_id}/security-report.pdf?customer=true", headers=h)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    downloads = db.scalars(select(AuditLog).where(AuditLog.action == "report.downloaded")).all()
    assert len(downloads) == 3 and all((a.details or {}).get("report") == "security_scan" for a in downloads)


def test_unreachable_servers_fail_the_run(client, db, engineer, monkeypatch):
    from app.db import SessionLocal
    from app.workers import tasks

    fake = FakeScanRunner(unreachable={"erp-01": "Permission denied (publickey)"})

    def enqueue(run_id):
        with SessionLocal() as s:
            security.execute(s, s.get(Run, run_id), runner=fake, http_client=online_http(),
                             cert_days=lambda h: 80, tls_probe=lambda h: False)
        return "t"

    monkeypatch.setattr(tasks, "enqueue_security_scan", enqueue)
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    run = client.post(f"/api/deployments/{dep['id']}/security-scan", headers=h).json()
    run = client.get(f"/api/runs/{run['id']}", headers=h).json()
    assert run["status"] == "failed" and run["error_summary"] == "No server could be scanned"


def test_online_checks_can_be_turned_off(client, db, engineer, scans, monkeypatch):
    monkeypatch.setattr(get_settings(), "security_online_checks", False)
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    run_id = client.post(f"/api/deployments/{dep['id']}/security-scan", headers=h).json()["id"]
    run = client.get(f"/api/runs/{run_id}", headers=h).json()
    server = {c["id"]: c for c in run["result"]["servers"][0]["checks"]}
    assert server["python_deps"]["status"] == "skip" and "SECURITY_ONLINE_CHECKS" in server["python_deps"]["detail"]


def test_scan_needs_servers_and_one_at_a_time(client, db, engineer, monkeypatch):
    from app.workers import tasks

    monkeypatch.setattr(tasks, "enqueue_security_scan", lambda run_id: "queued")
    h = auth_headers(client, engineer.email)
    dep = ready_deployment(client, db, h)
    assert client.post(f"/api/deployments/{dep['id']}/security-scan", headers=h).status_code == 202
    again = client.post(f"/api/deployments/{dep['id']}/security-scan", headers=h)
    assert again.status_code == 409 and "already running" in again.json()["detail"]
    d = db.get(Deployment, __import__("uuid").UUID(dep["id"]))
    assert db.scalar(select(Run).where(Run.deployment_id == d.id, Run.kind == RunKind.security_scan)).status == RunStatus.pending


def test_playbook_is_read_only():
    text = (ANSIBLE / "playbooks" / "security_scan.yml").read_text(encoding="utf-8")
    script = (ANSIBLE / "playbooks" / "files" / "lp_security_facts.py").read_text(encoding="utf-8")
    assert "changed_when: false" in text and "apt update" not in text.replace("No `apt update`", "")
    for forbidden in ("apt-get install", "apt install", "ufw allow", "ufw enable", "systemctl restart", "chmod", "open(path, \"w\""):
        assert forbidden not in script, forbidden
    # The database password never goes on a command line.
    assert "MYSQL_PWD" in script and "-p" + "{" not in script
