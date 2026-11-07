#!/usr/bin/python3
"""Launchpad restore test for one site. Installed by Ansible (role: restore_test); do not edit here.

Proves the newest backup can really be restored, without touching the live site:

1. Picks the newest full database backup, reads it fully, and checks there's enough disk.
2. Creates a scratch database and a throwaway user that can only reach that database, then imports the
   dump as that user. Even a dump containing `USE <live database>` can't change the live site.
3. Compares the tables with the dump and the live site, and checks the core Frappe data is there.
4. Drops the scratch database and user, then unpacks the public and private file archives into a
   private scratch directory and compares the file counts, then deletes them.

Scratch things left by a killed run are removed at the start of the next run.

Configuration is a JSON object on stdin (it holds the MariaDB root password): site, bench_path, db_host,
db_login_scope, db_root_password, token, db_free_bytes. Prints one JSON line of facts, which Launchpad
judges (backend/app/services/restore_test.py). Contains no client data: only counts and file names.
"""

# Existing client servers may still run Python 3.8 (Ubuntu 20.04): keep annotations lazy.
from __future__ import annotations

import gzip
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lp_backup_check as checker  # noqa: E402

SCRATCH_PREFIX = "lp_rt_"
GIB = 1024**3
CHUNK = 1024 * 1024
TEXT = 500
_SCRATCH = re.compile(r"^lp_rt_[a-f0-9]{6,32}$")
_DB_NAME = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_HOST = re.compile(r"^[A-Za-z0-9_.:%-]{1,255}$")


def required_db_bytes(uncompressed: int) -> int:
    """InnoDB tables with indexes can take more room than the dump's text."""
    return int(uncompressed * 1.5) + GIB


def required_file_bytes(entry: dict) -> int:
    """A .tar unpacks to about its size; a .tgz can be several times bigger."""
    return entry["bytes"] * (3 if entry["name"].endswith((".tgz", ".tar.gz")) else 1) + GIB


class MariaDb:
    """The MariaDB client, with the password in a private options file rather than on the command line."""

    def __init__(self, folder: str, host: str, user: str, password: str):
        self.options = os.path.join(folder, f"{user}.cnf")
        fd = os.open(self.options, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            value = password.replace("\\", "\\\\").replace('"', '\\"')
            f.write(f'[client]\nuser="{user}"\npassword="{value}"\nhost="{host}"\n')
        self.binary = shutil.which("mariadb") or shutil.which("mysql") or "mariadb"

    def _argv(self, *args: str) -> list[str]:
        return [self.binary, f"--defaults-extra-file={self.options}", *args]

    def query(self, sql: str) -> list[list[str]]:
        r = subprocess.run(self._argv("-N", "-B", "-e", sql), capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip()[-TEXT:] or f"mariadb exited {r.returncode}")
        return [ln.split("\t") for ln in r.stdout.splitlines()]

    def load(self, database: str, dump: Path) -> None:
        """Stream the dump in at low priority. No --force: the first error stops the import."""
        with tempfile.TemporaryFile() as err:
            argv = ["nice", "-n", "19", *self._argv("--max-allowed-packet=1G", database)]
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stderr=err)
            opener = gzip.open if dump.name.endswith(".gz") else open
            try:
                with opener(dump, "rb") as f:
                    while True:
                        chunk = f.read(CHUNK)
                        if not chunk:
                            break
                        proc.stdin.write(chunk)
                proc.stdin.close()
            except BrokenPipeError:
                pass  # the client stopped; its error is what matters
            except BaseException:
                proc.kill()  # or it waits on stdin, holding locks that would block the cleanup
                proc.wait()
                raise
            rc = proc.wait()
            if rc != 0:
                err.seek(0)
                raise RuntimeError(err.read().decode("utf-8", "replace").strip()[-TEXT:] or f"mariadb exited {rc}")


def clean_database(root) -> list[str]:
    """Drop every scratch database and user, and nothing else: each name must match the scratch pattern."""
    removed = []
    for (name, *_) in root.query(r"SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE 'lp\_rt\_%'"):
        if _SCRATCH.match(name):
            root.query(f"DROP DATABASE IF EXISTS `{name}`")
            removed.append(name)
    for row in root.query(r"SELECT user, host FROM mysql.user WHERE user LIKE 'lp\_rt\_%'"):
        if len(row) == 2 and _SCRATCH.match(row[0]) and _HOST.match(row[1]):
            root.query(f"DROP USER IF EXISTS '{row[0]}'@'{row[1]}'")
            removed.append(row[0])
    return removed


def clean_folders(root_dir: Path) -> None:
    for p in root_dir.glob("restore_test_*"):
        shutil.rmtree(p, ignore_errors=True)


def _count(root, sql: str) -> int:
    rows = root.query(sql)
    return int(rows[0][0]) if rows and rows[0] and rows[0][0].isdigit() else 0


def restored_facts(root, scratch: str) -> dict:
    names = {r[0] for r in root.query(f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{scratch}'") if r}
    facts: dict = {"tables": len(names), "doctypes": 0, "users": 0, "administrator": False, "apps": []}
    if "tabDocType" in names:
        facts["doctypes"] = _count(root, f"SELECT COUNT(*) FROM `{scratch}`.`tabDocType`")
    if "tabUser" in names:
        facts["users"] = _count(root, f"SELECT COUNT(*) FROM `{scratch}`.`tabUser`")
        facts["administrator"] = _count(root, f"SELECT COUNT(*) FROM `{scratch}`.`tabUser` WHERE name = 'Administrator'") > 0
    if "tabInstalled Application" in names:
        facts["apps"] = [{"app": r[0], "version": r[1] if len(r) > 1 else ""} for r in root.query(
            f"SELECT app_name, app_version FROM `{scratch}`.`tabInstalled Application` ORDER BY app_name")][:60]
    return facts


def live_table_count(root, bench: Path, site: str) -> int | None:
    """Tables in the live database, for comparison. Reads metadata only."""
    name = checker.read_json(bench / "sites" / site / "site_config.json").get("db_name") or ""
    if not _DB_NAME.match(str(name)):
        return None
    return _count(root, f"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = '{name}'")


def extract_files(directory: Path, entry: dict, work: Path) -> dict:
    """Unpack an archive and compare what landed on disk with what the archive lists."""
    started = time.monotonic()
    out = {"name": entry["name"], "bytes": entry["bytes"]}
    if entry["encrypted"]:
        return {**out, "status": "skipped", "detail": "Encrypted, so Launchpad can't unpack it"}
    needed, free = required_file_bytes(entry), shutil.disk_usage(work).free
    if free < needed:
        return {**out, "status": "skipped", "detail": f"Needs {needed // GIB} GB free, {free // GIB} GB available"}
    target = Path(tempfile.mkdtemp(prefix="files_", dir=work))
    path = directory / entry["name"]
    try:
        listed = subprocess.run(["tar", "-tf", str(path)], capture_output=True, text=True, timeout=6 * 3600)
        if listed.returncode != 0:
            return {**out, "status": "failed", "detail": listed.stderr.strip()[-TEXT:]}
        expected = sum(1 for ln in listed.stdout.splitlines() if ln and not ln.endswith("/"))
        r = subprocess.run(["nice", "-n", "19", "tar", "-xf", str(path), "-C", str(target), "--no-same-owner", "--no-same-permissions"],
                           capture_output=True, text=True, timeout=6 * 3600)
        if r.returncode != 0:
            return {**out, "status": "failed", "detail": r.stderr.strip()[-TEXT:]}
        found = sum(len(names) for _, _, names in os.walk(target))
        status = "ok" if found == expected else "failed"
        return {**out, "status": status, "files": found, "expected": expected, "seconds": round(time.monotonic() - started),
                "detail": "" if status == "ok" else f"Unpacked {found} of {expected} files"}
    finally:
        shutil.rmtree(target, ignore_errors=True)


def run(cfg: dict, db_class=MariaDb) -> dict:
    site, bench = str(cfg["site"]), Path(cfg["bench_path"])
    token = str(cfg["token"])
    scratch = SCRATCH_PREFIX + token
    report: dict = {"site": site, "scratch": scratch, "errors": []}
    if not _SCRATCH.match(scratch) or "/" in site or site.startswith("."):
        return {**report, "refused": "Bad restore test settings"}
    directory = checker.backup_dir(str(bench), site)
    files = checker.list_backups(directory)
    entry = checker.newest(files, "database")
    if entry is None:
        return {**report, "refused": f"No full database backup found in {directory}"}
    report["backup"] = {"name": entry["name"], "bytes": entry["bytes"], "taken_at": checker.iso(entry["mtime"])}
    if entry["encrypted"]:
        return {**report, "refused": "The newest database backup is encrypted, so Launchpad can't import it"}

    integrity = checker.verify_database(directory / entry["name"])
    report["integrity"] = integrity
    if integrity["status"] == "failed":
        return {**report, "refused": f"The backup is damaged: {integrity['detail']}"}
    needed, free = required_db_bytes(integrity["uncompressed_bytes"]), int(cfg.get("db_free_bytes") or 0)
    report["disk"] = {"db_free_bytes": free, "db_required_bytes": needed}
    if free < needed:
        return {**report, "refused": f"The database server needs {needed // GIB} GB free for this test and has {free // GIB} GB. Nothing was changed."}

    work_root = checker.state_dir(str(bench))
    work_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    clean_folders(work_root)
    work = Path(tempfile.mkdtemp(prefix="restore_test_", dir=work_root))
    root = db_class(str(work), cfg["db_host"], "root", cfg["db_root_password"])
    cleanup: dict = {"ok": False}
    try:
        report["swept"] = clean_database(root)
        password = secrets.token_hex(24)
        host = str(cfg.get("db_login_scope") or "localhost")
        if not _HOST.match(host):
            raise RuntimeError("Bad database login scope")
        root.query(f"CREATE DATABASE `{scratch}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        root.query(f"CREATE USER '{scratch}'@'{host}' IDENTIFIED BY '{password}'")
        root.query(f"GRANT ALL PRIVILEGES ON `{scratch}`.* TO '{scratch}'@'{host}'")

        started = time.monotonic()
        try:
            db_class(str(work), cfg["db_host"], scratch, password).load(scratch, directory / entry["name"])
            report["import"] = {"ok": True, "seconds": round(time.monotonic() - started)}
        except Exception as exc:  # noqa: BLE001 - reported, and the scratch database still gets dropped
            report["import"] = {"ok": False, "seconds": round(time.monotonic() - started), "error": str(exc)[-TEXT:]}
        if report["import"]["ok"]:
            report["restored"] = restored_facts(root, scratch)
            report["live_tables"] = live_table_count(root, bench, site)
        # Free the database's disk before unpacking files: on one server they share it.
        clean_database(root)
        report["files"] = {}
        for kind in ("public_files", "private_files"):
            archive = checker.newest(files, kind)
            report["files"][kind] = extract_files(directory, archive, work) if archive else {"status": "missing"}
    except Exception as exc:  # noqa: BLE001 - every failure has to reach the report
        report["errors"].append(f"{exc.__class__.__name__}: {exc}"[-TEXT:])
    finally:
        try:
            clean_database(root)
            cleanup["ok"] = True
        except Exception as exc:  # noqa: BLE001
            cleanup["error"] = str(exc)[-TEXT:]
        shutil.rmtree(work, ignore_errors=True)
        report["cleanup"] = cleanup
    return report


def main() -> int:
    print(json.dumps(run(json.loads(sys.stdin.read()))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
