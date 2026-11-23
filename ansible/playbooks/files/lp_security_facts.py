#!/usr/bin/python3
"""Launchpad security scan: read-only fact collection on one server. Changes nothing.

Run by playbooks/security_scan.yml (ansible.builtin.script copies it to a temporary folder, runs it as
root, and removes it). Prints one JSON object. Pass/fail decisions are made by
backend/app/services/security.py, so the rules stay in one tested place.

Never prints secrets: from site_config.json only booleans and version strings leave this script, and
the database password is passed to the mysql client through its environment, not its command line.

Usage: lp_security_facts.py [bench_path] [site_name]
       lp_security_facts.py --agent   (hourly for the monitoring agent: system facts and failed logins)
Standard library only, Python 3.8+.
"""

from __future__ import annotations

import glob
import json
import os
import re
import stat
import subprocess
import sys
import time

BENCH_SEARCH = [
    "/home/*/*/sites/common_site_config.json",
    "/home/*/*/*/sites/common_site_config.json",
    "/opt/*/sites/common_site_config.json",
    "/srv/*/sites/common_site_config.json",
]
SSHD_KEYS = ("passwordauthentication", "permitrootlogin", "permitemptypasswords", "pubkeyauthentication",
             "x11forwarding", "maxauthtries", "kbdinteractiveauthentication", "port")
SYSTEM_SETTINGS = ("enable_two_factor_auth", "allow_consecutive_login_attempts", "allow_login_after_fail",
                   "session_expiry", "enable_password_policy", "minimum_password_score", "encrypt_backup")
_VERSION = re.compile(r"""^__version__\s*=\s*['"]([^'"]+)['"]""", re.M)
MAX_PACKAGES = 200


# --------------------------------------------------------------------------- helpers


def _run(argv: list[str], timeout: int = 20, env: dict | None = None) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "LC_ALL": "C", **(env or {})})
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return -1, ""


def _read(path: str, limit: int = 200000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _read_json(path: str) -> dict:
    try:
        data = json.loads(_read(path))
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


# --------------------------------------------------------------------------- parsers (unit-tested)


def parse_sshd(text: str) -> dict:
    """`sshd -T` prints effective settings as 'key value' lines (lower-case keys)."""
    out = {}
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() in SSHD_KEYS:
            out[parts[0].lower()] = parts[1].strip().lower()
    return out


def parse_ufw(text: str) -> dict:
    """`ufw status verbose`: active flag, default incoming policy and the ALLOW rules."""
    active = bool(re.search(r"^Status:\s+active", text, re.M))
    m = re.search(r"^Default:\s+(\w+)\s+\(incoming\)", text, re.M)
    rules = []
    for line in text.splitlines():
        # The To column may hold spaces ("Nginx Full", "10.0.0.5 3306/tcp"); columns are 2+ spaces apart.
        m2 = re.match(r"^(.+?)\s{2,}ALLOW(?:\s+IN)?\s{2,}(.+?)\s*$", line.strip())
        if m2:
            rules.append({"to": m2.group(1).replace(" (v6)", ""), "from": m2.group(2).replace(" (v6)", "")})
    return {"active": active, "default_incoming": (m.group(1).lower() if m else ""), "allow": rules}


def parse_ss(text: str) -> list[dict]:
    """`ss -Htlnp`: State Recv-Q Send-Q Local:Port Peer:Port [users:(("name",pid=..))]."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        addr, _, port = parts[3].rpartition(":")
        if not port.isdigit():
            continue
        m = re.search(r'users:\(\("([^"]+)"', line)
        out.append({"addr": addr.strip("[]").split("%")[0], "port": int(port), "process": m.group(1) if m else ""})
    return out


def parse_apt_upgradable(text: str) -> list[dict]:
    """`apt list --upgradable`: 'name/suite1,suite2 newver arch [upgradable from: oldver]'."""
    out = []
    for line in text.splitlines():
        m = re.match(r"^([^/\s]+)/(\S+)\s+(\S+)\s+\S+\s+\[upgradable from:\s*([^\]]+)\]", line.strip())
        if m:
            out.append({"name": m.group(1), "security": "-security" in m.group(2),
                        "version": m.group(3), "from": m.group(4).strip()})
    return out


def parse_apt_config(text: str) -> dict:
    """`apt-config dump` lines: Key "value";"""
    out = {}
    for line in text.splitlines():
        m = re.match(r'^(\S+)\s+"([^"]*)";', line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


def parse_sudoers(text: str) -> list[dict]:
    """NOPASSWD rules: who, and whether they may run every command."""
    out = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or "NOPASSWD" not in line or line.startswith(("Defaults", "Cmnd_Alias", "User_Alias", "Host_Alias", "Runas_Alias")):
            continue
        who = line.split()[0]
        cmds = line.split("NOPASSWD:", 1)[1].strip() if "NOPASSWD:" in line else ""
        out.append({"who": who, "all": cmds.split(",")[0].strip() == "ALL"})
    return out


def parse_passwd_uid0(text: str) -> list[str]:
    return [ln.split(":")[0] for ln in text.splitlines() if ln.count(":") >= 6 and ln.split(":")[2] == "0"]


def parse_shadow_empty(text: str) -> list[str]:
    return [ln.split(":")[0] for ln in text.splitlines() if ln.count(":") >= 2 and ln.split(":")[1] == ""]


def truthy(value) -> bool:
    """site_config values: 1, "1", true, "true" are on."""
    return str(value if value is not None else "").strip().lower() in ("1", "true", "yes", "on")


def reachable_by_others(path: str) -> bool:
    """True if a user other than the owner/group can traverse every parent folder."""
    parent = os.path.dirname(os.path.abspath(path))
    while True:
        try:
            if not os.stat(parent).st_mode & stat.S_IXOTH:
                return False
        except OSError:
            return False
        if parent == "/":
            return True
        parent = os.path.dirname(parent)


def file_facts(path: str) -> dict:
    try:
        st = os.stat(path)
    except OSError:
        return {"exists": False}
    return {"exists": True, "mode": oct(stat.S_IMODE(st.st_mode)), "other_read": bool(st.st_mode & stat.S_IROTH),
            "reachable": reachable_by_others(path)}


# --------------------------------------------------------------------------- collectors


def system_facts() -> dict:
    f: dict = {}
    _, out = _run(["sshd", "-T"])
    if not out:
        _, out = _run(["/usr/sbin/sshd", "-T"])
    f["sshd"] = parse_sshd(out)

    rc, out = _run(["ufw", "status", "verbose"])
    f["ufw"] = parse_ufw(out) if rc == 0 else {"active": False, "default_incoming": "", "allow": [], "missing": rc == -1}
    if not f["ufw"]["active"]:
        _, out = _run(["iptables", "-S", "INPUT"])
        f["iptables_input_policy"] = (out.splitlines() or [""])[0].replace("-P INPUT ", "").strip()

    _, out = _run(["ss", "-Htlnp"])
    f["listening"] = parse_ss(out)

    f["services"] = {}
    for svc in ("fail2ban", "unattended-upgrades", "ssh", "nginx", "mariadb", "redis-server", "supervisor"):
        _, out = _run(["systemctl", "is-active", svc])
        f["services"][svc] = out.strip() or "unknown"

    rc, _ = _run(["dpkg-query", "-W", "-f=${Status}", "unattended-upgrades"])
    f["unattended_installed"] = rc == 0
    cfg = parse_apt_config(_run(["apt-config", "dump"])[1])
    f["apt_periodic"] = {k: cfg.get(k, "") for k in ("APT::Periodic::Update-Package-Lists", "APT::Periodic::Unattended-Upgrade",
                                                    "Unattended-Upgrade::Automatic-Reboot")}

    # No `apt update`: the scan changes nothing. The age of the package lists is reported instead.
    pkgs = parse_apt_upgradable(_run(["apt", "list", "--upgradable"], timeout=60)[1])
    f["upgradable"] = {"total": len(pkgs), "security": sum(p["security"] for p in pkgs),
                       "packages": sorted(pkgs, key=lambda p: (not p["security"], p["name"]))[:MAX_PACKAGES]}
    stamps = [p for p in ("/var/lib/apt/periodic/update-success-stamp", "/var/cache/apt/pkgcache.bin", "/var/lib/apt/lists")
              if os.path.exists(p)]
    f["apt_lists_age_days"] = round((time.time() - max(os.stat(p).st_mtime for p in stamps)) / 86400, 1) if stamps else None

    f["reboot_required"] = os.path.exists("/var/run/reboot-required")
    f["reboot_packages"] = [x for x in _read("/var/run/reboot-required.pkgs").split() if x][:30]

    f["uid0"] = parse_passwd_uid0(_read("/etc/passwd"))
    shadow = _read("/etc/shadow")
    f["shadow_readable"] = bool(shadow)
    f["empty_passwords"] = parse_shadow_empty(shadow)
    sudo_text = _read("/etc/sudoers") + "\n" + "\n".join(_read(p) for p in sorted(glob.glob("/etc/sudoers.d/*")))
    f["sudo_nopasswd"] = parse_sudoers(sudo_text)

    _, out = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    f["ntp_synchronized"] = out.strip().lower() == "yes"

    redis_conf = _read("/etc/redis/redis.conf")
    f["redis_conf"] = {
        "present": bool(redis_conf),
        "requirepass": bool(re.search(r"^\s*requirepass\s+\S+", redis_conf, re.M)),
        "protected_mode": not re.search(r"^\s*protected-mode\s+no", redis_conf, re.M),
    }

    # Root via the unix socket (Ubuntu's default). If root has a password only, this is skipped.
    rc, out = _run(["mysql", "-NBe",
                    "SELECT CONCAT(user,'@',host) FROM mysql.user WHERE user='' "
                    "OR (user='root' AND host NOT IN ('localhost','127.0.0.1','::1'))"])
    f["mariadb_users"] = {"checked": rc == 0, "risky": [x for x in out.split() if x][:20] if rc == 0 else []}
    return f


def find_bench(preferred: str) -> str:
    if preferred and os.path.isfile(os.path.join(preferred, "sites", "common_site_config.json")):
        return preferred
    for pattern in BENCH_SEARCH:
        for path in sorted(glob.glob(pattern)):
            return os.path.dirname(os.path.dirname(path))
    return ""


def app_version(bench: str, app: str) -> str:
    m = _VERSION.search(_read(os.path.join(bench, "apps", app, app, "__init__.py"), 20000))
    return m.group(1) if m else ""


def site_settings(site_cfg: dict, common: dict) -> dict:
    """System/Website Settings from the site database. Read-only SELECT; password via MYSQL_PWD."""
    db_name = site_cfg.get("db_name")
    if not db_name or not site_cfg.get("db_password"):
        return {"checked": False, "error": "no database credentials in site_config.json"}
    host = str(site_cfg.get("db_host") or common.get("db_host") or "localhost")
    port = str(site_cfg.get("db_port") or common.get("db_port") or 3306)
    user = str(site_cfg.get("db_user") or db_name)
    fields = ",".join(f"'{x}'" for x in SYSTEM_SETTINGS)
    query = (f"SELECT doctype, field, value FROM tabSingles WHERE (doctype='System Settings' AND field IN ({fields})) "
             "OR (doctype='Website Settings' AND field='disable_signup')")
    rc, out = _run(["mysql", "-h", host, "-P", port, "-u", user, "-D", str(db_name), "-NBe", query],
                   env={"MYSQL_PWD": str(site_cfg["db_password"])})
    if rc != 0:
        return {"checked": False, "error": "couldn't query the site database"}
    values = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            values[parts[1]] = parts[2]
    return {"checked": True, "values": values}


def bench_facts(preferred: str, site_name: str) -> dict:
    bench = find_bench(preferred)
    if not bench:
        return {"found": False}
    sites_dir = os.path.join(bench, "sites")
    common = _read_json(os.path.join(sites_dir, "common_site_config.json"))
    sites = sorted(n for n in os.listdir(sites_dir) if os.path.isfile(os.path.join(sites_dir, n, "site_config.json")))
    site = site_name if site_name in sites else (sites[0] if sites else "")
    out: dict = {"found": True, "path": bench, "sites": sites[:50], "site": site,
                 "versions": {a: app_version(bench, a) for a in ("frappe", "erpnext", "hrms") if os.path.isdir(os.path.join(bench, "apps", a))},
                 "common_config": file_facts(os.path.join(sites_dir, "common_site_config.json"))}
    if site:
        cfg_path = os.path.join(sites_dir, site, "site_config.json")
        cfg = _read_json(cfg_path)
        merged = {**common, **cfg}
        out["site_config"] = file_facts(cfg_path)
        out["private_dir"] = file_facts(os.path.join(sites_dir, site, "private"))
        out["developer_mode"] = truthy(merged.get("developer_mode"))
        out["allow_tests"] = truthy(merged.get("allow_tests"))
        out["settings"] = site_settings(cfg, common)
        del cfg, merged
    # Installed Python packages of the bench (not the apps themselves). -B: never write .pyc files.
    rc, raw = _run([os.path.join(bench, "env", "bin", "python"), "-B", "-m", "pip", "list", "--format=json",
                    "--exclude-editable", "--disable-pip-version-check"], timeout=90)
    try:
        pkgs = json.loads(raw) if rc == 0 else []
        out["python_packages"] = [{"name": p["name"], "version": p["version"]} for p in pkgs][:1000]
    except (ValueError, KeyError, TypeError):
        out["python_packages"] = []
    return out


def parse_fail2ban(text: str) -> dict:
    """`fail2ban-client status sshd`: currently banned and total failed."""
    out = {}
    for key, name in (("Currently banned", "banned"), ("Total failed", "failed_total"), ("Currently failed", "failed_now")):
        m = re.search(rf"{key}:\s*(\d+)", text)
        if m:
            out[name] = int(m.group(1))
    return out


FAILED_LOGIN = re.compile(r"Failed password|Invalid user|authentication failure|Failed publickey|maximum authentication attempts")


def count_failed_logins(text: str) -> int:
    return sum(1 for line in text.splitlines() if FAILED_LOGIN.search(line))


def login_facts() -> dict:
    """Failed SSH logins in the last hour (journal), and fail2ban's sshd jail."""
    _, out = _run(["journalctl", "-u", "ssh", "-u", "sshd", "--since", "-1h", "-o", "cat", "--no-pager"], timeout=30)
    f2b = parse_fail2ban(_run(["fail2ban-client", "status", "sshd"])[1])
    return {"failed_logins_1h": count_failed_logins(out), "fail2ban": f2b}


def main() -> None:
    # --agent: the hourly timer for the monitoring agent (system facts only: quick, no database or pip).
    if len(sys.argv) > 1 and sys.argv[1] == "--agent":
        facts = {"system": system_facts(), "logins": login_facts(), "bench": {"found": False}, "is_root": os.geteuid() == 0,
                 "collected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        print(json.dumps(facts))
        return
    preferred = sys.argv[1] if len(sys.argv) > 1 else ""
    site_name = sys.argv[2] if len(sys.argv) > 2 else ""
    facts = {"system": system_facts(), "bench": bench_facts(preferred, site_name), "is_root": os.geteuid() == 0}
    print(json.dumps(facts))


if __name__ == "__main__":
    main()
