#!/usr/bin/python3
"""Launchpad backup for one Frappe site. Installed by Ansible (role: backups); do not edit here.

1. `bench --site <site> backup --with-files`
2. Upload the new files to S3 (or S3-compatible storage) under <prefix>/YYYY/MM/DD/
3. Delete S3 objects under <prefix>/ older than `retention_days`
4. Delete local backups older than `local_retention_days`
5. Write a JSON status file that Launchpad's verification reads

Runs as the frappe user from cron. Configuration: /etc/launchpad/backup.json (mode 0600).
Exit code 0 only when the backup (and the upload, if S3 is configured) succeeded.
"""

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

CONFIG = Path(os.environ.get("LP_BACKUP_CONFIG", "/etc/launchpad/backup.json"))


def iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds")


def s3_client(cfg: dict):
    import boto3  # python3-boto3 (apt)

    return boto3.client(
        "s3",
        region_name=cfg.get("s3_region") or None,
        endpoint_url=cfg.get("s3_endpoint_url") or None,
        aws_access_key_id=cfg["access_key_id"],
        aws_secret_access_key=cfg["secret_access_key"],
    )


def upload(cfg: dict, files: list[Path], now: float) -> str:
    s3 = s3_client(cfg)
    bucket, prefix = cfg["s3_bucket"], cfg["s3_prefix"].strip("/")
    day = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y/%m/%d")
    for f in files:
        s3.upload_file(str(f), bucket, f"{prefix}/{day}/{f.name}")

    cutoff = dt.datetime.fromtimestamp(now, dt.timezone.utc) - dt.timedelta(days=int(cfg["retention_days"]))
    old = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "/"):
        old += [{"Key": o["Key"]} for o in page.get("Contents", []) if o["LastModified"] < cutoff]
    for i in range(0, len(old), 1000):
        s3.delete_objects(Bucket=bucket, Delete={"Objects": old[i : i + 1000], "Quiet": True})
    return f"uploaded {len(files)} file(s) to s3://{bucket}/{prefix}/{day}/; removed {len(old)} older than {cfg['retention_days']} days"


def prune_local(backup_dir: Path, days: int, now: float) -> int:
    removed = 0
    for p in backup_dir.iterdir():
        if p.is_file() and now - p.stat().st_mtime > days * 86400:
            p.unlink()
            removed += 1
    return removed


def main() -> int:
    cfg = json.loads(CONFIG.read_text())
    bench, site = Path(cfg["bench_path"]), cfg["site"]
    status_file = Path(cfg["status_file"])
    started = time.time()
    status = {"started_at": iso(started), "ok": False, "site": site, "files": [], "s3": "not configured"}
    try:
        env = dict(os.environ, PATH="/usr/local/bin:/usr/bin:/bin")
        r = subprocess.run(
            ["bench", "--site", site, "backup", "--with-files"],
            cwd=bench, env=env, capture_output=True, text=True, timeout=6 * 3600,
        )
        if r.returncode != 0:
            raise RuntimeError("bench backup failed: " + (r.stderr or r.stdout)[-1500:])
        backup_dir = bench / "sites" / site / "private" / "backups"
        new = sorted(p for p in backup_dir.iterdir() if p.is_file() and p.stat().st_mtime >= started - 5)
        if not new:
            raise RuntimeError(f"bench backup wrote no files to {backup_dir}")
        status["files"] = [{"name": p.name, "bytes": p.stat().st_size} for p in new]
        if cfg.get("s3_bucket") and cfg.get("access_key_id") and cfg.get("secret_access_key"):
            status["s3"] = upload(cfg, new, started)
        status["local_pruned"] = prune_local(backup_dir, int(cfg["local_retention_days"]), started)
        status["ok"] = True
    except Exception as exc:  # noqa: BLE001 - the status file must record every failure
        status["error"] = str(exc)[-2000:]
    status["finished_at"] = iso(time.time())

    status_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = status_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, indent=2))
    tmp.replace(status_file)
    print(json.dumps(status))
    return 0 if status["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
