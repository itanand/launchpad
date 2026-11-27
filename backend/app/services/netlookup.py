"""IP and hostname lookup (Phase 20B): DNS both ways, local GeoIP/ASN, cloud provider, and whether the address belongs
to a server registered in Launchpad. Passive: nothing is sent to the address itself."""

import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import Server, ScanTarget
from app.services import geoip

DNS_TIMEOUT = 4.0
HOSTNAME = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$")

# ASN organisation (DB-IP) -> provider. Order matters: the first match wins.
PROVIDERS = [
    (re.compile(r"amazon|aws", re.I), "aws", "Amazon Web Services"),
    (re.compile(r"microsoft|azure", re.I), "azure", "Microsoft Azure"),
    (re.compile(r"google", re.I), "gcp", "Google Cloud"),
    (re.compile(r"digitalocean", re.I), "digitalocean", "DigitalOcean"),
    (re.compile(r"hetzner", re.I), "hetzner", "Hetzner"),
    (re.compile(r"contabo", re.I), "contabo", "Contabo"),
    (re.compile(r"\bovh", re.I), "ovh", "OVHcloud"),
    (re.compile(r"linode|akamai", re.I), "akamai", "Akamai / Linode"),
    (re.compile(r"oracle", re.I), "oracle", "Oracle Cloud"),
    (re.compile(r"alibaba|aliyun", re.I), "alibaba", "Alibaba Cloud"),
    (re.compile(r"vultr|choopa|constant company", re.I), "vultr", "Vultr"),
    (re.compile(r"cloudflare", re.I), "cloudflare", "Cloudflare"),
    (re.compile(r"scaleway|online s\.a\.s", re.I), "scaleway", "Scaleway"),
]

_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="lp-dns")


class LookupError_(ValueError):
    pass


def _timed(fn, *args):
    try:
        return _pool.submit(fn, *args).result(timeout=DNS_TIMEOUT)
    except (FutureTimeout, OSError, UnicodeError):
        return None


def reverse_dns(ip: str) -> str | None:
    res = _timed(socket.gethostbyaddr, ip)
    return res[0] if res else None


def resolve(host: str) -> list[str]:
    """A and AAAA records of a hostname, IPv4 first."""
    res = _timed(socket.getaddrinfo, host, None, 0, socket.SOCK_STREAM)
    ips = []
    for fam, *_rest, addr in res or []:
        ip = addr[0]
        if ip not in ips:
            ips.append(ip)
    return sorted(ips, key=lambda x: (":" in x, x))


def provider(org: str | None) -> dict | None:
    for rx, key, label in PROVIDERS:
        if org and rx.search(org):
            return {"key": key, "label": label}
    return None


def parse_query(q: str) -> tuple[str, str]:
    """('ip', normalised) or ('host', lowercased). Raises for anything else (URLs, ranges, junk)."""
    q = (q or "").strip()
    try:
        return "ip", str(ipaddress.ip_address(q))
    except ValueError:
        pass
    if HOSTNAME.match(q) and "." in q:
        return "host", q.rstrip(".").lower()
    raise LookupError_("Enter one IP address (e.g. 203.0.113.10) or a hostname (e.g. erp.example.com)")


def registered(db: Session, ip: str, host: str | None = None) -> list[dict]:
    """Servers in Launchpad with this IP (or hostname), as far as the user may see them (per-client scope)."""
    conds = [Server.public_ip == ip, Server.private_ip == ip]
    if host:
        conds.append(Server.hostname == host)
    rows = db.scalars(select(Server).where(or_(*conds)).options(selectinload(Server.deployment))).all()
    out = []
    for s in rows:
        d = s.deployment
        out.append({"server_id": str(s.id), "hostname": s.hostname, "roles": list(s.roles or []),
                    "deployment_id": str(d.id), "site_name": d.site_name, "client_id": str(d.client_id),
                    "environment": s.environment.value, "match": "public_ip" if s.public_ip == ip else
                    "private_ip" if s.private_ip == ip else "hostname"})
    return out


def in_scope_targets(db: Session, ip: str, host: str | None = None) -> list[dict]:
    addrs = [ip] + ([host] if host else [])
    return [{"target_id": str(t.id), "client_id": str(t.client_id), "address": t.address, "label": t.label}
            for t in db.scalars(select(ScanTarget).where(ScanTarget.address.in_(addrs)))]


def describe_ip(db: Session, ip: str, host: str | None = None) -> dict:
    geo = geoip.lookup(ip) or {}
    return {"ip": ip, "version": ipaddress.ip_address(ip).version, "public": geoip.is_public(ip),
            "reverse_dns": reverse_dns(ip), "geo": geo, "place": geoip.place(geo), "asn": geo.get("asn"),
            "org": geo.get("org"), "provider": provider(geo.get("org")), "servers": registered(db, ip, host),
            "scan_scope": in_scope_targets(db, ip, host)}


def lookup(db: Session, q: str) -> dict:
    kind, value = parse_query(q)
    if kind == "ip":
        return {"query": value, "kind": "ip", "addresses": [describe_ip(db, value)], "attribution": geoip.ATTRIBUTION}
    ips = resolve(value)
    return {"query": value, "kind": "hostname", "resolves": bool(ips),
            "addresses": [describe_ip(db, ip, value) for ip in ips[:8]], "attribution": geoip.ATTRIBUTION}
