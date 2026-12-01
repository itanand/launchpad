"""Launchpad Frappe probe. Installed by Ansible (role: monitoring), root-owned; do not edit here.

Run by the Launchpad agent on the primary app server, as the frappe user, with the bench's own
Python (the only command the agent may sudo to frappe):
    /home/frappe/frappe-bench/env/bin/python /usr/local/lib/launchpad/lp_frappe_probe.py

Read-only. Prints one JSON line: per site the installed apps and versions, scheduler state and last
run, Error Log counts with the latest entries, failed scheduled jobs and backups; for the bench, the RQ
queues (backlog, running, failed), workers, failed jobs and long-running jobs. Every section is
guarded: a failure is reported in "errors" and the rest still comes back.

Times: Frappe stores naive datetimes in the site's system time zone (System Settings), so the
probe filters in site-local time and reports every timestamp converted to UTC.
"""

# Existing client servers may still run Python 3.8 (Ubuntu 20.04): keep annotations lazy.
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

VERSION = "1.3.0"


def _bench_from_python(executable: str) -> str | None:
    """The probe runs as <bench>/env/bin/python, so that path names the bench (sudo drops LP_BENCH_PATH)."""
    parts = executable.replace("\\", "/").split("/")
    if len(parts) > 3 and parts[-2] == "bin" and parts[-3] == "env" and parts[-1].startswith("python"):
        return "/".join(parts[:-3]) or None
    return None


BENCH = os.environ.get("LP_BENCH_PATH") or _bench_from_python(sys.executable) or "/home/frappe/frappe-bench"
LONG_RUNNING_SECONDS = 600
MAX_ITEMS = 20
TEXT = 300


def _iso(v, tz=timezone.utc) -> str | None:
    """ISO 8601 in UTC. Naive datetimes are taken to be in `tz` (the site's time zone)."""
    if v is None:
        return None
    if isinstance(v, datetime):
        aware = v if v.tzinfo else v.replace(tzinfo=tz)
        return aware.astimezone(timezone.utc).isoformat(timespec="seconds")
    return str(v)


def site_zone(frappe) -> tuple:
    """(tzinfo, name) of the site's system time zone; UTC if it can't be read."""
    try:
        from frappe.utils import get_system_timezone
        name = get_system_timezone() or "UTC"
        return ZoneInfo(name), name
    except Exception:  # noqa: BLE001
        return timezone.utc, "UTC"


def last_line(text, limit: int = TEXT) -> str:
    """The most useful single line of a traceback: the last non-empty one."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    return (lines[-1] if lines else "")[:limit]


def list_sites(sites_path: str) -> list[str]:
    try:
        names = sorted(os.listdir(sites_path))
    except OSError:
        return []
    return [n for n in names if not n.startswith(".") and os.path.isfile(os.path.join(sites_path, n, "site_config.json"))]


def job_meta(job, queue_name: str, now: datetime) -> dict:
    kwargs = getattr(job, "kwargs", None) or {}
    started = getattr(job, "started_at", None)
    if started is not None and started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    exc = getattr(job, "exc_info", None)
    if not exc:
        try:
            res = job.latest_result()
            exc = getattr(res, "exc_string", None)
        except Exception:  # noqa: BLE001 - older/newer rq
            exc = None
    return {
        "id": str(getattr(job, "id", ""))[:64],
        "queue": queue_name,
        "method": str(kwargs.get("method") or kwargs.get("job_name") or getattr(job, "func_name", ""))[:200],
        "site": str(kwargs.get("site") or "")[:255],
        "enqueued_at": _iso(getattr(job, "enqueued_at", None)),
        "started_at": _iso(started),
        "ended_at": _iso(getattr(job, "ended_at", None)),
        "running_seconds": int((now - started).total_seconds()) if started else None,
        "error": last_line(exc),
    }


def site_info(frappe, now: datetime) -> dict:
    tz, tz_name = site_zone(frappe)
    local_now = now.astimezone(tz).replace(tzinfo=None)  # what the site's DB timestamps are in
    out: dict = {"errors": [], "time_zone": tz_name}
    try:
        installed = list(frappe.get_installed_apps())
        versions = {}
        try:
            from frappe.utils.change_log import get_versions
            versions = get_versions() or {}
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"versions: {exc}")
        out["apps"] = [{"app": a, "version": str((versions.get(a) or {}).get("version") or ""),
                        "branch": str((versions.get(a) or {}).get("branch") or "")} for a in installed]
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"apps: {exc}")
    try:
        from frappe.utils.scheduler import is_scheduler_disabled, is_scheduler_inactive
        last = frappe.db.sql("select max(last_execution) from `tabScheduled Job Type` where stopped = 0")[0][0]
        out["scheduler"] = {"disabled": bool(is_scheduler_disabled()), "inactive": bool(is_scheduler_inactive()),
                            "last_run_at": _iso(last, tz), "maintenance_mode": bool(frappe.conf.get("maintenance_mode")),
                            "paused": bool(frappe.conf.get("pause_scheduler"))}
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"scheduler: {exc}")
    try:
        hour, day = local_now - timedelta(hours=1), local_now - timedelta(days=1)
        latest = frappe.get_all("Error Log", fields=["name", "creation", "method", "error"], order_by="creation desc", limit=5)
        out["error_log"] = {
            "last_hour": frappe.db.count("Error Log", {"creation": [">=", hour]}),
            "last_day": frappe.db.count("Error Log", {"creation": [">=", day]}),
            "latest": [{"name": str(e.name)[:64], "at": _iso(e.creation, tz), "method": str(e.method or "")[:200],
                        "error": last_line(e.error)} for e in latest],
        }
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"error_log: {exc}")
    try:
        day = local_now - timedelta(days=1)
        failed = frappe.get_all("Scheduled Job Log", filters={"status": "Failed", "creation": [">=", day]},
                                fields=["scheduled_job_type", "creation", "details"], order_by="creation desc", limit=5)
        out["scheduled_job_failures"] = {
            "last_day": frappe.db.count("Scheduled Job Log", {"status": "Failed", "creation": [">=", day]}),
            "latest": [{"job": str(f.scheduled_job_type)[:200], "at": _iso(f.creation, tz), "error": last_line(f.details)} for f in failed],
        }
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"scheduled_jobs: {exc}")
    try:  # Phase 21: the client dashboard's users and storage (counts and sizes only)
        month = local_now - timedelta(days=30)
        system = {"enabled": 1, "user_type": "System User", "name": ["not in", ["Administrator", "Guest"]]}
        usage = {"users": frappe.db.count("User", system),
                 "active_users_30d": frappe.db.count("User", {**system, "last_active": [">=", month]})}
        row = frappe.db.sql("select coalesce(sum(data_length + index_length), 0) from information_schema.tables "
                            "where table_schema = %s", (frappe.conf.db_name,))
        usage["db_bytes"] = int(row[0][0] or 0)
        usage["files_bytes"] = sum(_dir_bytes(frappe.get_site_path(*p)) for p in (("public", "files"), ("private", "files")))
        out["usage"] = usage
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"usage: {exc}")
    return out


def _dir_bytes(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def rq_info(conn, now: datetime) -> dict:
    from rq import Queue, Worker
    from rq.registry import FailedJobRegistry, StartedJobRegistry

    out: dict = {"queues": [], "workers": [], "failed_jobs": [], "long_running": []}
    for q in Queue.all(connection=conn):
        started, failed = StartedJobRegistry(queue=q), FailedJobRegistry(queue=q)
        out["queues"].append({"name": q.name, "queued": q.count, "running": started.count, "failed": failed.count})
        for jid in started.get_job_ids()[:100]:
            job = q.fetch_job(jid)
            if job is not None:
                meta = job_meta(job, q.name, now)
                if (meta["running_seconds"] or 0) >= LONG_RUNNING_SECONDS:
                    out["long_running"].append(meta)
        for jid in failed.get_job_ids(0, MAX_ITEMS - 1):
            job = q.fetch_job(jid)
            if job is not None:
                out["failed_jobs"].append(job_meta(job, q.name, now))
    for w in Worker.all(connection=conn):
        job = w.get_current_job()
        hb = getattr(w, "last_heartbeat", None)
        out["workers"].append({
            "name": str(w.name)[:200], "state": str(w.get_state()), "queues": [q.name for q in w.queues],
            "current_job": job_meta(job, "", now)["method"] if job else None,
            "last_heartbeat": _iso(hb), "successful_jobs": getattr(w, "successful_job_count", None),
            "failed_jobs": getattr(w, "failed_job_count", None),
        })
    out["failed_jobs"] = sorted(out["failed_jobs"], key=lambda j: j["ended_at"] or "", reverse=True)[:MAX_ITEMS]
    out["long_running"] = sorted(out["long_running"], key=lambda j: -(j["running_seconds"] or 0))[:MAX_ITEMS]
    return out


def backup_sections(sites: list[dict]) -> None:
    """Add each site's backups. lp_backup_check.py sits next to this script and verifies them hourly."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import lp_backup_check as checker

        folder = checker.state_dir(BENCH)
        state, last_run = checker.read_json(folder / "backup_check.json"), checker.read_json(folder / "last_backup.json")
    except Exception as exc:  # noqa: BLE001 - backups must not hide the rest of the report
        for entry in sites:
            entry.setdefault("errors", []).append(f"backups: {last_line(exc)}")
        return
    for entry in sites:
        try:
            entry["backups"] = checker.site_section(BENCH, entry["site"], state, last_run)
        except Exception as exc:  # noqa: BLE001
            entry.setdefault("errors", []).append(f"backups: {last_line(exc)}")


def main(now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    sites_path = os.path.join(BENCH, "sites")
    os.chdir(sites_path)
    out: dict = {"probe_version": VERSION, "collected_at": _iso(now), "sites": [], "errors": []}
    import frappe  # the bench's frappe, from its own Python

    for site in list_sites(sites_path):
        entry = {"site": site}
        try:
            frappe.init(site=site, sites_path=sites_path)
            frappe.connect()
            entry.update(site_info(frappe, now))
        except Exception as exc:  # noqa: BLE001 - one broken site must not hide the others
            entry["errors"] = [f"connect: {last_line(exc)}"]
        finally:
            try:
                frappe.destroy()
            except Exception:  # noqa: BLE001
                pass
        out["sites"].append(entry)
    backup_sections(out["sites"])

    if out["sites"]:
        try:
            frappe.init(site=out["sites"][0]["site"], sites_path=sites_path)
            from frappe.utils.background_jobs import get_redis_conn
            out.update(rq_info(get_redis_conn(), now))
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"rq: {last_line(exc)}")
        finally:
            try:
                frappe.destroy()
            except Exception:  # noqa: BLE001
                pass
    else:
        out["errors"].append(f"no sites found in {sites_path}")
    print(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
