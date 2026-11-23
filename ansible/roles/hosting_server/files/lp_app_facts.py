#!/usr/bin/python3
"""Hosted app facts for the Launchpad agent (Phase 18D). Read-only, standard library only.

Reads /srv/launchpad/apps/*/app.json (written by the hosting_app role on each release) and prints JSON:
{"collected_at": ..., "apps": [{"name", "container", "running", "restarts", "cpu_pct", "mem_mb", "http_status",
"healthy", "detail"}]}. Health = GET http://127.0.0.1:<port><health_path> answers below 500 within 5 seconds.
"""

import glob
import json
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

APPS_GLOB = "/srv/launchpad/apps/*/app.json"


def run(cmd: list[str], timeout: int = 20) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def parse_size_mb(text: str) -> float | None:
    """'123.4MiB / 1GiB' -> 123.4 (the used part, in MiB)."""
    used = (text or "").split("/")[0].strip()
    units = {"B": 1 / 1024 / 1024, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "kB": 1 / 1000, "MB": 1, "GB": 1000}
    for unit in sorted(units, key=len, reverse=True):
        if used.endswith(unit):
            try:
                return round(float(used[: -len(unit)]) * units[unit], 1)
            except ValueError:
                return None
    return None


def parse_stats(lines: str) -> dict[str, dict]:
    out = {}
    for line in lines.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        name = row.get("Name") or row.get("Container")
        if not name:
            continue
        try:
            cpu = float(str(row.get("CPUPerc", "")).rstrip("%"))
        except ValueError:
            cpu = None
        out[name] = {"cpu_pct": cpu, "mem_mb": parse_size_mb(str(row.get("MemUsage", "")))}
    return out


def health(port: int, path: str) -> tuple[int | None, str]:
    url = f"http://127.0.0.1:{int(port)}{path or '/'}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=5) as resp:  # noqa: S310
            return resp.status, ""
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, str(exc)[:200]


def main() -> int:
    apps = []
    for path in sorted(glob.glob(APPS_GLOB)):
        try:
            with open(path, encoding="utf-8") as f:
                apps.append(json.load(f))
        except (OSError, ValueError):
            continue
    names = [a["container"] for a in apps if a.get("container")]
    stats = parse_stats(run(["docker", "stats", "--no-stream", "--format", "{{json .}}", *names])) if names else {}
    out = []
    for a in apps:
        c = a.get("container", "")
        state = {}
        raw = run(["docker", "inspect", "-f", "{{json .}}", c]) if c else ""
        try:
            info = json.loads(raw) if raw.strip() else {}
            state = {"running": bool(info.get("State", {}).get("Running")), "restarts": int(info.get("RestartCount", 0))}
        except (ValueError, TypeError):
            state = {"running": False, "restarts": None}
        code, err = health(a.get("port", 0), a.get("health_path", "/")) if state.get("running") else (None, "container not running")
        out.append({"name": a.get("name"), "container": c, **state, **stats.get(c, {}),
                    "http_status": code, "healthy": code is not None and code < 500, "detail": err or None})
    print(json.dumps({"collected_at": datetime.now(timezone.utc).isoformat(), "apps": out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
