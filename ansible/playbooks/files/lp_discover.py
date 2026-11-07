#!/usr/bin/python3
"""Launchpad scan of an existing Frappe server. Read-only: reads files and lists ports, changes nothing.

Run by playbooks/discover.yml (ansible.builtin.script copies it to a temporary folder, runs it, and
removes it). Prints one JSON object: the benches it finds (path, owner, sites, apps, versions, the
ports in common_site_config.json), whether supervisor/nginx have a config for each, the listening
TCP ports and which services are active. Never prints site_config.json contents (passwords).

Standard library only, Python 3.8+.
"""

from __future__ import annotations

import glob
import json
import os
import pwd
import re
import subprocess
import sys

SEARCH = [
    "/home/*/*/sites/common_site_config.json",
    "/home/*/*/*/sites/common_site_config.json",
    "/opt/*/sites/common_site_config.json",
    "/srv/*/sites/common_site_config.json",
]
PORT_KEYS = ("redis_cache", "redis_queue", "redis_socketio", "webserver_port", "socketio_port")
SERVICES = ("mariadb", "mysql", "nginx", "supervisor", "redis-server")
_VERSION = re.compile(r"""^__version__\s*=\s*['"]([^'"]+)['"]""", re.M)
MAX_BENCHES = 20


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _run(argv: list[str], timeout: int = 10) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def port_of(value) -> int | None:
    """6379, "6379" or "redis://127.0.0.1:13000" -> the port."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value or "").strip()
    m = re.search(r":(\d{2,5})/?\d*$", text) or re.fullmatch(r"(\d{2,5})", text)
    return int(m.group(1)) if m else None


def app_version(bench: str, app: str) -> str:
    try:
        with open(os.path.join(bench, "apps", app, app, "__init__.py"), encoding="utf-8") as f:
            m = _VERSION.search(f.read(20000))
        return m.group(1) if m else ""
    except OSError:
        return ""


def bench_info(common_config: str) -> dict:
    bench = os.path.dirname(os.path.dirname(common_config))
    sites_dir = os.path.join(bench, "sites")
    try:
        owner = pwd.getpwuid(os.stat(bench).st_uid).pw_name
    except (KeyError, OSError):
        owner = ""
    try:
        sites = sorted(
            n for n in os.listdir(sites_dir)
            if not n.startswith(".") and os.path.isfile(os.path.join(sites_dir, n, "site_config.json"))
        )
    except OSError:
        sites = []
    try:
        apps = sorted(n for n in os.listdir(os.path.join(bench, "apps")) if os.path.isdir(os.path.join(bench, "apps", n, n)))
    except OSError:
        apps = []
    cfg = _read_json(common_config)
    name = os.path.basename(bench)
    python = os.path.join(bench, "env", "bin", "python")
    try:  # names already used next to this bench, so a new bench name never clashes with a folder
        siblings = sorted(os.listdir(os.path.dirname(bench)))[:200]
    except OSError:
        siblings = []
    return {
        "path": bench,
        "name": name,
        "user": owner,
        "sites": sites[:100],
        "apps": [{"app": a, "version": app_version(bench, a)} for a in apps[:60]],
        "frappe_version": app_version(bench, "frappe"),
        "python": _run([python, "--version"]).replace("Python ", "") if os.path.exists(python) else "",
        "ports": {k: port_of(cfg.get(k)) for k in PORT_KEYS if cfg.get(k) is not None},
        "supervisor_conf": os.path.exists(f"/etc/supervisor/conf.d/{name}.conf"),
        "nginx_conf": os.path.exists(f"/etc/nginx/conf.d/{name}.conf"),
        "siblings": siblings,
    }


def listening_ports() -> list[int]:
    ports = set()
    for line in _run(["ss", "-Htln"]).splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[3].rsplit(":", 1)[-1].isdigit():
            ports.add(int(parts[3].rsplit(":", 1)[-1]))
    return sorted(ports)


def find_benches() -> list[str]:
    found: list[str] = []
    for pattern in SEARCH:
        for path in sorted(glob.glob(pattern)):
            bench = os.path.dirname(os.path.dirname(path))
            if path not in found and os.path.isdir(os.path.join(bench, "apps", "frappe")):
                found.append(path)
    return found[:MAX_BENCHES]


def main() -> int:
    out = {
        "python3": ".".join(str(v) for v in sys.version_info[:3]),
        "benches": [bench_info(p) for p in find_benches()],
        "listening": listening_ports(),
        "services": {s: _run(["systemctl", "is-active", s]) == "active" for s in SERVICES},
    }
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
