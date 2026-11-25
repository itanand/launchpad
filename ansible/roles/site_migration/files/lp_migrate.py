#!/usr/bin/python3
"""Launchpad site migration helper. Installed by Ansible (role: site_migration); do not edit here.

Runs as the bench user with the system Python. The settings are one JSON object on stdin (they may hold
S3 keys), and the result is one JSON line on stdout. Actions:

  backup       `bench --site <site> backup --with-files`, then hard-link the new files into a private
               staging directory and record their sizes, SHA-256 checksums and archive member counts.
  s3_upload    upload the staged files to s3://<bucket>/<prefix>/ (the client's own bucket).
  s3_list      list backup files under an S3 prefix (read-only; used by the compatibility check).
  s3_download  download a backup set from S3 into the staging directory, newest file of each kind.
  verify       compare the staged files with a manifest (sizes and SHA-256).

Backups never pass through Launchpad: they go from server to server, or through the client's S3 bucket.
Output contains file names, sizes and checksums only, never file contents or keys.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time

KINDS = {
    "database": re.compile(r"-database\.sql(\.gz)?$"),
    "public": re.compile(r"-files\.(tar|tgz|tar\.gz)$"),
    "private": re.compile(r"-private-files\.(tar|tgz|tar\.gz)$"),
    "config": re.compile(r"-site_config_backup\.json$"),
}
SUMMARY = re.compile(r"^\s*(Config|Database|Public|Private)\s*:\s*(\S+)", re.M)
SUMMARY_KIND = {"Config": "config", "Database": "database", "Public": "public", "Private": "private"}
CHUNK = 1024 * 1024


def kind_of(name: str) -> str | None:
    # "-private-files" also ends like "-files": test private first.
    for kind in ("private", "database", "config", "public"):
        if KINDS[kind].search(name):
            return kind
    return None


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def members(path: str) -> int | None:
    if not re.search(r"\.(tar|tgz|tar\.gz)$", path):
        return None
    try:
        with tarfile.open(path) as t:
            return sum(1 for m in t if m.isfile())
    except (tarfile.TarError, OSError):
        return None


def describe(path: str, kind: str) -> dict:
    return {"kind": kind, "name": os.path.basename(path), "bytes": os.path.getsize(path), "sha256": sha256(path),
            "members": members(path)}


def make_staging(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def stage(src: str, staging: str) -> str:
    dest = os.path.join(staging, os.path.basename(src))
    if os.path.exists(dest):
        os.remove(dest)
    try:
        os.link(src, dest)  # same disk: no extra space
    except OSError:
        shutil.copy2(src, dest)
    os.chmod(dest, 0o600)
    return dest


def newest_by_kind(paths: list[str], since: float = 0) -> dict[str, str]:
    out: dict[str, tuple[float, str]] = {}
    for p in paths:
        k = kind_of(os.path.basename(p))
        if not k:
            continue
        m = os.path.getmtime(p)
        if m >= since and (k not in out or m > out[k][0]):
            out[k] = (m, p)
    return {k: v[1] for k, v in out.items()}


def backup(cfg: dict) -> dict:
    bench, site, staging = cfg["bench_path"], cfg["site"], cfg["staging"]
    started = time.time() - 5
    r = subprocess.run(["bench", "--site", site, "backup", "--with-files"], cwd=bench, capture_output=True, text=True, timeout=6 * 3600)
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout).strip()[-800:] or f"bench backup exited {r.returncode}"}
    sites = os.path.join(bench, "sites")
    found: dict[str, str] = {}
    for label, rel in SUMMARY.findall(r.stdout):
        p = os.path.normpath(os.path.join(sites, rel))
        if os.path.isfile(p):
            found[SUMMARY_KIND[label]] = p
    if "database" not in found:  # older benches print a different summary: take the newest files instead
        folder = os.path.join(sites, site, "private", "backups")
        found = newest_by_kind([os.path.join(folder, n) for n in os.listdir(folder)], since=started)
    if "database" not in found:
        return {"ok": False, "error": "bench backup finished but no new database backup was found"}
    make_staging(staging)
    files = [describe(stage(p, staging), k) for k, p in sorted(found.items())]
    return {"ok": True, "staging": staging, "files": files}


def s3_client(cfg: dict):
    import boto3  # python3-boto3 (apt)

    return boto3.client("s3", region_name=cfg.get("region") or None, endpoint_url=cfg.get("endpoint_url") or None,
                        aws_access_key_id=cfg["access_key_id"], aws_secret_access_key=cfg["secret_access_key"])


def s3_upload(cfg: dict) -> dict:
    s3 = s3_client(cfg)
    prefix = cfg["prefix"].strip("/")
    for f in cfg["files"]:
        s3.upload_file(os.path.join(cfg["staging"], f["name"]), cfg["bucket"], f"{prefix}/{f['name']}")
    return {"ok": True, "uploaded": len(cfg["files"]), "location": f"s3://{cfg['bucket']}/{prefix}/"}


def s3_objects(cfg: dict) -> list[dict]:
    s3 = s3_client(cfg)
    prefix = cfg["prefix"].strip("/") + "/"
    objs = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=cfg["bucket"], Prefix=prefix):
        objs += page.get("Contents", [])
    return objs


def pick_set(objs: list[dict], names: list[str] | None) -> dict[str, dict]:
    """The named files, else the newest object of each kind."""
    if names:
        by_name = {o["Key"].rsplit("/", 1)[-1]: o for o in objs}
        return {kind_of(n) or n: by_name[n] for n in names if n in by_name}
    out: dict[str, dict] = {}
    for o in objs:
        k = kind_of(o["Key"].rsplit("/", 1)[-1])
        if k and (k not in out or o["LastModified"] > out[k]["LastModified"]):
            out[k] = o
    return out


def s3_list(cfg: dict) -> dict:
    chosen = pick_set(s3_objects(cfg), cfg.get("names"))
    return {"ok": "database" in chosen, "files": [
        {"kind": k, "name": o["Key"].rsplit("/", 1)[-1], "bytes": int(o["Size"]), "modified": o["LastModified"].isoformat()}
        for k, o in sorted(chosen.items())],
        **({} if "database" in chosen else {"error": "No database backup (…-database.sql.gz) under that S3 prefix"})}


def s3_download(cfg: dict) -> dict:
    s3 = s3_client(cfg)
    names = [f["name"] for f in cfg.get("files") or []] or cfg.get("names")
    chosen = pick_set(s3_objects(cfg), names)
    if "database" not in chosen:
        return {"ok": False, "error": "No database backup found under the S3 prefix"}
    make_staging(cfg["staging"])
    files = []
    for k, o in sorted(chosen.items()):
        dest = os.path.join(cfg["staging"], o["Key"].rsplit("/", 1)[-1])
        s3.download_file(cfg["bucket"], o["Key"], dest)
        os.chmod(dest, 0o600)
        files.append(describe(dest, k))
    return {"ok": True, "staging": cfg["staging"], "files": files}


def verify(cfg: dict) -> dict:
    problems = []
    files = []
    for f in cfg["files"]:
        p = os.path.join(cfg["staging"], f["name"])
        if not os.path.isfile(p):
            problems.append(f"{f['name']}: missing on the target")
            continue
        d = describe(p, f["kind"])
        files.append(d)
        if d["bytes"] != f["bytes"]:
            problems.append(f"{f['name']}: {d['bytes']} bytes on the target, {f['bytes']} on the source")
        elif f.get("sha256") and d["sha256"] != f["sha256"]:
            problems.append(f"{f['name']}: checksum differs from the source")
    return {"ok": not problems, "problems": problems, "files": files}


ACTIONS = {"backup": backup, "s3_upload": s3_upload, "s3_list": s3_list, "s3_download": s3_download, "verify": verify}


def main() -> int:
    cfg = json.loads(sys.stdin.read() or "{}")
    action = ACTIONS.get(cfg.get("action"))
    if action is None:
        print(json.dumps({"ok": False, "error": f"unknown action {cfg.get('action')!r}"}))
        return 2
    try:
        out = action(cfg)
    except Exception as exc:  # noqa: BLE001 — report, don't traceback (the traceback could echo settings)
        out = {"ok": False, "error": f"{exc.__class__.__name__}: {str(exc)[:500]}"}
    print(json.dumps(out, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
