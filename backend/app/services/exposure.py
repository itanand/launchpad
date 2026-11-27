"""External exposure scans (Phase 20B, D30/D32).

nmap runs on the Launchpad worker against one public IP at a time, with a fixed argument list built here (never
free-form arguments): TCP connect scan, light service/version detection and the `ssl-cert` script only (no
intrusive or brute-force scripts), rate-limited. The scope guard allows only

- public IPs of servers registered under the client, or
- addresses an admin added to the client's scan scope with a recorded authorisation.

Anything else (arbitrary internet hosts, private, loopback or reserved addresses) is refused and audited. Findings
compare the open ports with what the server's role should expose; where Phase 19's hardening role has a matching
tagged fix, the finding names it so the UI can offer "Fix" (plan -> approval -> execute).
"""

import ipaddress
import subprocess
import uuid
import xml.etree.ElementTree as ET  # noqa: S405 - parses our own nmap's output
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.models import Client, Deployment, ExposureScan, ScanSchedule, ScanTarget, Server, User
from app.models.base import utcnow
from app.services import audit, geoip, netlookup
from app.services.audit import AuditAction

PROFILES = {
    "top100": {"label": "Top 100 ports (about a minute)", "args": ["--top-ports", "100"]},
    "top1000": {"label": "Top 1000 ports (a few minutes)", "args": ["--top-ports", "1000"]},
    "full": {"label": "All 65535 ports (up to an hour)", "args": ["-p-"]},
}
FREQUENCIES = {"off": None, "daily": timedelta(days=1), "weekly": timedelta(days=7), "monthly": timedelta(days=30)}
TIMEOUT = 3600

# Ports that must never be reachable from the internet, and why.
CRITICAL = {
    3306: "MariaDB/MySQL", 5432: "PostgreSQL", 6379: "Redis", 11000: "Redis (Frappe cache)",
    12000: "Redis (Frappe queue)", 13000: "Redis (Frappe socket.io)", 27017: "MongoDB", 9200: "Elasticsearch",
    11211: "Memcached", 2375: "Docker API (no TLS)", 2376: "Docker API", 2049: "NFS", 5984: "CouchDB",
    8086: "InfluxDB", 9042: "Cassandra", 2379: "etcd", 10250: "Kubernetes kubelet",
}
HIGH = {
    8000: "Frappe/gunicorn directly (bypasses nginx)", 9000: "Frappe socket.io directly", 6787: "Frappe file watcher",
    21: "FTP (unencrypted)", 23: "Telnet (unencrypted)", 3389: "Remote Desktop", 5900: "VNC", 445: "SMB",
    139: "NetBIOS", 111: "rpcbind", 161: "SNMP", 25: "SMTP relay", 8080: "HTTP alternative (often an admin panel)",
    9090: "Prometheus/Cockpit", 9100: "node_exporter", 19999: "Netdata", 3000: "Development server",
    5000: "Development server", 15672: "RabbitMQ management", 8888: "Jupyter", 9001: "Supervisor web UI",
}
DB_PORTS = {3306, 6379, 11000, 12000, 13000, 5432}


class ScopeError(Exception):
    pass


class ExposureError(Exception):
    pass


# --------------------------------------------------------------------------- scope


def _server_ips(db: Session, client_id) -> dict[str, Server]:
    servers = db.scalars(select(Server).join(Deployment).where(Deployment.client_id == client_id, Server.public_ip.is_not(None))
                         .options(selectinload(Server.deployment).selectinload(Deployment.servers))).all()
    return {s.public_ip.strip(): s for s in servers if s.public_ip}


def targets_of(db: Session, client: Client) -> list[dict]:
    """Every address a client's scans may cover: registered servers' public IPs, then the admin-recorded scope."""
    out = [{"address": ip, "ip": ip, "server_id": str(s.id), "label": f"{s.hostname} ({s.deployment.site_name})",
            "kind": "server", "expected_ports": sorted(expected_ports(s))}
           for ip, s in sorted(_server_ips(db, client.id).items())]
    for t in db.scalars(select(ScanTarget).where(ScanTarget.client_id == client.id).order_by(ScanTarget.address)):
        out.append({"address": t.address, "ip": None, "target_id": str(t.id), "label": t.label or t.address,
                    "kind": "scope", "expected_ports": t.expected_ports or [], "reference": t.reference,
                    "authorised_at": t.authorised_at.isoformat() if t.authorised_at else None})
    return out


def check_scope(db: Session, client: Client, address: str) -> tuple[str, Server | None, ScanTarget | None]:
    """The IP to scan for `address`, and the server or scope entry that allows it. Raises ScopeError otherwise."""
    try:
        kind, value = netlookup.parse_query(address)
    except ValueError as exc:
        raise ScopeError(str(exc)) from None
    ips = [value] if kind == "ip" else netlookup.resolve(value)
    if not ips:
        raise ScopeError(f"{value} doesn't resolve")
    ip = ips[0]
    if not geoip.is_public(ip):
        raise ScopeError(f"{ip} isn't a public address. External scans only run against public IPs")
    servers = _server_ips(db, client.id)
    if ip in servers:
        return ip, servers[ip], None
    scope = db.scalars(select(ScanTarget).where(ScanTarget.client_id == client.id, ScanTarget.address.in_([value, ip]))).first()
    if scope is not None:
        return ip, None, scope
    raise ScopeError(f"{value} isn't in {client.name}'s scan scope. Only the client's registered servers, or addresses "
                     "an admin added to its scan scope with a recorded authorisation, can be scanned")


def add_target(db: Session, client: Client, user: User, address: str, label: str | None, reference: str,
               expected: list[int] | None, request=None) -> ScanTarget:
    kind, value = netlookup.parse_query(address)
    if kind == "ip" and not geoip.is_public(value):
        raise ScopeError("Only public IP addresses can be added to the scan scope")
    if len((reference or "").strip()) < 5:
        raise ScopeError("Record the authorisation: who allowed the scan and where (ticket, contract or email)")
    if db.scalar(select(ScanTarget).where(ScanTarget.client_id == client.id, ScanTarget.address == value)):
        raise ScopeError(f"{value} is already in the scan scope")
    ports = sorted({int(p) for p in (expected if expected is not None else [22, 80, 443]) if 0 < int(p) < 65536})
    t = ScanTarget(client_id=client.id, address=value, label=(label or "").strip() or None, expected_ports=ports,
                   authorised_by_id=user.id, authorised_at=utcnow(), reference=reference.strip()[:500])
    db.add(t)
    db.flush()
    audit.record(db, AuditAction.SHIELD_SCOPE_ADDED, actor=user, target_type="client", target_id=str(client.id),
                 details={"address": value, "reference": t.reference, "expected_ports": ports}, request=request)
    return t


# --------------------------------------------------------------------------- expected ports and findings


def expected_ports(server: Server) -> set[int]:
    """What a server should expose to the internet, from its roles and the deployment's tier."""
    roles = set(server.roles or [])
    ports = {int(server.ssh_port or 22)}
    dep = server.deployment
    others = set().union(*[set(s.roles or []) for s in dep.servers]) if dep and dep.servers else roles
    if roles & {"web", "hosting"} or ("app" in roles and "web" not in others):
        ports |= {80, 443}
    return ports


def _tls_note(p: dict) -> list[dict]:
    tls = p.get("tls") or {}
    out = []
    days = tls.get("days_left")
    if days is not None and days < 0:
        out.append(("high", f"Certificate on port {p['port']} expired", "Renew it (certbot renew) and check the renewal timer."))
    elif days is not None and days <= 14:
        out.append(("medium", f"Certificate on port {p['port']} expires in {days} days", "Renew it before it expires (certbot renew)."))
    if tls.get("self_signed"):
        out.append(("medium", f"Self-signed certificate on port {p['port']}",
                    "Browsers won't trust it. Use a Let's Encrypt certificate (turn on SSL for the deployment)."))
    return [{"severity": s, "title": t, "fix": f} for s, t, f in out]


def findings_for(ports: list[dict], server: Server | None, target: ScanTarget | None) -> list[dict]:
    expected = expected_ports(server) if server is not None else set(target.expected_ports or []) if target else {22, 80, 443}
    managed = server is not None and (server.deployment.kind or "install") != "hosting"
    dep_id = str(server.deployment_id) if server is not None else None
    out = []
    for p in ports:
        if p.get("state") != "open":
            continue
        port, svc = int(p["port"]), p.get("service") or "unknown"
        what = " ".join(x for x in (p.get("product"), p.get("version")) if x) or svc
        if port in CRITICAL:
            fix_tags = (["firewall", "redis"] if port in (6379, 11000, 12000, 13000) else
                        ["firewall", "mariadb"] if port == 3306 else ["firewall"])
            out.append({"id": f"port:{port}", "port": port, "severity": "critical",
                        "title": f"{CRITICAL[port]} reachable from the internet on port {port}",
                        "detail": f"Detected: {what}. Anyone can try to log in or exploit it directly.",
                        "fix": "Close the port in the firewall (ufw default deny) and bind the service to 127.0.0.1 or the "
                               "private IP; allow only the app servers that need it.",
                        "fix_tags": fix_tags if managed else [], "deployment_id": dep_id})
        elif port in expected:
            continue
        elif port in HIGH:
            out.append({"id": f"port:{port}", "port": port, "severity": "high",
                        "title": f"{HIGH[port]} open on port {port}", "detail": f"Detected: {what}. Not expected for this server.",
                        "fix": "Close it in the firewall, or put it behind nginx/Caddy with authentication if it must be reachable.",
                        "fix_tags": ["firewall"] if managed else [], "deployment_id": dep_id})
        else:
            out.append({"id": f"port:{port}", "port": port, "severity": "medium",
                        "title": f"Unexpected open port {port} ({svc})", "detail": f"Detected: {what}. Expected: "
                        + ", ".join(str(x) for x in sorted(expected)) + ".",
                        "fix": "Find what listens there (ss -ltnp), stop it or close the port in the firewall.",
                        "fix_tags": ["firewall"] if managed else [], "deployment_id": dep_id})
    for p in ports:
        if p.get("state") == "open":
            for n in _tls_note(p):
                out.append({"id": f"tls:{p['port']}:{n['title'][:20]}", "port": int(p["port"]), "detail": "", "fix_tags": [],
                            "deployment_id": dep_id, **n})
    if expected and 443 in expected and not any(p.get("state") == "open" and int(p["port"]) == 443 for p in ports):
        out.append({"id": "missing:443", "port": 443, "severity": "low", "title": "HTTPS (443) isn't answering",
                    "detail": "The server should serve the site over HTTPS.", "fix": "Check nginx/Caddy and the firewall.",
                    "fix_tags": [], "deployment_id": dep_id})
    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    return sorted(out, key=lambda f: (rank[f["severity"]], f["port"]))


def summarize(findings: list[dict], ports: list[dict]) -> dict:
    by = {s: sum(1 for f in findings if f["severity"] == s) for s in ("critical", "high", "medium", "low")}
    penalty = by["critical"] * 30 + by["high"] * 15 + by["medium"] * 5 + by["low"]
    return {"open_ports": sorted(int(p["port"]) for p in ports if p.get("state") == "open"), **by,
            "score": max(0, 100 - penalty)}


# --------------------------------------------------------------------------- nmap


def nmap_argv(ip: str, profile: str) -> list[str]:
    ipaddress.ip_address(ip)  # never anything but one address
    if profile not in PROFILES:
        raise ExposureError(f"Unknown scan profile {profile}")
    six = ["-6"] if ":" in ip else []
    return [get_settings().nmap_binary, *six, "-Pn", "-sT", "-sV", "--version-light", "--script", "ssl-cert",
            "-T3", "--max-rate", "200", "--max-retries", "2", "--host-timeout", "50m", "--open", "-oX", "-",
            *PROFILES[profile]["args"], ip]


def run_nmap(argv: list[str]) -> str:
    """Run nmap and return its XML. Replaced in tests."""
    res = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT, check=False)  # noqa: S603
    if res.returncode != 0 or "<nmaprun" not in res.stdout:
        raise ExposureError(f"nmap failed (exit {res.returncode}): {(res.stderr or res.stdout)[-500:]}")
    return res.stdout


def _cert_days(not_after: str | None, now: datetime) -> int | None:
    try:
        end = datetime.fromisoformat((not_after or "")[:19])
    except ValueError:
        return None
    return (end - now.replace(tzinfo=None)).days


def parse_xml(xml: str, now: datetime | None = None) -> tuple[str | None, list[dict]]:
    now = now or utcnow()
    root = ET.fromstring(xml)  # noqa: S314
    version = f"nmap {root.get('version')}" if root.get("version") else None
    ports = []
    for p in root.iter("port"):
        state = (p.find("state").get("state") if p.find("state") is not None else "unknown")
        svc = p.find("service")
        entry = {"port": int(p.get("portid")), "protocol": p.get("protocol", "tcp"), "state": state,
                 "service": svc.get("name") if svc is not None else None,
                 "product": svc.get("product") if svc is not None else None,
                 "version": svc.get("version") if svc is not None else None,
                 "tunnel": svc.get("tunnel") if svc is not None else None}
        script = next((s for s in p.iter("script") if s.get("id") == "ssl-cert"), None)
        if script is not None:
            def tab(key):
                return next((t for t in script.iter("table") if t.get("key") == key), None)

            def elem(table, key):
                if table is None:
                    return None
                e = next((e for e in table.iter("elem") if e.get("key") == key), None)
                return e.text if e is not None else None

            subj, issuer, validity = tab("subject"), tab("issuer"), tab("validity")
            not_after = elem(validity, "notAfter")
            cn, icn = elem(subj, "commonName"), elem(issuer, "commonName")
            entry["tls"] = {"subject": cn, "issuer": icn, "not_after": not_after, "days_left": _cert_days(not_after, now),
                            "self_signed": bool(cn and icn and cn == icn and elem(subj, "organizationName") == elem(issuer, "organizationName"))}
        ports.append(entry)
    return version, sorted(ports, key=lambda x: x["port"])


# --------------------------------------------------------------------------- scans


def start(db: Session, client: Client, address: str, profile: str, user: User | None, *, trigger: str = "user",
          request=None) -> ExposureScan:
    if profile not in PROFILES:
        raise ExposureError("Pick a scan profile: top100, top1000 or full")
    try:
        ip, server, target = check_scope(db, client, address)
    except ScopeError as exc:
        audit.record(db, AuditAction.SHIELD_SCAN_REFUSED, actor=user, target_type="client", target_id=str(client.id),
                     details={"address": address[:255], "reason": str(exc)[:300]}, request=request)
        db.commit()
        raise
    hour_ago = utcnow() - timedelta(hours=1)
    recent = db.scalar(select(func.count()).select_from(ExposureScan).where(
        ExposureScan.client_id == client.id, ExposureScan.created_at >= hour_ago,
        ExposureScan.trigger == "user")) or 0
    if trigger == "user" and recent >= get_settings().shield_scans_per_hour:
        raise ExposureError(f"At most {get_settings().shield_scans_per_hour} scans per client per hour. Try again later")
    if db.scalar(select(ExposureScan.id).where(ExposureScan.ip == ip, ExposureScan.status.in_(("queued", "running")))):
        raise ExposureError(f"A scan of {ip} is already running")
    scan = ExposureScan(client_id=client.id, server_id=server.id if server else None, target_id=target.id if target else None,
                        address=address.strip()[:255], ip=ip, profile=profile, status="queued", trigger=trigger,
                        requested_by_id=user.id if user else None, ports=[], findings=[], changes={}, summary={})
    db.add(scan)
    db.flush()
    audit.record(db, AuditAction.SHIELD_SCAN_STARTED, actor=user, actor_email=None if user else "schedule",
                 target_type="exposure_scan", target_id=str(scan.id),
                 details={"client": client.name, "address": scan.address, "ip": ip, "profile": profile, "trigger": trigger,
                          "allowed_by": "registered server" if server else f"scan scope ({target.reference})"},
                 request=request)
    return scan


def enqueue(db: Session, scan: ExposureScan) -> None:
    from app.workers import tasks  # noqa: PLC0415

    try:
        tasks.enqueue_exposure_scan(scan.id)
    except Exception as exc:  # noqa: BLE001
        scan.status, scan.error, scan.finished_at = "failed", "The job queue isn't reachable", utcnow()
        db.commit()
        raise ExposureError("The job queue isn't reachable. Try again in a minute") from exc


def previous(db: Session, scan: ExposureScan) -> ExposureScan | None:
    return db.scalars(select(ExposureScan).where(
        ExposureScan.client_id == scan.client_id, ExposureScan.ip == scan.ip, ExposureScan.status == "succeeded",
        ExposureScan.id != scan.id, ExposureScan.created_at <= scan.created_at)
        .order_by(ExposureScan.created_at.desc())).first()


def execute(db: Session, scan: ExposureScan, runner: Callable[[list[str]], str] = run_nmap) -> ExposureScan:
    client = db.get(Client, scan.client_id)
    try:
        # Check the scope again at run time: a server or scope entry may have been removed since it was queued. Use
        # what was asked for (a hostname in the scope matches by name), and scan the address it resolves to now.
        ip, server, target = check_scope(db, client, scan.address)
        scan.ip, scan.status, scan.started_at = ip, "running", utcnow()
        db.commit()
        version, ports = parse_xml(runner(nmap_argv(ip, scan.profile)))
        scan.scanner, scan.ports = version, ports
        scan.findings = findings_for(ports, server, target)
        scan.summary = summarize(scan.findings, ports)
        prev = previous(db, scan)
        if prev is not None:
            was = {int(p["port"]) for p in prev.ports if p.get("state") == "open"}
            now_ = set(scan.summary["open_ports"])
            scan.changes = {"previous_scan_id": str(prev.id), "previous_at": prev.finished_at.isoformat() if prev.finished_at else None,
                            "opened": sorted(now_ - was), "closed": sorted(was - now_)}
        scan.status = "succeeded"
    except ScopeError as exc:
        scan.status, scan.error = "failed", f"Refused: {exc}"[:2000]
    except Exception as exc:  # noqa: BLE001 - every failure ends the scan cleanly
        scan.status, scan.error = "failed", str(exc)[:2000] or exc.__class__.__name__
    finally:
        scan.finished_at = utcnow()
        db.commit()
    return scan


def latest_per_ip(db: Session, client_id=None) -> list[ExposureScan]:
    q = select(ExposureScan).where(ExposureScan.status == "succeeded").order_by(ExposureScan.created_at.desc())
    if client_id:
        q = q.where(ExposureScan.client_id == client_id)
    seen, out = set(), []
    for s in db.scalars(q.limit(2000)):
        key = (s.client_id, s.ip)
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


def scan_out(s: ExposureScan, detail: bool = False) -> dict:
    out = {"id": str(s.id), "client_id": str(s.client_id), "server_id": str(s.server_id) if s.server_id else None,
           "address": s.address, "ip": s.ip, "profile": s.profile, "status": s.status, "trigger": s.trigger,
           "created_at": s.created_at.isoformat(), "started_at": s.started_at.isoformat() if s.started_at else None,
           "finished_at": s.finished_at.isoformat() if s.finished_at else None, "summary": s.summary or {},
           "changes": s.changes or {}, "error": s.error, "scanner": s.scanner}
    if detail:
        out.update(ports=s.ports or [], findings=s.findings or [])
    return out


# --------------------------------------------------------------------------- schedules


def schedule_for(db: Session, client_id) -> ScanSchedule | None:
    return db.scalar(select(ScanSchedule).where(ScanSchedule.client_id == client_id))


def set_schedule(db: Session, client: Client, user: User, frequency: str, profile: str, request=None) -> ScanSchedule:
    if frequency not in FREQUENCIES:
        raise ExposureError("Frequency must be off, daily, weekly or monthly")
    if profile not in PROFILES:
        raise ExposureError("Pick a scan profile: top100, top1000 or full")
    sch = schedule_for(db, client.id) or ScanSchedule(client_id=client.id)
    sch.frequency, sch.profile, sch.updated_by_id = frequency, profile, user.id
    step = FREQUENCIES[frequency]
    sch.next_run_at = (utcnow() + timedelta(minutes=5)) if step else None
    db.add(sch)
    db.flush()
    audit.record(db, AuditAction.SHIELD_SCHEDULE_UPDATED, actor=user, target_type="client", target_id=str(client.id),
                 details={"frequency": frequency, "profile": profile}, request=request)
    return sch


def run_schedules(db: Session, now: datetime | None = None, enqueue_scans: bool = True) -> dict:
    """Hourly: start the scans of every schedule that is due (registered servers and the scan scope)."""
    now = now or utcnow()
    started = refused = 0
    due = db.scalars(select(ScanSchedule).where(ScanSchedule.frequency != "off", ScanSchedule.next_run_at <= now)).all()
    for sch in due:
        client = db.get(Client, sch.client_id)
        for t in targets_of(db, client):
            try:
                scan = start(db, client, t["address"], sch.profile, None, trigger="schedule")
                db.commit()
                if enqueue_scans:
                    enqueue(db, scan)
                started += 1
            except (ScopeError, ExposureError):
                db.rollback()
                refused += 1
        sch.last_run_at = now
        sch.next_run_at = now + FREQUENCIES[sch.frequency]
        db.commit()
    return {"schedules": len(due), "started": started, "skipped": refused}


def new_scan_id(value) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
