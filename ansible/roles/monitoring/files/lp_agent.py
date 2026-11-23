#!/usr/bin/python3
"""Frappe Launchpad monitoring agent. Installed by Ansible (role: monitoring); do not edit here.

Every `interval` seconds it collects system metrics (CPU, memory, swap, disk, network, load) and
service health (MariaDB, Redis, Nginx, Supervisor, depending on the server's roles), and POSTs
them over HTTPS to Launchpad with its own revocable token. Launchpad answers with the interval to
use next. If Launchpad can't be reached, up to MAX_QUEUE samples are kept and sent later.

Standard library only (runs on Ubuntu's system Python, nothing to pip install). Runs as the
unprivileged `lp-agent` user; `sudo supervisorctl status` is the only privileged call, allowed
by /etc/sudoers.d/launchpad-agent. Configuration: /etc/launchpad/agent.json (mode 0600).
"""

# Existing client servers may still run Python 3.8 (Ubuntu 20.04): keep annotations lazy.
from __future__ import annotations

import json
import os
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

VERSION = "1.4.0"
CONFIG = os.environ.get("LP_AGENT_CONFIG", "/etc/launchpad/agent.json")
MAX_QUEUE = 60
TIMEOUT = 15
DEFAULT_BENCH_USER, DEFAULT_BENCH_PATH = "frappe", "/home/frappe/frappe-bench"
PROBE_SCRIPT = "/usr/local/lib/launchpad/lp_frappe_probe.py"
COMMON_SITE_CONFIG = f"{DEFAULT_BENCH_PATH}/sites/common_site_config.json"
# Frappe probe (primary app server only): the one command the agent may run as the bench user (sudoers).
PROBE = ["sudo", "-n", "-u", DEFAULT_BENCH_USER, f"{DEFAULT_BENCH_PATH}/env/bin/python", PROBE_SCRIPT]
PROBE_TIMEOUT = 120
# Written hourly by the root timer launchpad-security-facts (Phase 19D); sent once each time it changes.
SECURITY_FACTS = "/var/lib/launchpad/security.json"
MAX_SECURITY_BYTES = 512 * 1024
# Hosting servers (Phase 18D): app health and resource use, written every 5 minutes by launchpad-app-facts.
APP_FACTS = "/var/lib/launchpad/apps.json"


def read_security_facts(path: str, last_mtime: float) -> tuple[dict | None, float]:
    """(facts, mtime) when the file changed since last_mtime, else (None, last_mtime)."""
    try:
        st = os.stat(path)
        if st.st_mtime <= last_mtime or st.st_size > MAX_SECURITY_BYTES:
            return None, last_mtime
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return (data if isinstance(data, dict) else None), st.st_mtime
    except (OSError, ValueError):
        return None, last_mtime


# --------------------------------------------------------------------------- parsing (pure)


def parse_cpu(stat_text: str) -> tuple[int, int]:
    """(busy, total) jiffies from the aggregate `cpu` line of /proc/stat."""
    for line in stat_text.splitlines():
        if line.startswith("cpu "):
            vals = [int(v) for v in line.split()[1:]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)  # idle + iowait
            total = sum(vals[:8])  # user..steal; guest is already counted in user
            return total - idle, total
    raise ValueError("no cpu line")


def cpu_percent(prev: tuple[int, int], cur: tuple[int, int]) -> float | None:
    busy, total = cur[0] - prev[0], cur[1] - prev[1]
    return round(100.0 * busy / total, 1) if total > 0 else None


def parse_meminfo(text: str) -> dict:
    kv = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        if rest.strip():
            kv[name] = int(rest.split()[0])  # kB
    total = kv.get("MemTotal", 0)
    avail = kv.get("MemAvailable", kv.get("MemFree", 0))
    swap_t, swap_f = kv.get("SwapTotal", 0), kv.get("SwapFree", 0)
    return {
        "mem_total_mb": round(total / 1024, 1),
        "mem_used_pct": round(100.0 * (1 - avail / total), 1) if total else None,
        "swap_used_pct": round(100.0 * (1 - swap_f / swap_t), 1) if swap_t else 0.0,
    }


def parse_net(text: str) -> tuple[int, int]:
    """Total (rx, tx) bytes over all interfaces except loopback, from /proc/net/dev."""
    rx = tx = 0
    for line in text.splitlines()[2:]:
        name, _, data = line.partition(":")
        if not data or name.strip() == "lo":
            continue
        f = data.split()
        rx, tx = rx + int(f[0]), tx + int(f[8])
    return rx, tx


def parse_supervisor(text: str) -> dict:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    down = [ln.split()[0].split(":")[-1] for ln in lines if len(ln.split()) < 2 or ln.split()[1] != "RUNNING"]
    return {"up": bool(lines) and not down, "processes": len(lines), "not_running": down[:20]}


def mysql_handshake_version(packet: bytes) -> str | None:
    """Server version from a MariaDB/MySQL initial handshake packet (no login needed)."""
    if len(packet) < 6 or packet[4] != 10:  # protocol version 10
        return None
    end = packet.find(b"\x00", 5)
    return packet[5:end].decode("ascii", "replace") if end > 5 else None


def redis_ports(config_text: str | None) -> list[int]:
    ports = {6379}
    if config_text:
        try:
            cfg = json.loads(config_text)
            for key in ("redis_cache", "redis_queue", "redis_socketio"):
                url = str(cfg.get(key) or "")
                if url.rsplit(":", 1)[-1].isdigit():
                    ports.add(int(url.rsplit(":", 1)[-1]))
        except ValueError:
            pass
    return sorted(ports)


def parse_probe_output(rc: int, stdout: str, stderr: str = "") -> dict:
    """The probe prints one JSON object as its last line; Frappe may print warnings before it."""
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    tail = [ln for ln in ((stderr or "") + "\n" + (stdout or "")).splitlines() if ln.strip()]
    return {"errors": [f"probe failed (exit {rc}): {(tail[-1] if tail else 'no output')[:300]}"], "sites": []}


# --------------------------------------------------------------------------- probes


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _run(argv: list[str], timeout: int = 10) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)


def systemd_active(unit: str) -> bool:
    return _run(["systemctl", "is-active", "--quiet", unit])[0] == 0


def check_mariadb() -> dict:
    out = {"up": systemd_active("mariadb")}
    for target in ("/run/mysqld/mysqld.sock",):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(3)
                s.connect(target)
                out["version"] = mysql_handshake_version(s.recv(256))
                out["accepting"] = out["version"] is not None
        except OSError as exc:
            out["accepting"], out["error"] = False, str(exc)[:200]
    out["up"] = out["up"] and out.get("accepting", False)
    return out


def check_redis() -> dict:
    try:
        cfg = _read(COMMON_SITE_CONFIG)
    except OSError:
        cfg = None
    instances = {}
    for port in redis_ports(cfg):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
                s.sendall(b"PING\r\n")
                instances[str(port)] = s.recv(64).startswith(b"+PONG")
        except OSError:
            if port != 6379 or systemd_active("redis-server"):
                instances[str(port)] = False
    return {"up": bool(instances) and all(instances.values()), "instances": instances}


def check_nginx() -> dict:
    out = {"up": systemd_active("nginx")}
    try:
        with socket.create_connection(("127.0.0.1", 80), timeout=3) as s:
            s.sendall(b"HEAD / HTTP/1.0\r\nHost: localhost\r\n\r\n")
            out["http"] = s.recv(32).startswith(b"HTTP/")
    except OSError:
        out["http"] = False
    out["up"] = out["up"] and out["http"]
    return out


def check_supervisor() -> dict:
    if not systemd_active("supervisor"):
        return {"up": False, "processes": 0, "not_running": [], "error": "supervisor service not active"}
    rc, text = _run(["sudo", "-n", "/usr/bin/supervisorctl", "status"])
    states = ("RUNNING", "STOPPED", "STARTING", "BACKOFF", "EXITED", "FATAL")
    # supervisorctl exits 3 when some process isn't RUNNING; the output is still a status list.
    if rc not in (0, 3) or not any(s in text for s in states):
        return {"up": False, "processes": 0, "not_running": [], "error": text.strip()[:200]}
    return parse_supervisor(text)


def configure_bench(user: str | None, path: str | None) -> None:
    """Point the Redis check and the probe at this server's bench (existing setups may use another user or path)."""
    global COMMON_SITE_CONFIG, PROBE
    user, path = user or DEFAULT_BENCH_USER, (path or DEFAULT_BENCH_PATH).rstrip("/")
    COMMON_SITE_CONFIG = f"{path}/sites/common_site_config.json"
    PROBE = ["sudo", "-n", "-u", user, f"{path}/env/bin/python", PROBE_SCRIPT]


def run_frappe_probe() -> dict:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        r = subprocess.run(PROBE, capture_output=True, text=True, timeout=PROBE_TIMEOUT, env=env)
        return parse_probe_output(r.returncode, r.stdout, r.stderr)
    except subprocess.TimeoutExpired:
        return {"errors": [f"probe timed out after {PROBE_TIMEOUT}s"], "sites": []}
    except OSError as exc:
        return {"errors": [f"probe could not start: {exc}"], "sites": []}


def check_docker() -> dict:
    return {"up": systemd_active("docker")}


def check_caddy() -> dict:
    return {"up": systemd_active("caddy")}


SERVICE_CHECKS = {"mariadb": check_mariadb, "redis": check_redis, "nginx": check_nginx, "supervisor": check_supervisor,
                  "docker": check_docker, "caddy": check_caddy}


def services_for(roles: list[str]) -> list[str]:
    out = []
    if "db" in roles:
        out.append("mariadb")
    if "app" in roles:
        out += ["redis", "supervisor"]
    if "web" in roles or "app" in roles:
        out.append("nginx")
    if "hosting" in roles:  # Phase 18: hosting servers
        out += ["docker", "caddy"]
    return out


# --------------------------------------------------------------------------- agent


class Collector:
    def __init__(self, roles: list[str]):
        self.roles = roles
        self.prev_cpu = parse_cpu(_read("/proc/stat"))
        self.prev_net = parse_net(_read("/proc/net/dev"))
        self.prev_t = time.monotonic()

    def collect(self) -> tuple[dict, list[str]]:
        errors: list[str] = []
        sample: dict = {"collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        now = time.monotonic()
        elapsed = max(now - self.prev_t, 1e-3)
        try:
            cur = parse_cpu(_read("/proc/stat"))
            sample["cpu_pct"] = cpu_percent(self.prev_cpu, cur)
            self.prev_cpu = cur
            sample["load1"] = round(os.getloadavg()[0], 2)
            sample.update(parse_meminfo(_read("/proc/meminfo")))
            st = os.statvfs("/")
            total = st.f_blocks * st.f_frsize
            sample["disk_total_gb"] = round(total / 1024**3, 1)
            sample["disk_used_pct"] = round(100.0 * (1 - st.f_bavail * st.f_frsize / total), 1) if total else None
            rx, tx = parse_net(_read("/proc/net/dev"))
            sample["net_rx_bps"] = round(max(0, rx - self.prev_net[0]) / elapsed, 1)
            sample["net_tx_bps"] = round(max(0, tx - self.prev_net[1]) / elapsed, 1)
            self.prev_net = (rx, tx)
        except (OSError, ValueError) as exc:
            errors.append(f"system: {exc}")
        self.prev_t = now
        services = {}
        for name in services_for(self.roles):
            try:
                services[name] = SERVICE_CHECKS[name]()
            except Exception as exc:  # noqa: BLE001 - one broken probe must not stop the others
                services[name] = {"up": False, "error": str(exc)[:200]}
                errors.append(f"{name}: {exc}")
        sample["services"] = services
        return sample, errors


def post(url: str, token: str, body: dict) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": f"launchpad-agent/{VERSION}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=ssl.create_default_context()) as r:
        return json.loads(r.read() or b"{}")


def main() -> int:
    cfg = json.loads(_read(CONFIG))
    url = cfg["url"].rstrip("/") + "/api/agent/report"
    if not url.startswith("https://") and not cfg.get("allow_http"):
        print("refusing to send metrics over plain HTTP", file=sys.stderr)
        return 2
    configure_bench(cfg.get("bench_user"), cfg.get("bench_path"))
    interval = int(cfg.get("interval", 60))
    frappe_probe = bool(cfg.get("frappe_probe"))
    frappe_interval = int(cfg.get("frappe_interval", 300))
    next_probe = 0.0
    security_mtime = 0.0
    apps_mtime = 0.0
    collector = Collector(cfg.get("roles", []))
    queue: list[dict] = []
    time.sleep(1)  # first CPU/network delta
    while True:
        started = time.monotonic()
        sample, errors = collector.collect()
        queue = (queue + [sample])[-MAX_QUEUE:]
        body = {"agent_version": VERSION, "hostname": socket.gethostname(), "samples": queue, "errors": errors}
        security, new_mtime = read_security_facts(SECURITY_FACTS, security_mtime)
        if security is not None:
            body["security"] = security
        apps, new_apps_mtime = read_security_facts(APP_FACTS, apps_mtime)
        if apps is not None:
            body["apps"] = apps
        if frappe_probe and time.monotonic() >= next_probe:
            body["frappe"] = run_frappe_probe()
            next_probe = time.monotonic() + frappe_interval
        try:
            reply = post(url, cfg["token"], body)
            queue = []
            security_mtime = new_mtime
            apps_mtime = new_apps_mtime
            interval = max(15, min(3600, int(reply.get("interval_seconds", interval))))
            frappe_interval = max(60, min(3600, int(reply.get("frappe_interval_seconds", frappe_interval))))
        except urllib.error.HTTPError as exc:
            print(f"launchpad answered {exc.code}", file=sys.stderr)
            if exc.code in (401, 403):
                queue = []  # revoked or wrong token: don't pile up samples
                interval = 300
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"report failed: {exc}", file=sys.stderr)
        time.sleep(max(1.0, interval - (time.monotonic() - started)))


if __name__ == "__main__":
    sys.exit(main())
