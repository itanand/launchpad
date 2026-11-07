#!/usr/bin/python3
"""Launchpad backup checker. Installed by Ansible (role: monitoring); do not edit here.

Run hourly from the frappe user's cron, at low priority, on the primary app server. Reading a whole
backup can take a long time, so this runs apart from the Frappe probe, which only has to read the
result. For every site on the bench it:

1. Verifies the newest database, public files, private files and site config backups. A file already
   verified with the same size and modification time isn't read again.
2. Lists the offsite copies in S3 (site with Launchpad's backup configuration only), using the keys
   in /etc/launchpad/backup.json, and compares them with the local files.
3. Writes the result to ~/.launchpad/backup_check.json.

It only reads backups and never stores what's in them. In particular site_config_backup holds the
database password, so that file is only parsed to prove it's valid JSON.

The Frappe probe imports this module for `site_section`, so the top level uses the standard library
only and has no side effects. boto3 is imported only when S3 is configured.
"""

# Existing client servers may still run Python 3.8 (Ubuntu 20.04): keep annotations lazy.
from __future__ import annotations

import gzip
import json
import os
import re
import sys
import tarfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

VERSION = "1.0.0"
BENCH = os.environ.get("LP_BENCH_PATH", "/home/frappe/frappe-bench")
BACKUP_CONFIG = os.environ.get("LP_BACKUP_CONFIG", "/etc/launchpad/backup.json")
MAX_FILES = 60
CHUNK = 1024 * 1024
TEXT = 300

# Frappe's names (frappe/utils/backups.py), after <date>-<site slug>:
#   -database.sql.gz, -partial-database.sql.gz, -database-enc.sql.gz, -files.tar, -files.tgz,
#   -private-files.tar, -site_config_backup.json. Anchored at the end, so a site named
#   "my-files.example.com" can't confuse it.
_NAME = re.compile(
    r"-(?P<partial>partial-)?(?P<kind>private-files|files|database|site_config_backup)(?P<enc>-enc)?"
    r"\.(?:sql\.gz|sql|tar\.gz|tar|tgz|json)(?P<gpg>\.gpg)?$"
)
KINDS = {"database": "database", "files": "public_files", "private-files": "private_files", "site_config_backup": "config"}
_CREATE = re.compile(rb"\nCREATE TABLE `([^`\n]{1,64})`")
REQUIRED_TABLES = {b"tabDocType", b"tabUser"}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def classify(name: str) -> dict | None:
    """What a backup file is from its name. None if it isn't one."""
    m = _NAME.search(name)
    if not m:
        return None
    return {"kind": KINDS[m["kind"]], "partial": bool(m["partial"]), "encrypted": bool(m["enc"] or m["gpg"])}


def state_dir(bench: str = BENCH) -> Path:
    return Path(bench).parent / ".launchpad"


def list_sites(bench: str = BENCH) -> list[str]:
    sites = Path(bench) / "sites"
    try:
        return sorted(p.name for p in sites.iterdir() if not p.name.startswith(".") and (p / "site_config.json").is_file())
    except OSError:
        return []


def backup_dir(bench: str, site: str) -> Path:
    return Path(bench) / "sites" / site / "private" / "backups"


def list_backups(directory: Path) -> list[dict]:
    """Backup files in a directory, newest first."""
    out = []
    try:
        entries = list(directory.iterdir())
    except OSError:
        return out
    for p in entries:
        info = classify(p.name)
        if info is None:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        out.append({"name": p.name, "bytes": st.st_size, "mtime": st.st_mtime, **info})
    return sorted(out, key=lambda f: -f["mtime"])


def newest(files: list[dict], kind: str) -> dict | None:
    """The newest complete backup of a kind. A partial database backup can't restore the site."""
    return next((f for f in files if f["kind"] == kind and not f["partial"]), None)


# --------------------------------------------------------------------------- integrity


def _result(status: str, detail: str = "", **stats) -> dict:
    return {"status": status, "detail": detail[:TEXT], **stats}


def verify_database(path: Path) -> dict:
    """Read the whole dump. gzip's CRC catches corruption and truncation; the tables catch an empty or wrong dump."""
    opener = gzip.open if path.name.endswith(".gz") else open
    total = tables = 0
    found: set[bytes] = set()
    tail = b""
    try:
        with opener(path, "rb") as f:
            while True:
                chunk = f.read(CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                buf = tail + chunk
                for m in _CREATE.finditer(buf):
                    if m.end() > len(tail):  # a match wholly inside the tail was counted last time
                        tables += 1
                        if m[1] in REQUIRED_TABLES:
                            found.add(m[1])
                tail = buf[-2048:]
    except (OSError, EOFError, zlib.error) as exc:
        return _result("failed", f"Can't read the dump: {exc}")
    stats = {"uncompressed_bytes": total, "tables": tables}
    if not total:
        return _result("failed", "The dump is empty", **stats)
    missing = sorted(t.decode() for t in REQUIRED_TABLES - found)
    if missing:
        return _result("failed", f"The dump has no {', '.join(missing)} table, so it can't restore a Frappe site", **stats)
    if b"Dump completed" not in tail:
        return _result("warn", "The dump has no completion marker, so it may have stopped early", **stats)
    return _result("ok", f"{tables} tables, dump complete", **stats)


def verify_tar(path: Path) -> dict:
    files = size = 0
    try:
        with tarfile.open(path, "r:*") as tar:
            for member in tar:
                if member.isreg():
                    files += 1
                    size += member.size
    except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
        return _result("failed", f"Can't read the archive: {exc}")
    return _result("ok", f"{files} files", files=files, uncompressed_bytes=size)


def verify_config(path: Path) -> dict:
    """Only proves it's a JSON object: the contents include the database password."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _result("failed", f"Not valid JSON ({exc.__class__.__name__})")
    return _result("ok", "Valid JSON") if isinstance(data, dict) else _result("failed", "Not a JSON object")


def verify_file(directory: Path, entry: dict) -> dict:
    if entry["encrypted"]:
        return _result("skipped", "Encrypted, so Launchpad can't read it")
    path = directory / entry["name"]
    if entry["kind"] == "database":
        return verify_database(path)
    return verify_config(path) if entry["kind"] == "config" else verify_tar(path)


def verify_site(directory: Path, files: list[dict], known: dict, now: float) -> dict:
    """Verify the newest file of each kind. Results for files that are still present are kept."""
    present = {f["name"]: f for f in files}
    out = {name: r for name, r in known.items()
           if name in present and r.get("bytes") == present[name]["bytes"] and r.get("mtime") == present[name]["mtime"]}
    for kind in KINDS.values():
        entry = newest(files, kind)
        if entry and entry["name"] not in out:
            out[entry["name"]] = {**verify_file(directory, entry), "bytes": entry["bytes"], "mtime": entry["mtime"],
                                  "verified_at": iso(now)}
    return out


# --------------------------------------------------------------------------- offsite


def s3_objects(cfg: dict) -> list[dict]:
    import boto3  # python3-boto3 (apt), installed by the backups role

    s3 = boto3.client("s3", region_name=cfg.get("s3_region") or None, endpoint_url=cfg.get("s3_endpoint_url") or None,
                      aws_access_key_id=cfg["access_key_id"], aws_secret_access_key=cfg["secret_access_key"])
    out = []
    prefix = cfg["s3_prefix"].strip("/") + "/"
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=cfg["s3_bucket"], Prefix=prefix):
        out += [{"name": o["Key"].rsplit("/", 1)[-1], "bytes": o["Size"], "modified": o["LastModified"].timestamp()}
                for o in page.get("Contents", [])]
    return out


def read_backup_config(path: str = BACKUP_CONFIG) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def offsite_status(cfg: dict, site: str, files: list[dict], now: float, list_objects=s3_objects) -> dict:
    """What's really in the bucket, read from S3 rather than from what the backup script claims."""
    if cfg.get("site") != site or not (cfg.get("s3_bucket") and cfg.get("access_key_id") and cfg.get("secret_access_key")):
        return {"configured": False}
    out: dict = {"configured": True, "target": f"s3://{cfg['s3_bucket']}/{cfg.get('s3_prefix', '').strip('/')}/", "checked_at": iso(now)}
    try:
        objects = list_objects(cfg)
    except Exception as exc:  # noqa: BLE001 - no bucket, wrong keys, no network, no boto3: all mean "not confirmed"
        return {**out, "error": f"{exc.__class__.__name__}: {exc}"[:TEXT]}
    latest: dict[str, dict] = {}
    for o in objects:
        info = classify(o["name"])
        if info is None or info["partial"]:
            continue
        if info["kind"] not in latest or o["modified"] > latest[info["kind"]]["modified"]:
            latest[info["kind"]] = o
    local = {f["name"] for f in files}
    return {**out, "objects": len(objects), "bytes": sum(o["bytes"] for o in objects),
            "latest": {k: {"name": o["name"], "bytes": o["bytes"], "modified_at": iso(o["modified"])} for k, o in latest.items()},
            "files": {o["name"]: o["bytes"] for o in objects if o["name"] in local}}


# --------------------------------------------------------------------------- the probe's view


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _file_offsite(entry: dict, offsite: dict) -> str:
    if not offsite.get("configured"):
        return "not_configured"
    if "files" not in offsite:
        return "unknown"
    copied = offsite["files"].get(entry["name"])
    if copied is not None:
        return "confirmed" if copied == entry["bytes"] else "mismatch"
    # Listed before this file was written: the next check will say.
    checked = offsite.get("checked_at") or ""
    return "missing" if checked >= iso(entry["mtime"]) else "unknown"


def site_section(bench: str, site: str, state: dict, last_run: dict) -> dict:
    """One site's backups for the probe. Lists the files live, so age doesn't depend on the hourly check."""
    directory = backup_dir(bench, site)
    files = list_backups(directory)
    checked = (state.get("sites") or {}).get(site) or {}
    integrity, offsite = checked.get("integrity") or {}, checked.get("offsite") or {}
    out = []
    for f in files[:MAX_FILES]:
        r = integrity.get(f["name"]) or {}
        same = r.get("bytes") == f["bytes"] and r.get("mtime") == f["mtime"]
        entry = {"name": f["name"], "kind": f["kind"], "partial": f["partial"], "encrypted": f["encrypted"], "bytes": f["bytes"],
                 "taken_at": iso(f["mtime"]), "integrity": r.get("status", "pending") if same else "pending",
                 "offsite": _file_offsite(f, offsite)}
        if same:
            entry.update({k: r[k] for k in ("detail", "verified_at", "uncompressed_bytes", "tables", "files") if k in r})
        out.append(entry)
    section = {"files": out, "local_bytes": sum(f["bytes"] for f in files), "local_count": len(files),
               "checker": {"checked_at": state.get("checked_at"), "version": state.get("version")},
               "offsite": {k: v for k, v in offsite.items() if k != "files"}}
    if last_run.get("site") == site:
        section["last_run"] = {k: last_run.get(k) for k in ("ok", "started_at", "finished_at", "error", "s3")}
    return section


# --------------------------------------------------------------------------- main


def main(bench: str = BENCH, now: float | None = None) -> int:
    now = now if now is not None else datetime.now(timezone.utc).timestamp()
    folder = state_dir(bench)
    path = folder / "backup_check.json"
    previous = read_json(path).get("sites") or {}
    cfg = read_backup_config()
    sites = {}
    for site in list_sites(bench):
        directory = backup_dir(bench, site)
        files = list_backups(directory)
        sites[site] = {"integrity": verify_site(directory, files, (previous.get(site) or {}).get("integrity") or {}, now),
                       "offsite": offsite_status(cfg, site, files, now)}
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": VERSION, "checked_at": iso(now), "sites": sites}, indent=1), encoding="utf-8")
    tmp.replace(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
