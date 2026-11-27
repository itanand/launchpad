"""Phase 20: Shield. Sign-in locations (20A), IP lookup and exposure scans with the scope guard (20B), the Shield
overview and reports (20C), and code checks on every deploy (20D), with fake nmap, scanners and Ansible runs.

The rules are the point: sign-in IPs never leave Launchpad, only in-scope addresses are ever scanned, findings never
block a deploy, and a found secret is never more than a file and a line."""

import gzip
import io
import json
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import yaml
from sqlalchemy import select

from app.core.config import get_settings
from app.models import (
    AuditLog,
    Client,
    CodeCheck,
    ExposureScan,
    FindingSuppression,
    Run,
    RunStatus,
    Secret,
    ShieldScore,
    UserRole,
    UserSession,
)
from app.models.base import utcnow
from app.services import alerts, codecheck, exposure, geoip, hosting, netlookup, sessions, shield
from tests.conftest import auth_headers
from tests.test_deploy import ev, ready_deployment
from tests.test_phase18_hosting import FakeHostingRunner, _ready_app, app_body, make_setup, mark_prepared

ROOT = Path(__file__).resolve().parents[2]
ANSIBLE = Path(get_settings().ansible_dir)
PUBLIC_IP = "34.93.10.10"  # documentation ranges (203.0.113.x) aren't public, and Shield only scans public IPs


def _actions(db) -> list[str]:
    db.expire_all()
    return list(db.scalars(select(AuditLog.action).order_by(AuditLog.created_at)))


def public_deployment(client, db, h, ip=PUBLIC_IP, **kw):
    servers = [{"hostname": "erp-01", "public_ip": ip, "roles": ["web", "app", "db"], "vcpu": 4, "ram_gb": 8,
                "disk_gb": 80, "environment": kw.pop("env", "staging")}]
    return ready_deployment(client, db, h, servers=servers, **kw)


# =========================================================================== 20A: sign-in locations

GEO = {
    "49.36.1.1": {"country_code": "IN", "country": "India", "city": "Mumbai", "asn": 55836, "org": "Reliance Jio"},
    "49.36.1.77": {"country_code": "IN", "country": "India", "city": "Mumbai", "asn": 55836, "org": "Reliance Jio"},
    "52.10.0.5": {"country_code": "US", "country": "United States", "city": "Boardman", "asn": 16509, "org": "Amazon.com, Inc."},
}


@pytest.fixture
def from_ip(monkeypatch):
    """Sign in "from" an address: TestClient always connects as 'testclient'."""
    state = {"ip": "49.36.1.1", "geo": True}
    monkeypatch.setattr(sessions, "client_ip", lambda request: state["ip"])
    monkeypatch.setattr(geoip, "lookup", lambda ip: (GEO.get(ip) if state["geo"] else None) if geoip.is_public(ip)
                        else ({"private": True, "label": "Private network"} if ip else None))
    return state


def test_new_country_is_flagged_audited_and_emailed(client, db, engineer, from_ip, _no_real_queue):
    auth_headers(client, engineer.email)  # first ever sign-in: never "new"
    from_ip["ip"] = "49.36.1.77"
    auth_headers(client, engineer.email)  # same country
    assert "auth.new_location" not in _actions(db)
    from_ip["ip"] = "52.10.0.5"
    h = auth_headers(client, engineer.email)
    sess = db.scalars(select(UserSession).order_by(UserSession.created_at.desc())).first()
    assert sess.new_location is True and sess.geo["country_code"] == "US"
    assert "auth.new_location" in _actions(db)
    login_ok = db.scalars(select(AuditLog).where(AuditLog.action == "auth.login")
                          .order_by(AuditLog.created_at.desc())).first()
    assert login_ok.details["new_location"] is True and login_ok.details["place"] == "Boardman, United States"
    mails = [q for q in _no_real_queue if isinstance(q, tuple) and q[0] == "new_location"]
    assert len(mails) == 1 and mails[0][1] == [engineer.email] and mails[0][3] == "Boardman, United States"

    # The corner badge: where this session came from, and the sign-in before it.
    me = client.get("/api/auth/me", headers=h).json()
    assert me["session_ip"] == "52.10.0.5" and me["session_place"] == "Boardman, United States"
    assert me["previous_sign_in"]["ip"] == "49.36.1.77" and me["previous_sign_in"]["place"] == "Mumbai, India"
    rows = client.get("/api/auth/sign-ins", headers=h).json()
    assert [r["ip"] for r in rows["sign_ins"]] == ["52.10.0.5", "49.36.1.77", "49.36.1.1"]
    assert rows["sign_ins"][0]["current"] is True and rows["sign_ins"][0]["new_location"] is True
    assert "DB-IP" in rows["attribution"]


def test_admin_new_location_also_emails_the_other_admins(client, db, admin, make_user, from_ip, _no_real_queue):
    other = make_user("second-admin@8848digital.com", UserRole.admin)
    auth_headers(client, admin.email)
    from_ip["ip"] = "52.10.0.5"
    auth_headers(client, admin.email)
    mail = next(q for q in _no_real_queue if isinstance(q, tuple) and q[0] == "new_location")
    assert mail[1][0] == admin.email and other.email in mail[1]


def test_without_geoip_files_a_new_network_counts(client, db, engineer, from_ip):
    from_ip["geo"] = False
    auth_headers(client, engineer.email)
    from_ip["ip"] = "49.36.1.77"  # same /24
    auth_headers(client, engineer.email)
    assert "auth.new_location" not in _actions(db)
    from_ip["ip"] = "52.10.0.5"
    auth_headers(client, engineer.email)
    assert "auth.new_location" in _actions(db)


def test_private_addresses_are_never_new(client, db, engineer, from_ip):
    auth_headers(client, engineer.email)
    from_ip["ip"] = "10.1.2.3"
    auth_headers(client, engineer.email)
    assert "auth.new_location" not in _actions(db)


def test_sign_in_pages_are_reachable_during_account_setup(client, db, engineer):
    engineer.must_change_password = True
    db.commit()
    h = auth_headers(client, engineer.email)
    assert client.get("/api/auth/sign-ins", headers=h).status_code == 200
    assert client.get("/api/shield/overview", headers=h).status_code == 403


def test_geoip_lookup_is_local_and_handles_missing_files():
    geoip.reset()
    assert geoip.lookup("10.0.0.1") == {"private": True, "label": "Private network"}
    assert geoip.lookup("8.8.8.8") is None  # no files in the test folder: unknown, never an error
    assert geoip.lookup("not-an-ip") is None and geoip.lookup(None) is None
    assert geoip.place({"city": "Pune", "country": "India"}) == "Pune, India"
    assert geoip.place({"country": "India"}) == "India" and geoip.place(None) is None
    assert geoip.status()["files"] == {"city": None, "asn": None}


def test_geoip_refresh_downloads_monthly_and_falls_back_to_last_month(monkeypatch, tmp_path):
    import maxminddb

    monkeypatch.setattr(get_settings(), "geoip_dir", tmp_path)
    monkeypatch.setattr(maxminddb, "open_database", lambda p: type("R", (), {"close": lambda self: None})())
    asked = []

    def handler(req):
        asked.append(str(req.url))
        if "2026-12" in str(req.url):
            return httpx.Response(404)  # not published yet on the 1st
        return httpx.Response(200, content=gzip.compress(b"MMDB-" + str(req.url).encode()))

    now = datetime(2026, 12, 1, 3, tzinfo=UTC)
    out = geoip.refresh(now=now, force=True, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert out == {"city": "updated", "asn": "updated"}
    assert "dbip-city-lite-2026-11.mmdb.gz" in asked[1] and "dbip-asn-lite-2026-11.mmdb.gz" in asked[3]
    assert (tmp_path / "dbip-city-lite.mmdb").read_bytes().startswith(b"MMDB-")
    # With a file in place, only a newer month replaces it: a missing December keeps November's file.
    out = geoip.refresh(now=now, force=True, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert out["city"].startswith("error") and (tmp_path / "dbip-city-lite.mmdb").exists()
    assert not list(tmp_path.glob("*.tmp*"))
    assert geoip.refresh(now=now) == {"skipped": "GEOIP_DOWNLOAD=false"}


def test_real_client_ip_only_from_trusted_proxies():
    """docker-compose.prod.yml trusts loopback and the Docker networks only; uvicorn then reads X-Forwarded-For from
    the right and stops at the first untrusted hop, so a client can't spoof its address."""
    import asyncio

    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    compose = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text())
    trusted = compose["x-backend"]["environment"]["FORWARDED_ALLOW_IPS"]
    assert trusted != "*" and "172.16.0.0/12" in trusted

    def client_of(peer, xff):
        seen = {}

        async def app(scope, receive, send):
            seen["client"] = scope["client"][0]

        mw = ProxyHeadersMiddleware(app, trusted_hosts=trusted)
        scope = {"type": "http", "client": (peer, 1234), "headers": [(b"x-forwarded-for", xff.encode())], "scheme": "http"}
        asyncio.run(mw(scope, None, None))
        return seen["client"]

    # host nginx (sets XFF to the real address) -> Docker gateway -> frontend container -> backend
    assert client_of("172.18.0.4", "49.36.1.1, 172.18.0.1") == "49.36.1.1"
    # a client sending its own X-Forwarded-For can't pick its address
    assert client_of("172.18.0.4", "1.2.3.4, 49.36.1.1, 172.18.0.1") == "49.36.1.1"
    # a request that didn't come through a trusted hop keeps its peer address
    assert client_of("49.36.1.1", "1.2.3.4") == "49.36.1.1"


# =========================================================================== 20B: lookup and exposure scans

NMAP_XML = """<?xml version="1.0"?>
<nmaprun scanner="nmap" version="7.94">
<host><address addr="{ip}" addrtype="ipv4"/><ports>
<port protocol="tcp" portid="22"><state state="open"/><service name="ssh" product="OpenSSH" version="9.6p1"/></port>
<port protocol="tcp" portid="80"><state state="open"/><service name="http" product="nginx"/></port>
<port protocol="tcp" portid="443"><state state="open"/><service name="http" product="nginx" tunnel="ssl"/>
<script id="ssl-cert" output="cert"><table key="subject"><elem key="commonName">erp.acme.example</elem></table>
<table key="issuer"><elem key="commonName">R11</elem><elem key="organizationName">Let's Encrypt</elem></table>
<table key="validity"><elem key="notBefore">2026-11-01T00:00:00</elem><elem key="notAfter">{not_after}</elem></table></script></port>
{extra}
</ports></host></nmaprun>"""
DB_PORTS = """<port protocol="tcp" portid="3306"><state state="open"/><service name="mysql" product="MariaDB" version="10.11"/></port>
<port protocol="tcp" portid="6379"><state state="open"/><service name="redis" product="Redis key-value store"/></port>
<port protocol="tcp" portid="8000"><state state="open"/><service name="http" product="gunicorn"/></port>"""


def nmap(extra=DB_PORTS, not_after="2099-01-01T00:00:00"):
    calls = []

    def run(argv):
        calls.append(argv)
        return NMAP_XML.format(ip=argv[-1], extra=extra, not_after=not_after)

    run.calls = calls
    return run


@pytest.fixture
def no_dns(monkeypatch):
    names = {"erp.acme.example": [PUBLIC_IP], "scope.partner.example": ["35.200.1.2"]}
    monkeypatch.setattr(netlookup, "resolve", lambda host: names.get(host, []))
    monkeypatch.setattr(netlookup, "reverse_dns", lambda ip: "ec2-34-93-10-10.compute.example" if ip == PUBLIC_IP else None)
    monkeypatch.setattr(geoip, "lookup", lambda ip: {"country_code": "IN", "country": "India", "asn": 16509,
                                                     "org": "Amazon.com, Inc."} if geoip.is_public(ip) else None)
    return names


def test_lookup_ip_and_hostname(client, db, engineer, no_dns):
    h = auth_headers(client, engineer.email)
    dep = public_deployment(client, db, h)
    r = client.get("/api/shield/lookup", params={"q": PUBLIC_IP}, headers=h)
    assert r.status_code == 200, r.text
    a = r.json()["addresses"][0]
    assert a["public"] is True and a["reverse_dns"].startswith("ec2-") and a["provider"]["key"] == "aws"
    assert a["servers"][0]["deployment_id"] == dep["id"] and a["servers"][0]["match"] == "public_ip"
    host = client.get("/api/shield/lookup", params={"q": "erp.acme.example"}, headers=h).json()
    assert host["kind"] == "hostname" and host["addresses"][0]["ip"] == PUBLIC_IP
    assert client.get("/api/shield/lookup", params={"q": "http://x/?a=1"}, headers=h).status_code == 422
    assert client.get("/api/shield/lookup", params={"q": "10.0.0.0/8"}, headers=h).status_code == 422
    assert _actions(db).count("shield.lookup") == 2


def test_scope_guard_allows_registered_servers_and_recorded_scope_only(client, db, engineer, admin, no_dns, _no_real_queue):
    h = auth_headers(client, engineer.email)
    dep = public_deployment(client, db, h)
    cid = dep["client_id"]
    ok = client.post(f"/api/shield/clients/{cid}/scans", json={"address": PUBLIC_IP, "profile": "top100"}, headers=h)
    assert ok.status_code == 202, ok.text
    assert ok.json()["status"] == "queued" and uuid.UUID(ok.json()["id"]) in _no_real_queue
    # Anything else is refused and audited: arbitrary internet hosts, private addresses, junk.
    for addr in ("8.8.8.8", "10.0.0.5", "127.0.0.1", "scope.partner.example"):
        r = client.post(f"/api/shield/clients/{cid}/scans", json={"address": addr}, headers=h)
        assert r.status_code == 403, (addr, r.text)
    assert _actions(db).count("shield.scan_refused") == 4
    # Only admins add to the scope, and only with the authorisation recorded.
    body = {"address": "scope.partner.example", "label": "Partner VPN", "reference": "Ticket OPS-123, signed SoW"}
    assert client.post(f"/api/shield/clients/{cid}/targets", json=body, headers=h).status_code == 403
    ha = auth_headers(client, admin.email)
    short = client.post(f"/api/shield/clients/{cid}/targets", json={**body, "reference": "ok"}, headers=ha)
    assert short.status_code == 422
    assert client.post(f"/api/shield/clients/{cid}/targets", json={**body, "address": "192.168.1.1"}, headers=ha).status_code == 422
    t = client.post(f"/api/shield/clients/{cid}/targets", json=body, headers=ha)
    assert t.status_code == 201, t.text
    scan = client.post(f"/api/shield/clients/{cid}/scans", json={"address": "scope.partner.example"}, headers=h)
    assert scan.status_code == 202 and scan.json()["ip"] == "35.200.1.2"
    # The hostname entry still matches when the worker runs it (re-checked by name, scanned by address).
    s = db.get(ExposureScan, uuid.UUID(scan.json()["id"]))
    exposure.execute(db, s, runner=nmap(extra=""))
    assert s.status == "succeeded" and s.ip == "35.200.1.2", s.error
    started = db.scalars(select(AuditLog).where(AuditLog.action == "shield.scan_started")).all()
    assert {a.details["allowed_by"] for a in started} == {"registered server", "scan scope (Ticket OPS-123, signed SoW)"}
    # Removing the scope entry takes it out of scope at once, also for a scan already queued.
    queued = client.post(f"/api/shield/clients/{cid}/scans", json={"address": "scope.partner.example"}, headers=h).json()
    assert client.delete(f"/api/shield/targets/{t.json()['id']}", headers=ha).status_code == 204
    q = db.get(ExposureScan, uuid.UUID(queued["id"]))
    exposure.execute(db, q, runner=nmap())
    assert q.status == "failed" and q.error.startswith("Refused")


def test_scan_finds_exposed_databases_and_tracks_changes(client, db, engineer, no_dns):
    h = auth_headers(client, engineer.email)
    dep = public_deployment(client, db, h)
    cid = dep["client_id"]
    first = client.post(f"/api/shield/clients/{cid}/scans", json={"address": PUBLIC_IP}, headers=h).json()
    fake = nmap()
    exposure.execute(db, db.get(ExposureScan, uuid.UUID(first["id"])), runner=fake)
    argv = fake.calls[0]
    assert argv[-1] == PUBLIC_IP and "-sT" in argv and "--script" in argv and argv[argv.index("--script") + 1] == "ssl-cert"
    assert "--top-ports" in argv and "--max-rate" in argv
    detail = client.get(f"/api/shield/scans/{first['id']}", headers=h).json()
    assert detail["status"] == "succeeded" and detail["summary"]["open_ports"] == [22, 80, 443, 3306, 6379, 8000]
    by_port = {f["port"]: f for f in detail["findings"]}
    assert by_port[3306]["severity"] == "critical" and by_port[3306]["fix_tags"] == ["firewall", "mariadb"]
    assert by_port[6379]["severity"] == "critical" and "redis" in by_port[6379]["fix_tags"]
    assert by_port[8000]["severity"] == "high"
    assert not ({22, 80, 443} & set(by_port))  # expected for a Tier 1 server
    assert by_port[3306]["deployment_id"] == dep["id"]
    assert detail["summary"]["critical"] == 2 and detail["summary"]["score"] < 50
    tls = next(p for p in detail["ports"] if p["port"] == 443)["tls"]
    assert tls["issuer"] == "R11" and tls["self_signed"] is False

    # Exposed ports open incidents; closing them resolves them on the next scan.
    fired = [f for f in alerts.findings(db) if f.rule == "exposure"]
    assert {f.severity for f in fired if f.state == "firing"} == {"critical", "warning"} and len(fired) == 3
    alerts.evaluate(db, enqueue=False)
    second = client.post(f"/api/shield/clients/{cid}/scans", json={"address": PUBLIC_IP}, headers=h).json()
    exposure.execute(db, db.get(ExposureScan, uuid.UUID(second["id"])), runner=nmap(extra=""))
    d2 = client.get(f"/api/shield/scans/{second['id']}", headers=h).json()
    assert d2["changes"]["closed"] == [3306, 6379, 8000] and d2["changes"]["opened"] == []
    assert d2["findings"] == [] and d2["summary"]["score"] == 100
    assert [len(x) for x in (d2["history"],)] == [2]
    assert all(f.state == "ok" for f in alerts.findings(db) if f.rule == "exposure")


def test_expiring_and_self_signed_certificates():
    now = datetime(2026, 11, 27)
    _, ports = exposure.parse_xml(NMAP_XML.format(ip=PUBLIC_IP, extra="", not_after="2026-12-05T00:00:00"), now=now)
    assert next(p for p in ports if p["port"] == 443)["tls"]["days_left"] == 8
    f = exposure.findings_for(ports, None, None)
    assert any(x["title"].startswith("Certificate on port 443 expires in 8 days") for x in f)


def test_nmap_arguments_are_fixed():
    assert exposure.nmap_argv("2600:1f18::1", "full")[1] == "-6"
    with pytest.raises(ValueError):
        exposure.nmap_argv("34.93.10.10 -oN /etc/passwd", "top100")
    with pytest.raises(exposure.ExposureError):
        exposure.nmap_argv(PUBLIC_IP, "aggressive")


def test_scans_are_rate_limited_and_one_at_a_time(client, db, engineer, no_dns, monkeypatch):
    h = auth_headers(client, engineer.email)
    dep = public_deployment(client, db, h)
    cid = dep["client_id"]
    assert client.post(f"/api/shield/clients/{cid}/scans", json={"address": PUBLIC_IP}, headers=h).status_code == 202
    busy = client.post(f"/api/shield/clients/{cid}/scans", json={"address": PUBLIC_IP}, headers=h)
    assert busy.status_code == 409 and "already running" in busy.json()["detail"]
    monkeypatch.setattr(get_settings(), "shield_scans_per_hour", 1)
    db.query(ExposureScan).update({"status": "succeeded"})
    db.commit()
    assert client.post(f"/api/shield/clients/{cid}/scans", json={"address": PUBLIC_IP}, headers=h).status_code == 429


def test_scheduled_scans_follow_the_chosen_frequency(client, db, engineer, no_dns, _no_real_queue):
    h = auth_headers(client, engineer.email)
    dep = public_deployment(client, db, h)
    cid = dep["client_id"]
    r = client.put(f"/api/shield/clients/{cid}/schedule", json={"frequency": "weekly", "profile": "top100"}, headers=h)
    assert r.status_code == 200 and r.json()["next_run_at"]
    assert "shield.schedule_updated" in _actions(db)
    assert exposure.run_schedules(db, now=utcnow())["started"] == 0  # not due yet (5 minutes from now)
    later = utcnow() + timedelta(hours=1)
    out = exposure.run_schedules(db, now=later)
    assert out == {"schedules": 1, "started": 1, "skipped": 0}
    scan = db.scalars(select(ExposureScan)).one()
    assert scan.trigger == "schedule" and scan.requested_by_id is None and scan.profile == "top100"
    sch = exposure.schedule_for(db, uuid.UUID(cid))
    assert abs((sch.next_run_at.replace(tzinfo=None) - later.replace(tzinfo=None)) - timedelta(days=7)) < timedelta(seconds=1)
    client.put(f"/api/shield/clients/{cid}/schedule", json={"frequency": "off"}, headers=h)
    assert exposure.run_schedules(db, now=later + timedelta(days=30))["schedules"] == 0
    assert client.put(f"/api/shield/clients/{cid}/schedule", json={"frequency": "hourly"}, headers=h).status_code == 422


def test_engineers_only_see_their_clients_scans(client, db, engineer, admin, no_dns):
    ha = auth_headers(client, admin.email)
    dep = public_deployment(client, db, ha)
    scan = client.post(f"/api/shield/clients/{dep['client_id']}/scans", json={"address": PUBLIC_IP}, headers=ha).json()
    h = auth_headers(client, engineer.email)
    assert client.get("/api/shield/scans", headers=h).json() == []
    assert client.get(f"/api/shield/scans/{scan['id']}", headers=h).status_code == 404
    assert client.post(f"/api/shield/clients/{dep['client_id']}/scans", json={"address": PUBLIC_IP}, headers=h).status_code == 404


# =========================================================================== 20D: the report normaliser

SECRET = "AKIAIOSFODNN7EXAMPLE-very-secret"


def write_reports(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "gitleaks.json").write_text(json.dumps([{"RuleID": "aws-access-token", "Description": "AWS key",
                                                       "File": "/src/app/settings.py", "StartLine": 12,
                                                       "Secret": SECRET, "Match": f"key = '{SECRET}'"}]))
    (folder / "semgrep.json").write_text(json.dumps({"results": [{
        "check_id": "python.lang.security.audit.eval-detected", "path": "/src/app/views.py", "start": {"line": 40},
        "extra": {"severity": "ERROR", "message": "Detected eval() on user input", "metadata": {"confidence": "HIGH"}}}]}))
    (folder / "trivy-fs.json").write_text(json.dumps({"Results": [{"Target": "/src/requirements.txt", "Vulnerabilities": [
        {"VulnerabilityID": "CVE-2024-0001", "PkgName": "requests", "InstalledVersion": "2.19.0", "FixedVersion": "2.31.0",
         "Severity": "CRITICAL", "Title": "Leak"}], "Secrets": [
        {"RuleID": "private-key", "Title": "Private key", "StartLine": 3, "Code": {"Lines": [SECRET]}, "Match": SECRET}]}]}))
    (folder / "hadolint.json").write_text(json.dumps([{"code": "DL3007", "level": "warning", "file": "/src/Dockerfile",
                                                       "line": 1, "message": "Using latest"}]))


def test_normaliser_never_copies_a_secret_and_ranks_findings(tmp_path):
    write_reports(tmp_path)
    out = codecheck.normaliser().normalise("code", str(tmp_path), strip="/src/")
    text = json.dumps(out)
    assert SECRET not in text and "settings.py" in text
    sevs = [f["severity"] for f in out["findings"]]
    assert sevs == sorted(sevs, key=lambda s: ["critical", "high", "medium", "low", "info"].index(s))
    secret = next(f for f in out["findings"] if f["tool"] == "gitleaks")
    assert secret == {**secret, "severity": "critical", "file": "app/settings.py", "line": 12, "category": "secret"}
    dep = next(f for f in out["findings"] if f.get("package") == "requests")
    assert dep["fixed"] == "2.31.0" and "Upgrade requests to 2.31.0" in dep["fix"]
    assert out["tools"] == {"gitleaks": "ok", "semgrep": "ok", "trivy_fs": "ok", "hadolint": "ok"}
    # The same report twice gives the same fingerprints (suppressions keep working across deploys).
    assert [f["fingerprint"] for f in out["findings"]] == [f["fingerprint"] for f in
                                                          codecheck.normaliser().normalise("code", str(tmp_path), strip="/src/")["findings"]]
    empty = codecheck.normaliser().normalise("image", str(tmp_path / "none"))
    assert empty["findings"] == [] and empty["tools"] == {"trivy_image": "not run", "syft": "not run"}


def test_normaliser_reads_zap_bandit_trivy_config_and_sbom(tmp_path):
    (tmp_path / "zap.json").write_text(json.dumps({"site": [{"@name": "https://shop.acme.example", "alerts": [
        {"pluginid": "10038", "alert": "CSP header not set", "riskcode": "2", "solution": "<p>Set a CSP</p>",
         "instances": [{"uri": "https://shop.acme.example/"}]}]}]}))
    (tmp_path / "bandit.json").write_text(json.dumps({"results": [{"test_id": "B602", "test_name": "subprocess_popen_with_shell",
        "issue_severity": "HIGH", "issue_confidence": "HIGH", "issue_text": "shell=True", "filename": "/tmp/x/src/api.py",
        "line_number": 9}]}))
    (tmp_path / "trivy-config.json").write_text(json.dumps({"Results": [{"Target": "main.tf", "Misconfigurations": [
        {"AVDID": "AVD-AWS-0107", "Title": "SSH open to the world", "Message": "0.0.0.0/0 on 22", "Severity": "CRITICAL",
         "Status": "FAIL", "Resolution": "Restrict the CIDR", "CauseMetadata": {"StartLine": 30}},
        {"AVDID": "AVD-AWS-0001", "Status": "PASS", "Severity": "LOW"}]}]}))
    (tmp_path / "sbom.json").write_text(json.dumps({"components": [{"name": "openssl", "version": "3.0.13", "type": "library",
                                                                    "purl": "pkg:deb/debian/openssl@3.0.13"}]}))
    n = codecheck.normaliser()
    assert n.normalise("dast", str(tmp_path))["findings"][0]["fix"] == "Set a CSP"
    assert n.normalise("frappe", str(tmp_path), strip="/tmp/x/src/")["findings"][0]["file"] == "api.py"
    iac = n.normalise("iac", str(tmp_path))["findings"]
    assert len(iac) == 1 and iac[0]["severity"] == "critical" and iac[0]["line"] == 30
    assert n.normalise("image", str(tmp_path))["sbom"][0]["purl"].startswith("pkg:deb/")


# =========================================================================== 20D: checks in the hosted-app deploy

CODE_RESULT = {"findings": [
    {"tool": "gitleaks", "category": "secret", "rule": "aws", "severity": "critical", "title": "Secret in code: AWS key",
     "file": "app/settings.py", "line": 12, "fix": "Rotate it", "fingerprint": "fp-secret-1"},
    {"tool": "trivy", "category": "dependency", "rule": "CVE-1", "severity": "high", "title": "CVE-1 in lodash",
     "file": "package-lock.json", "fingerprint": "fp-lodash-2"}], "tools": {"gitleaks": "ok", "semgrep": "ok"}}
IMAGE_RESULT = {"findings": [{"tool": "trivy", "category": "image", "rule": "CVE-2", "severity": "medium", "title": "CVE-2",
                              "fingerprint": "fp-image-3"}], "tools": {"trivy_image": "ok", "syft": "ok"},
                "sbom": [{"name": "openssl", "version": "3.0.13", "type": "library", "purl": "pkg:deb/debian/openssl@3.0.13"}]}


class CheckingRunner(FakeHostingRunner):
    """The hosting fake, plus the role's check results (as the real tasks report them)."""

    def __init__(self):
        super().__init__()
        self.code, self.image = CODE_RESULT, IMAGE_RESULT
        self.dast = {"findings": [{"tool": "zap", "severity": "medium", "title": "CSP header not set", "fingerprint": "fp-zap-1"}],
                     "tools": {"zap": "ok"}}

    def __call__(self, playbook, inventory, private_key, *, extravars, on_event, timeout, check=False, tags=None):
        host = next(iter(inventory["all"]["hosts"]))
        action = extravars["lp_app_action"]
        if action == "deploy" and extravars["lp_checks"]["enabled"]:
            on_event(ev("playbook_on_task_start", task="Checks - secrets in the code (gitleaks)", host=host))
            on_event(ev("runner_on_ok", task="Launchpad code checks", host=host, res={"msg": self.code}))
            on_event(ev("runner_on_ok", task="Launchpad image checks", host=host, res={"msg": self.image}))
        if action == "dast":
            on_event(ev("runner_on_ok", task="Launchpad dast checks", host=host, res={"msg": self.dast}))
        return super().__call__(playbook, inventory, private_key, extravars=extravars, on_event=on_event,
                                timeout=timeout, check=check, tags=tags)


@pytest.fixture
def crun(monkeypatch):
    from app.db import SessionLocal
    from app.workers import tasks

    fake = CheckingRunner()

    def enqueue(run_id):
        with SessionLocal() as s:
            hosting.execute(s, s.get(Run, run_id), runner=fake)
        return "hosting-task"

    monkeypatch.setattr(tasks, "enqueue_hosting", enqueue)
    return fake


def test_deploy_runs_checks_that_never_block_and_stores_them(client, db, engineer, crun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    r = client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    run = db.get(Run, uuid.UUID(r.json()["id"]))
    db.refresh(run)
    assert run.status == RunStatus.succeeded, run.error_summary  # a critical finding never blocks
    lp = crun.calls[-1]["extravars"]["lp_checks"]
    pinned = yaml.safe_load((ANSIBLE / "versions.yml").read_text())["shield"]["scanners"]
    assert lp["enabled"] is True and lp["images"]["gitleaks"] == pinned["gitleaks"] and "zap" not in lp["images"]
    assert run.result["checks"]["code"]["critical"] == 1 and run.result["checks"]["image"]["medium"] == 1
    assert run.result["commit_status"] == "no status token for this client"
    names = [s.name for s in sorted(run.steps, key=lambda s: s.position)]
    assert names[2].startswith("Code checks") and names[4].startswith("Image scan")
    assert next(s for s in run.steps if s.name.startswith("Code checks")).status.value == "succeeded"
    checks = {c.kind: c for c in db.scalars(select(CodeCheck))}
    assert set(checks) == {"code", "image"} and checks["code"].commit_sha == crun.commit
    assert checks["image"].sbom[0]["name"] == "openssl"

    listed = client.get("/api/shield/code-checks", params={"app_id": a["id"]}, headers=h).json()
    assert {c["kind"] for c in listed} == {"code", "image"}
    code = next(c for c in listed if c["kind"] == "code")
    detail = client.get(f"/api/shield/code-checks/{code['id']}", headers=h).json()
    assert detail["findings"][0]["file"] == "app/settings.py" and detail["findings"][0]["line"] == 12
    sbom = client.get(f"/api/shield/code-checks/{checks['image'].id}/sbom.json", headers=h)
    assert sbom.status_code == 200 and sbom.json()["bomFormat"] == "CycloneDX" and len(sbom.json()["components"]) == 1
    # Turned off per app: no checks run.
    body = client.get(f"/api/hosting/apps/{a['id']}", headers=h).json()
    assert body["code_checks"] is True and body["dast_enabled"] is False


def test_checks_can_be_turned_off_per_app(client, db, engineer, crun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    app = db.get(hosting.HostingApp, uuid.UUID(a["id"]))
    app.code_checks = False
    db.commit()
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    assert crun.calls[-1]["extravars"]["lp_checks"]["enabled"] is False
    assert db.scalars(select(CodeCheck)).all() == []


def test_suppressing_findings_needs_a_reason_and_admins_for_critical(client, db, engineer, admin, crun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    code = db.scalars(select(CodeCheck).where(CodeCheck.kind == "code")).one()
    url = f"/api/shield/code-checks/{code.id}/suppress"
    assert client.post(url, json={"fingerprint": "fp-lodash-2", "reason": "no"}, headers=h).status_code == 422
    assert client.post(url, json={"fingerprint": "nope", "reason": "Not used in production"}, headers=h).status_code == 422
    crit = client.post(url, json={"fingerprint": "fp-secret-1", "reason": "Test key, already rotated"}, headers=h)
    assert crit.status_code == 422 and "admin" in crit.json()["detail"]
    ok = client.post(url, json={"fingerprint": "fp-lodash-2", "reason": "Dev dependency only", "days": 30}, headers=h)
    assert ok.status_code == 201
    d = client.get(f"/api/shield/code-checks/{code.id}", headers=h).json()
    assert d["summary"]["high"] == 0 and d["summary"]["suppressed"] == 1
    assert next(f for f in d["findings"] if f["fingerprint"] == "fp-lodash-2")["suppression"]["reason"] == "Dev dependency only"
    ha = auth_headers(client, admin.email)
    assert client.post(url, json={"fingerprint": "fp-secret-1", "reason": "Test key, already rotated"}, headers=ha).status_code == 201
    # The next deploy's same findings stay suppressed (same fingerprints).
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    latest = client.get("/api/shield/code-checks", params={"kind": "code"}, headers=h).json()[0]
    assert latest["id"] != str(code.id) and latest["summary"]["critical"] == 0 and latest["summary"]["suppressed"] == 2
    sid = db.scalars(select(FindingSuppression).where(FindingSuppression.fingerprint == "fp-lodash-2")).one().id
    assert client.delete(f"/api/shield/suppressions/{sid}", headers=h).status_code == 204
    acts = _actions(db)
    assert acts.count("shield.finding_suppressed") == 2 and "shield.suppression_removed" in acts


def test_commit_status_goes_to_github_red_on_critical(client, db, engineer, crun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    cid = setup["client_id"]
    assert client.put(f"/api/shield/clients/{cid}/status-token", json={"token": "ghp_statusTOKEN123"}, headers=h).status_code == 204
    assert client.get(f"/api/shield/clients/{cid}/status-token", headers=h).json()["configured"] is True
    sent = []

    def handler(req):
        sent.append((str(req.url), req.headers.get("authorization"), json.loads(req.content)))
        return httpx.Response(201, json={})

    app = db.get(hosting.HostingApp, uuid.UUID(a["id"]))
    out = codecheck.post_commit_status(db, app, "abc123", {"critical": 1, "high": 2, "medium": 0},
                                       client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert out == "commit status failure sent (201)"
    url, auth, body = sent[0]
    assert url == "https://api.github.com/repos/acme/shop/statuses/abc123" and auth == "Bearer ghp_statusTOKEN123"
    assert body["state"] == "failure" and body["context"] == "launchpad/code-checks" and "never blocked" in body["description"]
    assert db.scalars(select(Secret).where(Secret.name == codecheck.STATUS_TOKEN_SECRET)).one().ciphertext != b"ghp_statusTOKEN123"


def test_dast_runs_after_non_production_deploys_and_production_needs_an_admin(client, db, engineer, admin, crun):
    h = auth_headers(client, engineer.email)
    setup, a = _ready_app(client, db, h)
    app = db.get(hosting.HostingApp, uuid.UUID(a["id"]))
    app.dast_enabled = True
    db.commit()
    client.post(f"/api/hosting/apps/{a['id']}/deploy", json={}, headers=h)
    dast = [c for c in crun.calls if c["extravars"]["lp_app_action"] == "dast"]
    assert len(dast) == 1 and dast[0]["extravars"]["lp_dast_url"] == "https://shop.acme.example"
    assert dast[0]["extravars"]["lp_checks"]["images"]["zap"].startswith("ghcr.io/zaproxy/")
    db.expire_all()
    check = db.scalars(select(CodeCheck).where(CodeCheck.kind == "dast")).one()
    assert check.findings[0]["title"] == "CSP header not set" and "shop.acme.example" in check.subject

    # Production: never automatic; engineers can't start it, an admin's request is the recorded approval.
    ha = auth_headers(client, admin.email)
    setup_p = make_setup(client, ha, stage_name="Production", code="beta")
    mark_prepared(db, setup_p["id"])
    p = client.post(f"/api/hosting/setups/{setup_p['id']}/apps", json=app_body(setup_p, domains=["shop.beta.example"]), headers=ha).json()
    prod = db.get(hosting.HostingApp, uuid.UUID(p["id"]))
    prod.dast_enabled, prod.active_slot = True, 0
    db.commit()
    assert client.post(f"/api/hosting/apps/{p['id']}/dast", headers=h).status_code in (403, 404)
    r = client.post(f"/api/hosting/apps/{p['id']}/dast", headers=ha)
    assert r.status_code == 202, r.text
    assert "shield.dast_approved" in _actions(db)


def test_custom_frappe_apps_are_checked_on_the_worker(client, db, engineer, _no_real_queue, monkeypatch, tmp_path):
    h = auth_headers(client, engineer.email)
    apps = [{"name": "erpnext"}, {"name": "acme_custom", "repo": "https://github.com/acme/acme_custom.git", "branch": "develop"}]
    dep = public_deployment(client, db, h, apps=apps)
    from app.workers import tasks

    monkeypatch.setattr(tasks, "enqueue_deploy", lambda run_id: "task")
    r = client.post(f"/api/deployments/{dep['id']}/plan", headers=h)
    assert r.status_code == 202, r.text
    queued = [q for q in _no_real_queue if isinstance(q, tuple) and len(q) == 6]
    assert queued == [(dep["client_id"], dep["id"], "acme_custom", "https://github.com/acme/acme_custom.git", "develop", r.json()["id"])]
    assert "shield.code_check_started" in _actions(db)

    # The worker side: shallow clone, three scanners, findings stored, the clone deleted.
    seen, dirs = [], []

    def runner(argv, cwd, env, timeout):
        seen.append(argv[:2])
        if argv[1] == "clone":
            src = Path(argv[-1])
            src.mkdir(parents=True)
            (src / "hooks.py").write_text("x = 1\n")
            dirs.append(src.parent)
            return 0, ""
        if argv[1] == "-C":
            return 0, "0123456789abcdef\n"
        out = next(a.split("=", 1)[1] for a in argv if a.startswith(("--report-path=", "--output=")) ) if argv[0] != "bandit" else argv[argv.index("-o") + 1]
        if argv[0] == "gitleaks":
            Path(out).write_text(json.dumps([{"RuleID": "generic-api-key", "File": str(dirs[0] / "src" / "hooks.py"), "StartLine": 1,
                                              "Secret": SECRET}]))
        else:
            Path(out).write_text("{}")
        return 0, ""

    check = codecheck.check_repo(db, client_id=uuid.UUID(dep["client_id"]), deployment_id=uuid.UUID(dep["id"]),
                                 app_name="acme_custom", repo="https://github.com/acme/acme_custom.git", branch="develop",
                                 runner=runner)
    assert [s[0] for s in seen] == ["git", "git", "gitleaks", "bandit", "trivy"]
    assert check.kind == "frappe_app" and check.commit_sha == "0123456789abcdef" and check.status == "done"
    assert check.findings[0]["file"] == "hooks.py" and SECRET not in json.dumps(check.findings)
    assert not dirs[0].exists()
    bad = codecheck.check_repo(db, client_id=uuid.UUID(dep["client_id"]), deployment_id=uuid.UUID(dep["id"]),
                               app_name="x", repo="git@github.com:acme/private.git", branch="main", runner=runner)
    assert bad.status == "error" and "deploy key" in bad.error
    worse = codecheck.check_repo(db, client_id=uuid.UUID(dep["client_id"]), deployment_id=uuid.UUID(dep["id"]),
                                 app_name="x", repo="https://github.com/acme/x.git", branch="--upload-pack=evil", runner=runner)
    assert worse.status == "error" and "Branch" in worse.error


def test_generated_terraform_is_checked_before_plan(db, engineer, tmp_path):
    from types import SimpleNamespace

    c = Client(name="Tf Corp", code="tf")
    db.add(c)
    db.commit()

    def runner(argv, cwd, env, timeout):
        out = next(a.split("=", 1)[1] for a in argv if a.startswith("--output="))
        Path(out).write_text(json.dumps({"Results": [{"Target": str(tmp_path / "main.tf"), "Misconfigurations": [
            {"AVDID": "AVD-AWS-0107", "Title": "SSH open", "Severity": "HIGH", "Status": "FAIL"}]}]}))
        return 0, ""

    stack = SimpleNamespace(id=uuid.uuid4(), client_id=c.id, name="acme-tier1")
    check = codecheck.check_terraform(db, SimpleNamespace(id=None), stack, tmp_path, runner=runner)
    assert check.kind == "iac" and check.findings[0]["file"] == "main.tf" and check.subject == "Terraform: acme-tier1"


# =========================================================================== 20C: overview, scores and reports


def test_overview_scores_and_customer_report_without_ips(client, db, engineer, no_dns, crun):
    h = auth_headers(client, engineer.email)
    dep = public_deployment(client, db, h)
    cid = dep["client_id"]
    scan = client.post(f"/api/shield/clients/{cid}/scans", json={"address": PUBLIC_IP}, headers=h).json()
    exposure.execute(db, db.get(ExposureScan, uuid.UUID(scan["id"])), runner=nmap())

    ov = client.get("/api/shield/overview", headers=h).json()
    row = next(c for c in ov["clients"] if c["client_id"] == cid)
    assert row["exposure"] is not None and row["exposure"] < 50 and row["critical"] == 2 and ov["score"] == row["score"]
    assert ov["findings"][0]["severity"] == "critical" and ov["findings"][0]["source"] == "exposure"
    assert ov["findings"][0]["fix_tags"] and ov["findings"][0]["link"] == f"/shield/exposure/{scan['id']}"

    internal = client.get(f"/api/shield/clients/{cid}/report.md", headers=h)
    customer = client.get(f"/api/shield/clients/{cid}/report.md", params={"customer": "true"}, headers=h)
    assert internal.status_code == customer.status_code == 200
    assert PUBLIC_IP in internal.text and PUBLIC_IP not in customer.text and "Server 1" in customer.text
    assert "MariaDB/MySQL reachable from the internet" in customer.text
    assert client.get(f"/api/shield/clients/{cid}/report.pdf", headers=h).content[:4] == b"%PDF"
    assert _actions(db).count("report.downloaded") == 3

    # Daily score history for the trend, and the monthly customer report section.
    assert shield.snapshot_scores(db, today=date(2026, 11, 26)) >= 1
    assert shield.snapshot_scores(db, today=date(2026, 11, 26)) >= 1  # idempotent per day
    assert len(db.scalars(select(ShieldScore).where(ShieldScore.client_id == uuid.UUID(cid))).all()) == 1
    month = shield.monthly_section(db, db.get(Client, uuid.UUID(cid)), utcnow() - timedelta(days=30), utcnow() + timedelta(days=1))
    assert month["exposure_scans_month"] == 1 and month["score"] == row["score"]
    from app.services import monthly_report

    r = monthly_report.build(db, db.get(Client, uuid.UUID(cid)), utcnow())
    assert r["shield"]["score"] == row["score"]
    assert "Shield: security overview" in [s["title"] for s in monthly_report.sections(r)]


def test_sign_in_activity_admins_see_everyone_engineers_themselves(client, db, engineer, admin):
    auth_headers(client, engineer.email)
    client.post("/api/auth/login", json={"email": engineer.email, "password": "wrong-password"})
    ha = auth_headers(client, admin.email)
    he = auth_headers(client, engineer.email)
    all_ = client.get("/api/shield/sign-ins", headers=ha).json()
    mine = client.get("/api/shield/sign-ins", headers=he).json()
    assert {r["email"] for r in all_["sign_ins"]} == {engineer.email, admin.email}
    assert {r["email"] for r in mine["sign_ins"]} == {engineer.email}
    assert any(p["action"] == "auth.login_failed" for p in all_["problems"])


def test_options_list_the_pinned_scanners(client, engineer):
    h = auth_headers(client, engineer.email)
    o = client.get("/api/shield/options", headers=h).json()
    assert set(o["frequencies"]) == {"off", "daily", "weekly", "monthly"} and set(o["profiles"]) == {"top100", "top1000", "full"}
    assert o["scanners"]["trivy"].startswith("aquasec/trivy:")


# =========================================================================== pinned tools and Ansible files


def test_worker_scanners_match_the_pinned_images():
    shield_cfg = yaml.safe_load((ANSIBLE / "versions.yml").read_text())["shield"]
    dockerfile = (ROOT / "backend" / "Dockerfile").read_text()
    args = dict(re.findall(r"^ARG (\w+_IMAGE)=(\S+)$", dockerfile, re.M))
    assert args["TRIVY_IMAGE"] == shield_cfg["scanners"]["trivy"]
    assert args["GITLEAKS_IMAGE"] == shield_cfg["scanners"]["gitleaks"]
    assert shield_cfg["scanners"]["trivy"].endswith(":" + shield_cfg["worker"]["trivy"])
    assert shield_cfg["scanners"]["gitleaks"].endswith(":v" + shield_cfg["worker"]["gitleaks"])
    reqs = (ROOT / "backend" / "requirements.txt").read_text()
    assert f"bandit=={shield_cfg['worker']['bandit']}" in reqs and "maxminddb" in reqs
    assert "nmap" in dockerfile and " git" in dockerfile
    for image in shield_cfg["scanners"].values():
        assert ":" in image and not image.endswith((":latest", ":stable"))  # pinned, never floating


def test_check_tasks_never_fail_a_deploy():
    for name in ("checks.yml", "image_checks.yml", "dast.yml"):
        tasks = yaml.safe_load((ANSIBLE / "roles" / "hosting_app" / "tasks" / name).read_text())
        for t in tasks:
            if "ansible.builtin.command" in t:
                assert t.get("failed_when") is False, (name, t["name"])
    deploy = yaml.safe_load((ANSIBLE / "roles" / "hosting_app" / "tasks" / "deploy.yml").read_text())
    names = [t["name"] for t in deploy]
    assert names.index("Checks - code checks before the build") < names.index("Build")
    assert names.index("Image checks - scan the new image and record its SBOM") > names.index("Build")
    server = yaml.safe_load((ANSIBLE / "roles" / "hosting_server" / "tasks" / "main.yml").read_text())
    pull = next(t for t in server if t["name"] == "Shield - scanner images (pinned)")
    assert pull["failed_when"] is False and "zap" in pull["loop"]


def test_normaliser_cli_runs_with_the_standard_library_only(tmp_path):
    import subprocess
    import sys

    write_reports(tmp_path)
    script = ANSIBLE / "roles" / "hosting_app" / "files" / "lp_code_checks.py"
    imports = set(re.findall(r"^import (\w+)", script.read_text(), re.M))
    assert imports <= {"hashlib", "json", "os", "sys"}
    out = subprocess.run([sys.executable, "-I", str(script), "code", str(tmp_path), "--strip", "/src/"],
                         capture_output=True, text=True, check=True)
    assert SECRET not in out.stdout and json.loads(out.stdout)["total"] == 5
