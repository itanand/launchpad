"""Launchpad site facts. Installed by Ansible (role: site_migration); do not edit here.

Run with the bench's own Python from the bench's sites directory, as the bench user:

    cd <bench>/sites && ../env/bin/python /usr/local/lib/launchpad/lp_site_facts.py <site>

Prints one JSON line: installed apps and versions, the apps the bench has, record counts of key
DocTypes, file counts, database size, scheduler and maintenance state, and free disk space.
Launchpad compares these before and after a migration (backend/app/services/migration.py).
Contains no client data: only names, versions and counts. Changes nothing.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys

# Key DocTypes whose record counts must match after a migration. Missing ones (an app not installed) are skipped.
KEY_DOCTYPES = [
    "User", "Role", "DocType", "File", "Company", "Customer", "Supplier", "Item", "Address", "Contact",
    "Sales Order", "Sales Invoice", "Purchase Order", "Purchase Invoice", "Payment Entry", "Journal Entry",
    "GL Entry", "Stock Ledger Entry", "Delivery Note", "Purchase Receipt", "Employee", "Salary Slip",
    "Project", "Task", "Lead", "Opportunity", "Quotation", "Communication",
]


def count_files(path: str) -> int:
    total = 0
    for _root, _dirs, files in os.walk(path):
        total += len(files)
    return total


def git_branch(app_dir: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", app_dir, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=20)
        return r.stdout.strip() or None if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def git_commit(app_dir: str) -> str | None:
    try:
        r = subprocess.run(["git", "-C", app_dir, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20)
        return r.stdout.strip() or None if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def app_version(app: str) -> str | None:
    try:
        return str(getattr(importlib.import_module(app), "__version__", "") or "") or None
    except Exception:  # noqa: BLE001 — an app that doesn't import still gets listed
        return None


def bench_apps(bench: str) -> list[dict]:
    try:
        with open(os.path.join(bench, "sites", "apps.txt"), encoding="utf-8") as f:
            names = [n.strip() for n in f if n.strip()]
    except OSError:
        names = []
    out = []
    for name in names:
        d = os.path.join(bench, "apps", name)
        out.append({"app": name, "version": app_version(name), "branch": git_branch(d), "commit": git_commit(d)})
    return out


def main() -> int:
    site = sys.argv[1]
    sites = os.getcwd()
    bench = os.path.dirname(sites)
    out: dict = {"site": site, "bench_path": bench, "bench_apps": bench_apps(bench)}
    usage = shutil.disk_usage(bench)
    out["disk_free_bytes"] = usage.free
    site_dir = os.path.join(sites, site)
    out["site_exists"] = os.path.isfile(os.path.join(site_dir, "site_config.json"))
    if not out["site_exists"]:
        print(json.dumps(out))
        return 0
    out["files"] = {
        "public": count_files(os.path.join(site_dir, "public", "files")),
        "private": count_files(os.path.join(site_dir, "private", "files")),
    }
    try:
        import frappe  # noqa: PLC0415 — only importable inside the bench's environment
        from frappe.utils.scheduler import is_scheduler_disabled  # noqa: PLC0415

        frappe.init(site=site, sites_path=sites)
        frappe.connect()
        try:
            apps = frappe.get_installed_apps()
            out["apps"] = [{"app": a, "version": app_version(a)} for a in apps]
            out["frappe_version"] = app_version("frappe")
            counts = {}
            for dt in KEY_DOCTYPES:
                if frappe.db.table_exists(dt):
                    counts[dt] = int(frappe.db.count(dt))
            out["counts"] = counts
            row = frappe.db.sql(
                "select coalesce(sum(data_length + index_length), 0) from information_schema.tables where table_schema = %s",
                (frappe.conf.db_name,),
            )
            out["db_bytes"] = int(row[0][0] or 0)
            out["scheduler_enabled"] = not is_scheduler_disabled()
            out["maintenance_mode"] = bool(int(frappe.conf.get("maintenance_mode") or 0))
            out["encrypted"] = bool(frappe.conf.get("encryption_key"))
        finally:
            frappe.destroy()
    except Exception as exc:  # noqa: BLE001 — report what failed instead of a traceback
        out["error"] = f"{exc.__class__.__name__}: {str(exc)[:300]}"
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
