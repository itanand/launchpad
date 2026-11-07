"""Backup intelligence (Phase 10): what the Frappe probe and backup checker report, stored and judged.

The hourly checker (ansible/roles/monitoring/files/lp_backup_check.py) verifies the newest backups and
lists the S3 copies. The probe lists the backup files every probe interval and reports both. All of it
works for any backup in Frappe's folder, whether Launchpad's cron or someone else made it.

Health rules (fixed here; configurable thresholds come with "Alerts and incidents"):
- Age of the newest database, public and private files backup, and of the newest offsite copy, by the
  deployment's schedule: twice daily warn > 13 h, fail > 26 h; daily warn > 26 h, fail > 50 h; weekly
  warn > 8 days, fail > 15 days.
- None found: fail, or warn when backups are switched off for the deployment. An empty file: fail.
- Integrity of the newest of each kind: a failed read fails, a missing completion marker or an encrypted
  file warns, and a file still unchecked after 3 h warns.
- Size: warn if the newest database backup is under half the size of the one before.
- Offsite: warn if not configured; fail if S3 can't be read or a copy differs in size from the local file.
- Launchpad's last backup run: fail if it failed.
- Restore test: fail if the last one failed; warn if over 90 days old; "no data" if never run.

All text from the servers passes the log masker before it's stored.
"""

import uuid
from datetime import datetime, timedelta

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import Deployment
from app.models.base import utcnow
from app.models.frappe_monitoring import FrappeBackup, FrappeSite
from app.services.frappe_monitoring import FAIL, OK, UNKNOWN, WARN, _aware, _int, _parse, _t, check, overall

KINDS = {"database": "Database backup", "public_files": "Public files backup", "private_files": "Private files backup"}
AGE_LIMITS = {"twice_daily": (timedelta(hours=13), timedelta(hours=26)), "daily": (timedelta(hours=26), timedelta(hours=50)),
              "weekly": (timedelta(days=8), timedelta(days=15))}
INTEGRITY = ("pending", "ok", "warn", "failed", "skipped")
OFFSITE = ("not_configured", "unknown", "confirmed", "missing", "mismatch")
UNCHECKED_GRACE = timedelta(hours=3)
CHECKER_STALE = timedelta(hours=3)
RESTORE_STALE = timedelta(days=90)
SHRINK_RATIO = 0.5
HISTORY = 30


class BackupFile(BaseModel):
    name: str = Field(max_length=255)
    kind: str = Field(max_length=16)
    partial: bool = False
    encrypted: bool = False
    bytes: int = Field(default=0, ge=0)
    taken_at: datetime
    integrity: str = "pending"
    detail: str = ""
    verified_at: datetime | None = None
    uncompressed_bytes: int | None = None
    tables: int | None = None
    files: int | None = None
    offsite: str = "unknown"


class BackupReport(BaseModel):
    files: list[BackupFile] = Field(default_factory=list, max_length=100)
    local_bytes: int = 0
    local_count: int = 0
    checker: dict = Field(default_factory=dict)
    offsite: dict = Field(default_factory=dict)
    last_run: dict = Field(default_factory=dict)


def _offsite(o: dict) -> dict:
    if not o:
        return {}
    latest = {_t(k, 16): {"name": _t(v.get("name"), 255), "bytes": _int(v.get("bytes")), "modified_at": _t(v.get("modified_at"), 40)}
              for k, v in list((o.get("latest") or {}).items())[:4] if isinstance(v, dict)}
    return {"configured": bool(o.get("configured")), "target": _t(o.get("target"), 300), "checked_at": _t(o.get("checked_at"), 40) or None,
            "objects": _int(o.get("objects")), "bytes": _int(o.get("bytes")), "latest": latest, "error": _t(o.get("error")) or None}


def _last_run(r: dict) -> dict:
    if not r:
        return {}
    return {"ok": bool(r.get("ok")), "started_at": _t(r.get("started_at"), 40) or None, "finished_at": _t(r.get("finished_at"), 40) or None,
            "error": _t(r.get("error")) or None, "s3": _t(r.get("s3"))}


def ingest_site(db: Session, site: FrappeSite, raw: dict, now: datetime | None = None) -> None:
    """Store one site's backup section. Raises ValueError on a malformed one."""
    try:
        rep = BackupReport.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(f"Bad backup report: {exc.errors()[0]['msg']}") from None
    now = now or utcnow()
    site.backup_info = {"local_bytes": max(0, rep.local_bytes), "local_count": max(0, rep.local_count), "offsite": _offsite(rep.offsite),
                        "checker": {"checked_at": _t(rep.checker.get("checked_at"), 40) or None, "version": _t(rep.checker.get("version"), 16) or None},
                        "last_run": _last_run(rep.last_run)}
    known = {b.name: b for b in db.scalars(select(FrappeBackup).where(FrappeBackup.site_id == site.id))}
    seen = set()
    for f in rep.files:
        name, seen_kind = _t(f.name, 255), f.kind if f.kind in (*KINDS, "config") else "unknown"
        seen.add(name)
        row = known.get(name)
        if row is None:
            row = FrappeBackup(site_id=site.id, name=name)
            db.add(row)
        row.kind, row.partial, row.encrypted, row.bytes, row.taken_at = seen_kind, f.partial, f.encrypted, f.bytes, _aware(f.taken_at)
        row.integrity = f.integrity if f.integrity in INTEGRITY else "pending"
        row.integrity_detail = _t(f.detail) or None
        row.verified_at = _aware(f.verified_at)
        row.stats = {k: v for k, v in (("uncompressed_bytes", f.uncompressed_bytes), ("tables", f.tables), ("files", f.files)) if v is not None}
        row.offsite = f.offsite if f.offsite in OFFSITE else "unknown"
        row.local_present, row.last_seen_at = True, now
    for name, row in known.items():
        if name not in seen:
            row.local_present = False


# --------------------------------------------------------------------------- health


def human_bytes(n: int | None) -> str:
    size = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def human_age(delta: timedelta) -> str:
    secs = max(0, int(delta.total_seconds()))
    if secs < 5400:
        return f"{secs // 60} min"
    return f"{secs // 3600} h" if secs < 172800 else f"{secs // 86400} days"


def _age_status(age: timedelta, frequency: str) -> str:
    warn, fail = AGE_LIMITS.get(frequency, AGE_LIMITS["daily"])
    return FAIL if age > fail else WARN if age > warn else OK


def latest(rows: list[FrappeBackup], kind: str) -> FrappeBackup | None:
    """Newest complete backup of a kind. A partial database backup can't restore the site."""
    return next((r for r in sorted(rows, key=lambda r: _aware(r.taken_at), reverse=True) if r.kind == kind and not r.partial), None)


def checks(site: FrappeSite, rows: list[FrappeBackup], backup_config: dict | None, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    info = site.backup_info or {}
    if not info:
        return [check("backup_data", "Backup data", UNKNOWN, "Not reported yet. Run Install / update agent if the agent is older than this check")]
    cfg = backup_config or {}
    enabled, frequency = bool(cfg.get("enabled", True)), cfg.get("frequency", "daily")
    out = []
    for kind, label in KINDS.items():
        row = latest(rows, kind)
        if row is None:
            out.append(check(kind, label, FAIL if enabled else WARN, "None found" + ("" if enabled else ". Backups are off for this deployment")))
            continue
        age = now - _aware(row.taken_at)
        status = FAIL if not row.bytes else _age_status(age, frequency)
        out.append(check(kind, label, status, f"Empty file: {row.name}" if not row.bytes else f"{human_age(age)} old, {human_bytes(row.bytes)}"))
    out.append(_integrity_check(rows, info, now))
    size = _size_check(rows)
    if size:
        out.append(size)
    out.append(_offsite_check(rows, info, frequency, now))
    run = info.get("last_run") or {}
    if run:
        out.append(check("last_run", "Last backup run", OK if run.get("ok") else FAIL,
                         f"Finished {run.get('finished_at')}" if run.get("ok") else f"Failed at {run.get('finished_at')}: {run.get('error') or 'no details'}"))
    out.append(_restore_check(site, now))
    return out


def _integrity_check(rows: list[FrappeBackup], info: dict, now: datetime) -> dict:
    newest = [r for r in (latest(rows, k) for k in (*KINDS, "config")) if r is not None]
    if not newest:
        return check("integrity", "Integrity", UNKNOWN, "No backup to verify")
    failed = [r for r in newest if r.integrity == "failed"]
    if failed:
        return check("integrity", "Integrity", FAIL, "; ".join(f"{r.name}: {r.integrity_detail or 'failed'}" for r in failed)[:300])
    warned = [r for r in newest if r.integrity in ("warn", "skipped")]
    if warned:
        return check("integrity", "Integrity", WARN, "; ".join(f"{r.name}: {r.integrity_detail or r.integrity}" for r in warned)[:300])
    pending = [r for r in newest if r.integrity == "pending"]
    checked = _parse((info.get("checker") or {}).get("checked_at"))
    if checked is None:
        return check("integrity", "Integrity", WARN, "The hourly backup check hasn't run yet")
    if now - checked > CHECKER_STALE:
        return check("integrity", "Integrity", WARN, f"The hourly backup check last ran {human_age(now - checked)} ago. Check the frappe user's cron")
    if pending:
        overdue = [r for r in pending if now - _aware(r.taken_at) > UNCHECKED_GRACE]
        return check("integrity", "Integrity", WARN if overdue else OK, f"{len(pending)} new file(s) waiting for the hourly check")
    return check("integrity", "Integrity", OK, f"Newest {len(newest)} files read in full")


def _size_check(rows: list[FrappeBackup]) -> dict | None:
    dbs = sorted((r for r in rows if r.kind == "database" and not r.partial), key=lambda r: _aware(r.taken_at), reverse=True)
    if len(dbs) < 2 or not dbs[1].bytes:
        return None
    ratio = dbs[0].bytes / dbs[1].bytes
    text = f"{human_bytes(dbs[0].bytes)}, was {human_bytes(dbs[1].bytes)}"
    return check("size_change", "Database backup size", WARN if ratio < SHRINK_RATIO else OK,
                 f"Under half the previous size: {text}" if ratio < SHRINK_RATIO else text)


def _offsite_check(rows: list[FrappeBackup], info: dict, frequency: str, now: datetime) -> dict:
    o = info.get("offsite") or {}
    label = "Offsite copy"
    if not o:
        return check("offsite", label, UNKNOWN, "The hourly backup check hasn't run yet")
    if not o.get("configured"):
        return check("offsite", label, WARN, "Backups stay on this server only: no S3 bucket and keys are configured for this site")
    if o.get("error"):
        return check("offsite", label, FAIL, f"Couldn't read {o.get('target')}: {o['error']}")
    mismatch = [r.name for r in rows if r.local_present and r.offsite == "mismatch"]
    if mismatch:
        return check("offsite", label, FAIL, f"Size differs from the local file: {', '.join(mismatch[:3])}")
    newest = (o.get("latest") or {}).get("database")
    if not newest:
        return check("offsite", label, FAIL, f"No database backup in {o.get('target')}")
    modified = _parse(newest.get("modified_at"))
    if modified is None:
        return check("offsite", label, UNKNOWN, f"{newest.get('name')}: upload time not reported")
    age = now - modified
    return check("offsite", label, _age_status(age, frequency), f"Newest database copy {human_age(age)} old, {human_bytes(newest.get('bytes'))}, "
                 f"in {o.get('target')} ({o.get('objects', 0)} objects, {human_bytes(o.get('bytes'))})")


def _restore_check(site: FrappeSite, now: datetime) -> dict:
    t = site.last_restore_test or {}
    label = "Restore test"
    if not t:
        return check("restore_test", label, UNKNOWN, "Never tested")
    at = _parse(t.get("at"))
    if not t.get("ok"):
        return check("restore_test", label, FAIL, f"The last test failed: {t.get('detail') or 'see the run'}")
    if at is None or now - at > RESTORE_STALE:
        return check("restore_test", label, WARN, f"Last passed over {RESTORE_STALE.days} days ago")
    return check("restore_test", label, OK, f"Passed {human_age(now - at)} ago using {t.get('backup')}")


# --------------------------------------------------------------------------- views + retention


def _row_out(r: FrappeBackup) -> dict:
    return {"name": r.name, "kind": r.kind, "partial": r.partial, "encrypted": r.encrypted, "bytes": r.bytes, "taken_at": r.taken_at,
            "integrity": r.integrity, "integrity_detail": r.integrity_detail, "verified_at": r.verified_at, "stats": r.stats or {},
            "offsite": r.offsite, "local_present": r.local_present}


def site_view(db: Session, site: FrappeSite, now: datetime | None = None) -> dict:
    dep = db.get(Deployment, site.deployment_id)
    rows = list(db.scalars(select(FrappeBackup).where(FrappeBackup.site_id == site.id).order_by(FrappeBackup.taken_at.desc())))
    result = checks(site, rows, dep.backup_config if dep else None, now)
    newest = [r for r in (latest(rows, k) for k in KINDS) if r is not None]
    dbs = [r for r in rows if r.kind == "database" and not r.partial]
    return {"status": overall(result), "checks": result, "latest": [_row_out(r) for r in newest],
            "history": [{"name": r.name, "bytes": r.bytes, "taken_at": r.taken_at, "integrity": r.integrity, "offsite": r.offsite,
                         "local_present": r.local_present} for r in dbs[:HISTORY]],
            "local_bytes": (site.backup_info or {}).get("local_bytes", 0), "local_count": (site.backup_info or {}).get("local_count", 0),
            "offsite": (site.backup_info or {}).get("offsite") or {}, "last_run": (site.backup_info or {}).get("last_run") or {},
            "checker": (site.backup_info or {}).get("checker") or {}, "last_restore_test": site.last_restore_test or None}


def purge(db: Session, before: datetime, server_ids: list[uuid.UUID]) -> int:
    """History of backups no longer on the server, past retention. Files still there stay listed."""
    sites = select(FrappeSite.id).where(FrappeSite.server_id.in_(server_ids))
    r = db.execute(delete(FrappeBackup).where(FrappeBackup.site_id.in_(sites), FrappeBackup.local_present.is_(False), FrappeBackup.taken_at < before)
                   .execution_options(synchronize_session=False))
    return r.rowcount or 0


