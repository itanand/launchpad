"""Security scan (Phase 19A, docs/decisions.md D27). Read-only: changes nothing on the servers.

1. `security_scan.yml` runs `lp_security_facts.py` on every server and reports facts (SSH settings,
   firewall, listening ports, pending updates, accounts, Frappe settings, installed Python packages).
2. Optional online lookups from Launchpad: OSV.dev for known vulnerabilities in the bench's Python
   packages, and GitHub tags for the latest Frappe/ERPNext patch release. Only package names and
   versions are sent; nothing about the client. Off with SECURITY_ONLINE_CHECKS=false.
3. From Launchpad, the site is checked the way a visitor reaches it: HTTPS redirect, TLS versions,
   HSTS and other headers, certificate, private files not reachable.

Every check has a severity, a category and the fix that Phase 19B's hardening role will apply. The score
weighs passed checks by severity; skipped checks don't count.
"""

import ipaddress
import json
import re
import socket
import ssl
import time
from collections.abc import Callable
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Deployment, Environment, Run, RunKind, RunStatus, RunStep, RunStepStatus, User
from app.models.base import utcnow
from app.services import ansible_run, audit, deploy, existing, preflight, secrets, ssh_keys
from app.services.audit import AuditAction
from app.services.masking import Masker

REPORT_TASK = "Launchpad security report"
PASS, FAIL, WARN, SKIP = "pass", "fail", "warn", "skip"
SEVERITY_WEIGHT = {"critical": 10, "high": 6, "medium": 3, "low": 1}
CERT_WARN_DAYS = 14
HSTS_MIN_SECONDS = 180 * 86400
APT_STALE_DAYS = 7
MAX_SESSION_HOURS = 24

CATEGORIES = {
    "access": "SSH and accounts",
    "network": "Firewall and open ports",
    "updates": "Updates and patches",
    "services": "Services",
    "files": "File permissions",
    "frappe": "Frappe settings",
    "vulnerabilities": "Known vulnerabilities",
    "site": "Website (HTTPS)",
}

# id -> label, category, severity, fix (what Phase 19B's hardening role does), fix_tag (its Ansible tag).
CATALOG: dict[str, dict] = {
    "reach": {"label": "Server reachable", "category": "access", "severity": None, "fix": "", "fix_tag": None},
    "ssh_password_auth": {"label": "SSH password login off", "category": "access", "severity": "critical",
                          "fix": "Set PasswordAuthentication no and KbdInteractiveAuthentication no in sshd; keys only.",
                          "fix_tag": "ssh"},
    "ssh_root_login": {"label": "Root login over SSH off", "category": "access", "severity": "high",
                       "fix": "Set PermitRootLogin no; log in as the admin user and use sudo.", "fix_tag": "ssh"},
    "ssh_empty_passwords": {"label": "Empty SSH passwords refused", "category": "access", "severity": "critical",
                            "fix": "Set PermitEmptyPasswords no.", "fix_tag": "ssh"},
    "ssh_max_auth_tries": {"label": "SSH login attempts limited", "category": "access", "severity": "low",
                           "fix": "Set MaxAuthTries 4.", "fix_tag": "ssh"},
    "ssh_x11": {"label": "SSH X11 forwarding off", "category": "access", "severity": "low",
                "fix": "Set X11Forwarding no.", "fix_tag": "ssh"},
    "uid0": {"label": "Only root has UID 0", "category": "access", "severity": "critical",
             "fix": "Remove or renumber the extra UID 0 accounts after checking who created them.", "fix_tag": None},
    "empty_passwords": {"label": "No accounts without a password", "category": "access", "severity": "critical",
                        "fix": "Lock the accounts (passwd -l) or set a password.", "fix_tag": "accounts"},
    "sudo_nopasswd": {"label": "Passwordless sudo limited", "category": "access", "severity": "medium",
                      "fix": "Keep NOPASSWD: ALL only for the admin user Launchpad connects as; limit others to the commands they need.",
                      "fix_tag": None},
    "firewall": {"label": "Firewall on, deny by default", "category": "network", "severity": "critical",
                 "fix": "Enable ufw with default deny incoming, allowing SSH and the ports this server's role needs.",
                 "fix_tag": "firewall"},
    "db_exposure": {"label": "Database and Redis not public", "category": "network", "severity": "critical",
                    "fix": "Bind MariaDB and Redis to 127.0.0.1 or the private IP, and allow their ports only from the app servers.",
                    "fix_tag": "firewall"},
    "exposed_ports": {"label": "No unexpected public ports", "category": "network", "severity": "high",
                      "fix": "Close the port in ufw, or bind the service to 127.0.0.1.", "fix_tag": "firewall"},
    "redis_auth": {"label": "Redis protected", "category": "network", "severity": "high",
                   "fix": "Bind Redis to 127.0.0.1, or set requirepass when other servers must reach it.", "fix_tag": "redis"},
    "mariadb_users": {"label": "No anonymous or remote root MariaDB users", "category": "network", "severity": "high",
                      "fix": "Drop anonymous users and root@'%' (what mysql_secure_installation does).", "fix_tag": "mariadb"},
    "fail2ban": {"label": "fail2ban running", "category": "services", "severity": "medium",
                 "fix": "Install and start fail2ban with the sshd jail.", "fix_tag": "fail2ban"},
    "time_sync": {"label": "Clock synchronised", "category": "services", "severity": "low",
                  "fix": "Enable systemd-timesyncd (timedatectl set-ntp true).", "fix_tag": "time"},
    "auto_updates": {"label": "Automatic updates set per policy", "category": "updates", "severity": "medium",
                     "fix": "Production: automatic updates and reboots off; patch through approved runs in a downtime window. "
                            "Other servers: unattended security upgrades on, no automatic reboot.",
                     "fix_tag": "auto_updates"},
    "security_updates": {"label": "Security updates installed", "category": "updates", "severity": "high",
                         "fix": "Run a patch run (plan, approval, backup, apply, verify). Production: inside a downtime window.",
                         "fix_tag": None},
    "reboot_required": {"label": "No reboot pending", "category": "updates", "severity": "medium",
                        "fix": "Reboot in the next downtime window so the patched kernel/libraries are in use.", "fix_tag": None},
    "frappe_patch": {"label": "Frappe/ERPNext on the latest patch release", "category": "updates", "severity": "medium",
                     "fix": "Update to the latest patch release of the same major version (Phase 16 update flow, backup first).",
                     "fix_tag": None},
    "site_config_perms": {"label": "site_config.json not readable by others", "category": "files", "severity": "high",
                          "fix": "chmod 600 site_config.json (it holds the database password).", "fix_tag": "files"},
    "private_files_perms": {"label": "Private files not readable by others", "category": "files", "severity": "medium",
                            "fix": "chmod o-rwx on the site's private folder.", "fix_tag": "files"},
    "developer_mode": {"label": "Developer mode off", "category": "frappe", "severity": "high",
                       "fix": "Set developer_mode to 0 in site_config.json / common_site_config.json and restart the bench.",
                       "fix_tag": "frappe_dev"},
    "allow_tests": {"label": "Tests not allowed", "category": "frappe", "severity": "medium",
                    "fix": "Remove allow_tests from site_config.json.", "fix_tag": "frappe_dev"},
    "two_factor": {"label": "Two-factor login on", "category": "frappe", "severity": "medium",
                   "fix": "System Settings: enable Two Factor Authentication (at least for System Managers).", "fix_tag": "frappe_2fa"},
    "login_lockout": {"label": "Login attempts limited", "category": "frappe", "severity": "medium",
                      "fix": "System Settings: Allow Consecutive Login Attempts 5, lock for 300 seconds.", "fix_tag": "frappe_login"},
    "password_policy": {"label": "Password policy on", "category": "frappe", "severity": "medium",
                        "fix": "System Settings: enable Password Policy with a minimum score of 2 or more.", "fix_tag": "frappe_login"},
    "session_expiry": {"label": "Sessions expire within a day", "category": "frappe", "severity": "low",
                       "fix": "System Settings: Session Expiry 12:00 (hours:minutes) or less.", "fix_tag": "frappe_login"},
    "signup": {"label": "Public signup off", "category": "frappe", "severity": "low",
               "fix": "Website Settings: Disable Signup (unless the site needs self-registration).", "fix_tag": "frappe_signup"},
    "backup_encryption": {"label": "Backups encrypted", "category": "frappe", "severity": "low",
                          "fix": "System Settings: Encrypt Backups, and keep the encryption key with the credentials.",
                          "fix_tag": "frappe_backup_encryption"},
    "python_deps": {"label": "No known vulnerable Python packages", "category": "vulnerabilities", "severity": "high",
                    "fix": "Update the listed packages (usually by updating the app that pins them).", "fix_tag": None},
    "https_enabled": {"label": "Site served over HTTPS", "category": "site", "severity": "critical",
                      "fix": "Turn on SSL for the deployment (Let's Encrypt).", "fix_tag": None},
    "http_redirect": {"label": "HTTP redirects to HTTPS", "category": "site", "severity": "high",
                      "fix": "Redirect port 80 to https:// in nginx.", "fix_tag": None},
    "tls_versions": {"label": "Old TLS versions refused", "category": "site", "severity": "high",
                     "fix": "ssl_protocols TLSv1.2 TLSv1.3 in nginx.", "fix_tag": "nginx"},
    "certificate": {"label": "SSL certificate valid", "category": "site", "severity": "high",
                    "fix": "Renew with certbot and check the renewal timer.", "fix_tag": None},
    "hsts": {"label": "HSTS header", "category": "site", "severity": "medium",
             "fix": "add_header Strict-Transport-Security \"max-age=31536000\" always;", "fix_tag": "nginx"},
    "security_headers": {"label": "Security headers", "category": "site", "severity": "low",
                         "fix": "Add X-Frame-Options SAMEORIGIN, X-Content-Type-Options nosniff and Referrer-Policy "
                                "strict-origin-when-cross-origin in nginx.", "fix_tag": "nginx"},
    "server_tokens": {"label": "Web server version hidden", "category": "site", "severity": "low",
                      "fix": "server_tokens off; in nginx.", "fix_tag": "nginx"},
    "private_files_public": {"label": "Private files not listed publicly", "category": "site", "severity": "critical",
                             "fix": "Make sure nginx sends /private/ to Frappe (which checks permissions) and never lists folders.",
                             "fix_tag": "nginx"},
}

DB_PROCESSES = ("mariadbd", "mysqld", "redis-server")
DB_PORTS = {3306, 6379, 11000, 12000, 13000}
UFW_PROFILES = {"openssh": {22}, "nginx full": {80, 443}, "nginx http": {80}, "nginx https": {443}}


class QueueUnavailable(Exception):
    pass


def check(cid: str, status: str, detail: str) -> dict:
    meta = CATALOG[cid]
    return {"id": cid, "label": meta["label"], "status": status, "detail": detail, "category": meta["category"],
            "severity": meta["severity"], "fix": meta["fix"] if status in (FAIL, WARN) else "", "fix_tag": meta["fix_tag"]}


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _facts(report: dict) -> dict:
    raw = report.get("facts")
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(str(raw or ""))
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def is_production(dep: Deployment, server=None) -> bool:
    if server is not None and server.environment == Environment.production:
        return True
    return deploy.requires_admin(dep)


# --------------------------------------------------------------------------- network helpers


def _is_loopback(addr: str) -> bool:
    if addr in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False


def _is_wildcard(addr: str) -> bool:
    return addr in ("", "*", "0.0.0.0", "::")


def _is_public_bind(addr: str) -> bool:
    if _is_wildcard(addr):
        return True
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_private or ip.is_link_local)


def _rule_ports(to: str) -> set[int]:
    """ufw 'To' column: '22/tcp', '80,443/tcp', '3000:3010/tcp', 'Nginx Full', '10.0.0.5 3306/tcp'."""
    to = to.strip()
    profile = UFW_PROFILES.get(to.lower())
    if profile:
        return set(profile)
    ports: set[int] = set()
    spec = to.split()[-1].split("/")[0]
    for part in spec.split(","):
        if ":" in part:
            lo, hi = part.split(":", 1)
            if lo.isdigit() and hi.isdigit() and int(hi) - int(lo) < 10000:
                ports.update(range(int(lo), int(hi) + 1))
        elif part.isdigit():
            ports.add(int(part))
    return ports


def firewall_protects(sysf: dict) -> bool:
    ufw = sysf.get("ufw") or {}
    if ufw.get("active"):
        return ufw.get("default_incoming") in ("deny", "reject")
    return str(sysf.get("iptables_input_policy", "")).upper() == "DROP"


def allowed_from_anywhere(sysf: dict, port: int) -> bool:
    for rule in (sysf.get("ufw") or {}).get("allow", []):
        if "anywhere" in str(rule.get("from", "")).lower() and port in _rule_ports(str(rule.get("to", ""))):
            return True
    return False


def exposed(sysf: dict, port: int) -> bool:
    """A publicly bound port is reachable unless the firewall drops it by default and no rule opens it to everyone."""
    return not firewall_protects(sysf) or allowed_from_anywhere(sysf, port)


def expected_public_ports(server) -> set[int]:
    ports = {server.ssh_port or 22}
    if "web" in server.roles:
        ports |= {80, 443}
    return ports


# --------------------------------------------------------------------------- server rules


def ssh_checks(sysf: dict) -> list[dict]:
    sshd = sysf.get("sshd") or {}
    ids = ("ssh_password_auth", "ssh_root_login", "ssh_empty_passwords", "ssh_max_auth_tries", "ssh_x11")
    if not sshd:
        return [check(i, SKIP, "Couldn't read the effective sshd settings (sshd -T needs sudo).") for i in ids]
    out = []
    pw, kbd = sshd.get("passwordauthentication", "yes"), sshd.get("kbdinteractiveauthentication", "no")
    if pw == "no" and kbd in ("no", ""):
        out.append(check("ssh_password_auth", PASS, "Only key login is accepted"))
    else:
        which = "PasswordAuthentication yes" if pw != "no" else "KbdInteractiveAuthentication yes"
        out.append(check("ssh_password_auth", FAIL, f"{which}: passwords can be guessed from the internet."))
    root = sshd.get("permitrootlogin", "")
    if root == "no":
        out.append(check("ssh_root_login", PASS, "PermitRootLogin no"))
    elif root in ("prohibit-password", "without-password", "forced-commands-only"):
        out.append(check("ssh_root_login", WARN, f"PermitRootLogin {root}: root can still log in with a key."))
    else:
        out.append(check("ssh_root_login", FAIL, f"PermitRootLogin {root or 'yes'}: root can log in over SSH."))
    empty = sshd.get("permitemptypasswords", "no")
    out.append(check("ssh_empty_passwords", PASS if empty == "no" else FAIL, f"PermitEmptyPasswords {empty}"))
    tries = _int(sshd.get("maxauthtries"), 6)
    out.append(check("ssh_max_auth_tries", PASS if tries <= 4 else WARN, f"MaxAuthTries {tries}"))
    x11 = sshd.get("x11forwarding", "no")
    out.append(check("ssh_x11", PASS if x11 == "no" else WARN, f"X11Forwarding {x11}"))
    return out


def account_checks(sysf: dict, server, bench_user: str = "frappe") -> list[dict]:
    out = []
    extra = [u for u in sysf.get("uid0", []) if u != "root"]
    out.append(check("uid0", FAIL, "Also UID 0: " + ", ".join(extra)) if extra else check("uid0", PASS, "Only root"))
    if not sysf.get("shadow_readable"):
        out.append(check("empty_passwords", SKIP, "Couldn't read /etc/shadow (needs sudo)."))
    elif sysf.get("empty_passwords"):
        out.append(check("empty_passwords", FAIL, "No password set: " + ", ".join(sysf["empty_passwords"][:10])))
    else:
        out.append(check("empty_passwords", PASS, "Every account has a password or is locked"))
    # The bench user has passwordless sudo by design (D11): bench setup and restarts need it.
    allowed = {server.ssh_user, "root", bench_user}
    broad = sorted({r["who"] for r in sysf.get("sudo_nopasswd", []) if r.get("all") and r.get("who") not in allowed})
    if broad:
        out.append(check("sudo_nopasswd", WARN, "Can run any command as root without a password: " + ", ".join(broad)))
    else:
        out.append(check("sudo_nopasswd", PASS, f"Only {server.ssh_user} (Launchpad's login) and {bench_user} (bench, D11) have it"))
    return out


def network_checks(sysf: dict, server) -> list[dict]:
    out = []
    ufw = sysf.get("ufw") or {}
    if ufw.get("active") and ufw.get("default_incoming") in ("deny", "reject"):
        out.append(check("firewall", PASS, f"ufw active, default {ufw['default_incoming']} incoming, {len(ufw.get('allow', []))} allow rules"))
    elif ufw.get("active"):
        out.append(check("firewall", FAIL, f"ufw is on but lets everything in (default {ufw.get('default_incoming') or 'allow'} incoming)."))
    elif str(sysf.get("iptables_input_policy", "")).upper() == "DROP":
        out.append(check("firewall", WARN, "ufw is off; iptables drops incoming traffic by default. Launchpad manages ufw."))
    else:
        out.append(check("firewall", FAIL, "No firewall: every listening port is reachable."))

    listening = sysf.get("listening") or []
    db_items = [e for e in listening if e.get("process") in DB_PROCESSES or e.get("port") in DB_PORTS]
    db_open, db_guarded = [], []
    for e in db_items:
        if _is_public_bind(str(e.get("addr", ""))):
            (db_open if exposed(sysf, int(e["port"])) else db_guarded).append(e)
    def fmt(items):  # noqa: E306
        return ", ".join(f"{e.get('process') or 'port'} {e['port']}" for e in items)
    if db_open:
        out.append(check("db_exposure", FAIL, f"Reachable from the internet: {fmt(db_open)}."))
    elif db_guarded:
        out.append(check("db_exposure", WARN, f"Listening on all interfaces, only the firewall keeps it private: {fmt(db_guarded)}."))
    elif db_items:
        out.append(check("db_exposure", PASS, "Bound to loopback or the private network: " + fmt(db_items)))
    else:
        out.append(check("db_exposure", PASS, "No database or Redis listening on this server"))

    expected = expected_public_ports(server)
    others = sorted({int(e["port"]) for e in listening if _is_public_bind(str(e.get("addr", "")))
                     and int(e["port"]) not in expected and e not in db_items})
    open_ports = [p for p in others if exposed(sysf, p)]
    names = {int(e["port"]): e.get("process") or "" for e in listening}
    if open_ports:
        out.append(check("exposed_ports", FAIL, "Open to the internet: " + ", ".join(f"{p} ({names.get(p) or '?'})" for p in open_ports)
                         + f". Expected only {', '.join(str(p) for p in sorted(expected))}."))
    else:
        note = f"; firewall blocks {', '.join(str(p) for p in others)}" if others else ""
        out.append(check("exposed_ports", PASS, f"Public: {', '.join(str(p) for p in sorted(expected))}{note}"))

    redis = [e for e in listening if e.get("process") == "redis-server" or e.get("port") in (6379, 11000, 12000, 13000)]
    conf = sysf.get("redis_conf") or {}
    if not redis:
        out.append(check("redis_auth", SKIP, "No Redis on this server"))
    elif all(_is_loopback(str(e.get("addr", ""))) for e in redis):
        out.append(check("redis_auth", PASS, "Redis listens on 127.0.0.1 only"))
    elif conf.get("requirepass"):
        out.append(check("redis_auth", PASS, "Redis is reachable on the network and needs a password"))
    else:
        out.append(check("redis_auth", FAIL, "Redis is reachable on the network without a password."))

    users = sysf.get("mariadb_users") or {}
    if not any(e.get("process") in ("mariadbd", "mysqld") or e.get("port") == 3306 for e in listening):
        out.append(check("mariadb_users", SKIP, "No MariaDB on this server"))
    elif not users.get("checked"):
        out.append(check("mariadb_users", SKIP, "Couldn't query MariaDB as root through the local socket."))
    elif users.get("risky"):
        out.append(check("mariadb_users", FAIL, "Risky users: " + ", ".join(users["risky"])))
    else:
        out.append(check("mariadb_users", PASS, "No anonymous users; root only from localhost"))
    return out


def service_checks(sysf: dict) -> list[dict]:
    services = sysf.get("services") or {}
    state = services.get("fail2ban", "unknown")
    out = [check("fail2ban", PASS if state == "active" else FAIL, f"fail2ban is {state}")]
    out.append(check("time_sync", PASS if sysf.get("ntp_synchronized") else WARN,
                     "NTP synchronised" if sysf.get("ntp_synchronized") else "The clock isn't NTP-synchronised; logs and TOTP codes drift."))
    return out


def update_checks(sysf: dict, production: bool, auto_updates: str = "on") -> list[dict]:
    out = []
    periodic = sysf.get("apt_periodic") or {}
    enabled = bool(sysf.get("unattended_installed")) and periodic.get("APT::Periodic::Unattended-Upgrade", "") not in ("", "0")
    reboot = str(periodic.get("Unattended-Upgrade::Automatic-Reboot", "")).lower() == "true"
    if production:
        if reboot:
            out.append(check("auto_updates", FAIL, "Production reboots automatically after updates. D27: reboots only in a scheduled downtime window."))
        elif enabled:
            out.append(check("auto_updates", WARN, "Production installs updates unattended. D27: production updates go through approval."))
        else:
            out.append(check("auto_updates", PASS, "Production: automatic updates off; patched through approved runs"))
    elif enabled:
        out.append(check("auto_updates", WARN if reboot else PASS,
                         "Unattended security upgrades on" + (", with automatic reboot" if reboot else ", no automatic reboot")))
    elif auto_updates == "off":
        out.append(check("auto_updates", PASS, "Off, as this client's setting asks (SECURITY_AUTO_UPDATES=off)"))
    else:
        out.append(check("auto_updates", WARN, "Unattended security upgrades are off on a non-production server."))

    up = sysf.get("upgradable") or {}
    sec, total = _int(up.get("security")), _int(up.get("total"))
    age = sysf.get("apt_lists_age_days")
    stale = f" The package lists are {age:.0f} days old, so there may be more." if isinstance(age, (int, float)) and age > APT_STALE_DAYS else ""
    if sec:
        names = [p["name"] for p in up.get("packages", []) if p.get("security")][:8]
        more = f" and {sec - len(names)} more" if sec > len(names) else ""
        out.append(check("security_updates", FAIL, f"{sec} security update(s) pending ({total} updates in all): "
                         + ", ".join(names) + more + "." + stale))
    else:
        out.append(check("security_updates", WARN if stale else PASS,
                         (f"No security updates pending ({total} other updates)." if total else "Up to date.") + stale))
    if sysf.get("reboot_required"):
        pkgs = ", ".join(sysf.get("reboot_packages", [])[:6])
        out.append(check("reboot_required", WARN, "A reboot is needed to finish updates" + (f" ({pkgs})" if pkgs else "") + "."))
    else:
        out.append(check("reboot_required", PASS, "No reboot pending"))
    return out


def _perm_check(cid: str, facts: dict, what: str) -> dict:
    if not facts or not facts.get("exists"):
        return check(cid, SKIP, f"{what} not found")
    if facts.get("other_read") and facts.get("reachable"):
        return check(cid, FAIL, f"{what} is {facts.get('mode')} and every user on the server can read it.")
    reason = "not world-readable" if not facts.get("other_read") else "its parent folder blocks other users"
    return check(cid, PASS, f"{what} is {facts.get('mode')} ({reason})")


def frappe_checks(bench: dict, production: bool) -> list[dict]:
    out = [
        _perm_check("site_config_perms", bench.get("site_config") or {}, "site_config.json"),
        _perm_check("private_files_perms", bench.get("private_dir") or {}, "The private files folder"),
    ]
    if bench.get("developer_mode"):
        out.append(check("developer_mode", FAIL if production else WARN, "developer_mode is on" + (" on production." if production else ".")))
    else:
        out.append(check("developer_mode", PASS, "Off"))
    if bench.get("allow_tests"):
        out.append(check("allow_tests", FAIL if production else WARN, "allow_tests is on: tests can run against the live database."))
    else:
        out.append(check("allow_tests", PASS, "Off"))

    settings = bench.get("settings") or {}
    ids = ("two_factor", "login_lockout", "password_policy", "session_expiry", "signup", "backup_encryption")
    if not settings.get("checked"):
        return out + [check(i, SKIP, f"Couldn't read System Settings: {settings.get('error') or 'not checked'}.") for i in ids]
    v = settings.get("values") or {}
    on = lambda k: str(v.get(k, "0")).strip() == "1"  # noqa: E731
    out.append(check("two_factor", PASS if on("enable_two_factor_auth") else WARN,
                     "Enabled" if on("enable_two_factor_auth") else "Off: a stolen password is enough to log in."))
    tries = _int(v.get("allow_consecutive_login_attempts"))
    if 0 < tries <= 10:
        out.append(check("login_lockout", PASS, f"Locked after {tries} failed attempts"))
    else:
        out.append(check("login_lockout", WARN, "No lockout after failed logins." if tries <= 0 else f"{tries} attempts allowed before lockout."))
    score = _int(v.get("minimum_password_score"))
    if on("enable_password_policy") and score >= 2:
        out.append(check("password_policy", PASS, f"On, minimum score {score}"))
    else:
        out.append(check("password_policy", WARN, "Off" if not on("enable_password_policy") else f"On, but minimum score is {score}"))
    expiry = str(v.get("session_expiry") or "").strip()
    m = re.fullmatch(r"(\d+):(\d{2})", expiry)
    if m and int(m.group(1)) + int(m.group(2)) / 60 <= MAX_SESSION_HOURS:
        out.append(check("session_expiry", PASS, f"Sessions expire after {expiry} (hours:minutes)"))
    else:
        out.append(check("session_expiry", WARN, f"Sessions last {expiry} (hours:minutes)." if m else "Not set: Frappe's long default applies."))
    signup_off = on("disable_signup")
    out.append(check("signup", PASS if signup_off else WARN, "Disabled" if signup_off else "Anyone can create a website user account."))
    out.append(check("backup_encryption", PASS if on("encrypt_backup") else WARN,
                     "On" if on("encrypt_backup") else "Backups are stored unencrypted."))
    return out


def evaluate_server(server, report: dict | None, unreachable: str | None, dep: Deployment, auto_updates: str = "on") -> list[dict]:
    if unreachable is not None or report is None:
        msg = preflight._ssh_hint(unreachable or "", server) if unreachable is not None else "No facts were reported."  # noqa: SLF001
        return [check("reach", FAIL, msg)]
    facts = _facts(report)
    if not facts:
        return [check("reach", FAIL, "The security facts couldn't be collected: " + str(report.get("facts_error") or "no output")[-300:])]
    sysf = facts.get("system") or {}
    root = bool(facts.get("is_root"))
    out = [check("reach", PASS if root else WARN, f"Connected to {preflight.ssh_address(server)}" if root
                 else f"Connected, but {server.ssh_user} has no passwordless sudo: some checks are skipped.")]
    production = is_production(dep, server)
    bench_user = getattr(dep, "bench_user", None) or "frappe"
    out += ssh_checks(sysf) + account_checks(sysf, server, bench_user) + network_checks(sysf, server) + service_checks(sysf)
    out += update_checks(sysf, production, auto_updates)
    bench = facts.get("bench") or {}
    if bench.get("found"):
        out += frappe_checks(bench, production)
    return out


# --------------------------------------------------------------------------- online lookups (cached)

_CACHE: dict[tuple, tuple[float, Any]] = {}
CACHE_SECONDS = 6 * 3600


def _parse_version(v: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(v).strip())
    return tuple(int(x) for x in m.groups()) if m else None


def latest_patch(repo: str, major: int, client: httpx.Client) -> str | None:
    """Newest vMAJOR.x.y tag of frappe/<repo> on GitHub. Cached for 6 hours; None if unknown."""
    key = ("tags", repo, major)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    best = None
    try:
        for page in (1, 2, 3):
            r = client.get(f"https://api.github.com/repos/frappe/{repo}/tags", params={"per_page": 100, "page": page},
                           headers={"Accept": "application/vnd.github+json", "User-Agent": "launchpad-security-scan"})
            if r.status_code != 200:
                return None
            tags = r.json()
            for t in tags:
                pv = _parse_version(t.get("name", ""))
                if pv and pv[0] == major and (best is None or pv > best):
                    best = pv
            if best or len(tags) < 100:
                break
    except (httpx.HTTPError, ValueError):
        return None
    value = ".".join(map(str, best)) if best else None
    _CACHE[key] = (time.time(), value)
    return value


def osv_vulnerabilities(packages: list[dict], client: httpx.Client) -> dict[str, list[str]] | None:
    """{"name==version": [vuln ids]} for PyPI packages with known vulnerabilities. None if OSV is unreachable."""
    pkgs = sorted({(p["name"], p["version"]) for p in packages if p.get("name") and p.get("version")})[:1000]
    if not pkgs:
        return {}
    key = ("osv", tuple(pkgs))
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    try:
        r = client.post("https://api.osv.dev/v1/querybatch",
                        json={"queries": [{"package": {"name": n, "ecosystem": "PyPI"}, "version": v} for n, v in pkgs]})
        if r.status_code != 200:
            return None
        results = r.json().get("results", [])
    except (httpx.HTTPError, ValueError):
        return None
    found = {f"{n}=={v}": [x["id"] for x in (res or {}).get("vulns", [])]
             for (n, v), res in zip(pkgs, results, strict=False) if (res or {}).get("vulns")}
    _CACHE[key] = (time.time(), found)
    return found


def version_check(versions: dict, latest: dict[str, str | None]) -> dict:
    behind, current, unknown = [], [], []
    for app in ("frappe", "erpnext", "hrms"):
        have = _parse_version(versions.get(app, ""))
        if not versions.get(app):
            continue
        want = latest.get(app)
        if not have or not want:
            unknown.append(f"{app} {versions[app]}")
        elif have < _parse_version(want):
            behind.append(f"{app} {versions[app]} (latest v{have[0]}: {want})")
        else:
            current.append(f"{app} {versions[app]}")
    if behind:
        return check("frappe_patch", WARN, "Behind: " + "; ".join(behind) + ". Patch releases carry security fixes.")
    if current:
        return check("frappe_patch", PASS, "Latest patch release: " + ", ".join(current))
    return check("frappe_patch", SKIP, "Couldn't compare versions" + (f": {', '.join(unknown)}" if unknown else ""))


def deps_check(packages: list[dict], vulns: dict[str, list[str]] | None) -> dict:
    if vulns is None:
        return check("python_deps", SKIP, "OSV.dev couldn't be reached; known-vulnerability lookup skipped.")
    if not packages:
        return check("python_deps", SKIP, "Couldn't list the bench's Python packages.")
    if vulns:
        items = sorted(vulns.items())
        shown = "; ".join(f"{k} ({', '.join(v[:3])}{'…' if len(v) > 3 else ''})" for k, v in items[:8])
        more = f" and {len(items) - 8} more" if len(items) > 8 else ""
        return check("python_deps", FAIL, f"{len(items)} package(s) with known vulnerabilities: {shown}{more}.")
    return check("python_deps", PASS, f"{len(packages)} packages checked against OSV.dev; none have known vulnerabilities")


# --------------------------------------------------------------------------- site rules (from Launchpad)


def tls_old_accepted(host: str, port: int = 443, timeout: float = 10) -> bool | None:
    """True if the server completes a TLS 1.0/1.1 handshake, False if it refuses, None if this can't be tested here."""
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        ctx.maximum_version = ssl.TLSVersion.TLSv1_1
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    except (ValueError, ssl.SSLError, AttributeError):
        return None
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock, ctx.wrap_socket(sock, server_hostname=host):
            return True
    except ssl.SSLError:
        return False
    except OSError:
        return None


def site_checks(
    dep: Deployment,
    client: httpx.Client,
    cert_days: Callable[[str], float],
    tls_probe: Callable[[str], bool | None] = tls_old_accepted,
) -> list[dict]:
    site = dep.site_name
    out: list[dict] = []
    if not dep.ssl_enabled:
        out.append(check("https_enabled", FAIL, f"http://{site} has no SSL: logins and data travel unencrypted."))
        base = f"http://{site}"
    else:
        out.append(check("https_enabled", PASS, f"https://{site}"))
        base = f"https://{site}"
        try:
            r = client.get(f"http://{site}/", follow_redirects=False)
            loc = r.headers.get("location", "")
            if r.status_code in (301, 302, 307, 308) and loc.startswith("https://"):
                out.append(check("http_redirect", PASS, f"HTTP {r.status_code} → {loc[:80]}"))
            else:
                out.append(check("http_redirect", FAIL, f"http://{site}/ answered HTTP {r.status_code} without redirecting to HTTPS."))
        except httpx.HTTPError as exc:
            out.append(check("http_redirect", SKIP, f"Port 80 didn't answer ({exc.__class__.__name__})."))
        accepted = tls_probe(site)
        if accepted is None:
            out.append(check("tls_versions", SKIP, "Couldn't test TLS 1.0/1.1 from Launchpad."))
        else:
            out.append(check("tls_versions", FAIL if accepted else PASS,
                             "TLS 1.0/1.1 accepted." if accepted else "TLS 1.0 and 1.1 refused"))
        try:
            days = cert_days(site)
            status = PASS if days > CERT_WARN_DAYS else WARN if days > 0 else FAIL
            out.append(check("certificate", status, f"Valid for {days:.0f} more days" if days > 0 else "Expired"))
        except Exception as exc:  # noqa: BLE001 — any TLS failure is a failed check
            out.append(check("certificate", FAIL, f"TLS check failed: {str(exc)[:200]}"))

    try:
        r = client.get(f"{base}/login", follow_redirects=True)
    except httpx.HTTPError as exc:
        out += [check(c, SKIP, f"The site didn't load ({exc.__class__.__name__}).")
                for c in ("hsts", "security_headers", "server_tokens", "private_files_public")]
        return out
    h = {k.lower(): v for k, v in r.headers.items()}
    if dep.ssl_enabled:
        hsts = h.get("strict-transport-security", "")
        m = re.search(r"max-age=(\d+)", hsts)
        if m and int(m.group(1)) >= HSTS_MIN_SECONDS:
            out.append(check("hsts", PASS, hsts))
        elif m:
            out.append(check("hsts", WARN, f"max-age is {int(m.group(1)) // 86400} days; 180 or more is recommended."))
        else:
            out.append(check("hsts", FAIL, "No Strict-Transport-Security header."))
    missing = []
    if "x-frame-options" not in h and "frame-ancestors" not in h.get("content-security-policy", ""):
        missing.append("X-Frame-Options")
    if h.get("x-content-type-options", "").lower() != "nosniff":
        missing.append("X-Content-Type-Options")
    if "referrer-policy" not in h:
        missing.append("Referrer-Policy")
    out.append(check("security_headers", WARN if missing else PASS, "Missing: " + ", ".join(missing) if missing else "All present"))
    server_hdr = h.get("server", "")
    if re.search(r"/\d", server_hdr):
        out.append(check("server_tokens", WARN, f"Server: {server_hdr} reveals the version."))
    else:
        out.append(check("server_tokens", PASS, f"Server: {server_hdr or '(not sent)'}"))

    listed = []
    for path in ("/private/files/", "/private/backups/"):
        try:
            pr = client.get(f"{base}{path}", follow_redirects=False)
            if pr.status_code == 200 and ("Index of" in pr.text or ".sql" in pr.text):
                listed.append(path)
        except httpx.HTTPError:
            continue
    out.append(check("private_files_public", FAIL if listed else PASS,
                     "Publicly listed: " + ", ".join(listed) if listed else "/private/files/ and /private/backups/ aren't listed"))
    return out


# --------------------------------------------------------------------------- scoring


def summarize(groups: list[dict]) -> dict:
    counts = {PASS: 0, FAIL: 0, WARN: 0, SKIP: 0}
    earned = total = 0.0
    failed_by_severity = {s: 0 for s in SEVERITY_WEIGHT}
    for g in groups:
        for c in g["checks"]:
            counts[c["status"]] += 1
            w = SEVERITY_WEIGHT.get(c.get("severity") or "", 0)
            if not w or c["status"] == SKIP:
                continue
            total += w
            earned += w if c["status"] == PASS else w / 2 if c["status"] == WARN else 0
            if c["status"] == FAIL:
                failed_by_severity[c["severity"]] += 1
    score = round(100 * earned / total) if total else None
    return {**counts, "passed": counts[FAIL] == 0, "score": score, "grade": grade(score), "failed_by_severity": failed_by_severity}


def grade(score: int | None) -> str | None:
    if score is None:
        return None
    return "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 40 else "F"


# --------------------------------------------------------------------------- orchestration


def create_run(db: Session, dep: Deployment, user: User | None) -> Run:
    run = Run(deployment_id=dep.id, kind=RunKind.security_scan, status=RunStatus.pending, requested_by_id=user.id if user else None)
    run.steps = [RunStep(position=1, name="Server checks"), RunStep(position=2, name="Vulnerability lookups"),
                 RunStep(position=3, name="Site checks (from Launchpad)")]
    db.add(run)
    db.flush()
    return run


def start(db: Session, dep: Deployment, user: User | None, request=None) -> Run:
    """Create and queue a security scan. Raises QueueUnavailable if the broker is down."""
    from app.workers import tasks  # noqa: PLC0415

    run = create_run(db, dep, user)
    audit.record(db, AuditAction.RUN_STARTED, actor=user, target_type="run", target_id=str(run.id),
                 details={"kind": "security_scan", "deployment": str(dep.id), "site_name": dep.site_name}, request=request)
    db.commit()
    try:
        run.celery_task_id = tasks.enqueue_security_scan(run.id)
    except Exception:  # noqa: BLE001 — broker down
        run.status = RunStatus.failed
        run.error_summary = "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise QueueUnavailable(run.error_summary) from None
    db.commit()
    return run


def _finish(step: RunStep, status: RunStepStatus, log: str = "") -> None:
    step.status, step.finished_at = status, utcnow()
    if log:
        step.log = log


def execute(
    db: Session,
    run: Run,
    runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run,
    http_client: httpx.Client | None = None,
    cert_days: Callable[[str], float] | None = None,
    tls_probe: Callable[[str], bool | None] = tls_old_accepted,
) -> Run:
    from app.services import verify  # noqa: PLC0415

    dep = run.deployment
    s_servers, s_vuln, s_site = run.steps[0], run.steps[1], run.steps[2]
    masker = Masker()
    settings = get_settings()
    run.status, run.started_at = RunStatus.running, utcnow()
    s_servers.status, s_servers.started_at = RunStepStatus.running, utcnow()
    db.commit()
    reports: dict[str, dict] = {}
    lines: list[str] = []
    http = http_client or httpx.Client(timeout=20)

    def on_event(event: dict) -> None:
        if event.get("stdout"):
            lines.append(masker(event["stdout"]))
        data = event.get("event_data", {}) or {}
        if event.get("event") == "runner_on_ok" and data.get("task") == REPORT_TASK:
            reports[data.get("host")] = (data.get("res") or {}).get("msg", {})

    try:
        key_secret = ssh_keys.private_key_secret(db, dep.client_id)
        if key_secret is None:
            raise RuntimeError("This client has no SSH key")
        private_key = secrets.read(db, key_secret, purpose=f"security scan {run.id}")
        masker.add(private_key)
        db.commit()

        playbook = str(settings.ansible_dir / "playbooks" / "security_scan.yml")
        outcome = runner(playbook, deploy.build_inventory(dep), private_key,
                         extravars={"lp_site_name": dep.site_name, "lp_bench_path": existing.bench_path(dep)},
                         on_event=on_event, timeout=900)
        del private_key
        groups, benches = [], []
        from app.services import security_ops  # noqa: PLC0415

        auto = security_ops.auto_updates_setting(db, dep)
        for s in sorted(dep.servers, key=lambda x: x.hostname):
            checks = evaluate_server(s, reports.get(s.hostname), outcome.unreachable.get(s.hostname), dep, auto)
            groups.append({"hostname": s.hostname, "address": preflight.ssh_address(s), "roles": list(s.roles), "checks": checks})
            bench = (_facts(reports.get(s.hostname) or {}).get("bench") or {})
            if bench.get("found"):
                benches.append((groups[-1], bench))
        _finish(s_servers, RunStepStatus.succeeded, "\n".join(lines))
        s_vuln.status, s_vuln.started_at = RunStepStatus.running, utcnow()
        db.commit()

        vlog = []
        if benches:
            online = settings.security_online_checks
            packages = [p for _, b in benches for p in b.get("python_packages", [])]
            versions = benches[0][1].get("versions") or {}
            if online:
                vulns = osv_vulnerabilities(packages, http)
                latest = {}
                for app, ver in versions.items():
                    pv = _parse_version(ver)
                    latest[app] = latest_patch(app, pv[0], http) if pv else None
            else:
                vulns, latest = None, {}
            dep_c, ver_c = deps_check(packages, vulns), version_check(versions, latest)
            if not online:
                dep_c = check("python_deps", SKIP, "Online lookups are off (SECURITY_ONLINE_CHECKS=false).")
                ver_c = check("frappe_patch", SKIP, "Online lookups are off (SECURITY_ONLINE_CHECKS=false).")
            for g, _ in benches[:1]:
                g["checks"] += [ver_c, dep_c]
            vlog = [f"[{c['status']}] {c['label']}: {c['detail']}" for c in (ver_c, dep_c)]
        else:
            vlog = ["No Frappe bench found on these servers; package and version lookups skipped."]
        _finish(s_vuln, RunStepStatus.succeeded, "\n".join(vlog))
        s_site.status, s_site.started_at = RunStepStatus.running, utcnow()
        db.commit()

        site = site_checks(dep, http, cert_days or verify.certificate_days, tls_probe)
        scheme = "https" if dep.ssl_enabled else "http"
        groups.append({"hostname": dep.site_name, "address": f"{scheme}://{dep.site_name}", "roles": ["site"], "checks": site})
        _finish(s_site, RunStepStatus.succeeded, "\n".join(f"[{c['status']}] {c['label']}: {c['detail']}" for c in site))

        for g in groups:
            g["checks"] = [{**c, "detail": masker(c["detail"])} for c in g["checks"]]
        summary = summarize(groups)
        run.result = {"servers": groups, "summary": summary}
        # The scan itself succeeded; findings are in the result, not the run status.
        unreachable = all(c["id"] == "reach" and c["status"] == FAIL for g in groups[:-1] for c in g["checks"]) and len(groups) > 1
        run.status = RunStatus.failed if unreachable else RunStatus.succeeded
        run.error_summary = "No server could be scanned" if unreachable else None
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        msg = masker(str(exc)) or exc.__class__.__name__
        run.status = RunStatus.failed
        run.error_summary = msg[:1000]
        for st in (s_servers, s_vuln, s_site):
            if st.status in (RunStepStatus.running, RunStepStatus.pending):
                st.status = RunStepStatus.failed if st.status == RunStepStatus.running else RunStepStatus.skipped
                st.finished_at = utcnow()
        s_servers.log = s_servers.log or "\n".join(lines)
        s_servers.error_message = s_servers.error_message or msg[:1000]
    finally:
        if http_client is None:
            http.close()
        run.finished_at = utcnow()
        db.commit()
    return run


# --------------------------------------------------------------------------- report

_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


def report_sections(run: Run, customer: bool = False) -> list[dict]:
    """Report as sections for report.render_markdown/render_pdf. Customer version: no IPs or host addresses."""
    result = run.result or {}
    s = result.get("summary") or {}
    fails = s.get("failed_by_severity") or {}
    clean = (lambda t: _IP.sub("x.x.x.x", t)) if customer else (lambda t: t)  # noqa: E731
    secs = [{"title": "Summary", "kv": [
        ("Score", f"{s.get('score', '-')} / 100 (grade {s.get('grade') or '-'})"),
        ("Checks", f"{s.get('pass', 0)} pass, {s.get('warn', 0)} warn, {s.get('fail', 0)} fail, {s.get('skip', 0)} skipped"),
        ("Failed by severity", ", ".join(f"{k}: {v}" for k, v in fails.items())),
        ("Scanned", run.finished_at.strftime("%Y-%m-%d %H:%M UTC") if run.finished_at else "-"),
    ]}]
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3, None: 4}
    findings = []
    for g in result.get("servers", []):
        for c in g["checks"]:
            if c["status"] in (FAIL, WARN) and c.get("severity"):
                findings.append([(c["severity"] or "").upper(), g["hostname"], c["label"], c["status"].upper(), clean(c["detail"]), c.get("fix", "")])
    findings.sort(key=lambda r: (order.get(r[0].lower(), 4), r[3] != "FAIL", r[1]))
    secs.append({"title": "Findings to fix", "table": (["Severity", "Where", "Check", "Result", "Detail", "Fix"], findings)}
                if findings else {"title": "Findings to fix", "text": "None: every check passed."})
    for g in result.get("servers", []):
        where = g["hostname"] if customer else f"{g['hostname']} ({g.get('address', '')})"
        secs.append({"title": f"All checks: {where}", "table": (["Category", "Check", "Result", "Detail"], [
            [CATEGORIES.get(c.get("category"), c.get("category", "")), c["label"], c["status"].upper(), clean(c["detail"])]
            for c in g["checks"]])})
    return secs


def report_title(run: Run) -> tuple[str, str]:
    dep = run.deployment
    return (f"Security scan: {dep.site_name}", f"{dep.client.name} - scan {str(run.id)[:8]} - generated by Launchpad (8848 Digital LLP)")
