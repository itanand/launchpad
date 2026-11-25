"""Site migration onto Launchpad (Phase 15, docs/decisions.md D28).

Moves a client's site, with all its data, from a source onto a target setup Launchpad built (or scanned):

  source  another setup of the same client (a Launchpad install or an existing setup), or backup files the
          client put in their own S3 bucket;
  target  the primary app server of a Launchpad install, or of an existing setup whose MariaDB root password
          Launchpad holds.

Fixed flow, like every change Launchpad makes:
  1. compatibility check (read-only; this is the plan): versions, apps, disk, record counts of both sites;
  2. recorded approval of that check (admin on production);
  3. migration: fresh backup on the source with checksums (maintenance mode first for the final migration),
     transfer server to server or through the client's S3 (never through Launchpad), checksum verification,
     a backup of the target (rollback point), restore, `bench migrate`, rebuild, post-migration checks;
  4. cutover checklist (trial first, final migration, DNS, SSL, sign-off) and an approved rollback to the source.

The playbook (ansible/playbooks/migration.yml) reports facts; the rules are here.
"""

import json
import re
import socket
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import Deployment, Run, RunKind, RunStatus, RunStep, RunStepStatus, Secret, SecretKind, User, UserRole
from app.models.base import utcnow
from app.models.frappe_monitoring import FrappeSite
from app.models.migration import SiteMigration
from app.services import ansible_run, deploy, existing, hosting, maintenance, preflight, secrets, ssh_keys, verify
from app.services.backups import human_bytes
from app.services.masking import Masker
from app.services.security_ops import StepLog

PLAYBOOK = "migration.yml"
REPORT_TASK = "Launchpad migration report"
KINDS = (RunKind.migration_check, RunKind.migration, RunKind.migration_rollback)
CHANGING = (RunKind.migration, RunKind.migration_rollback)
ACTIVE = (RunStatus.pending, RunStatus.approved, RunStatus.running)
CHECK_MAX_AGE = timedelta(hours=24)
TIMEOUT = 8 * 3600
GIB = 1024**3
PASS, FAIL, WARN, SKIP = verify.PASS, verify.FAIL, verify.WARN, verify.SKIP

CHECK_STEPS = ["Read both sites: versions, apps, record counts, disk (read-only)"]
MIGRATE_STEPS = ["Backup on the source", "Transfer and verify checksums", "Back up the target (rollback point)",
                 "Restore on the target", "Migrate and rebuild", "Post-migration checks", "Clean up"]
MIGRATE_STEP_OF = {"Source": 1, "Transfer": 2, "Target backup": 3, "Restore": 4, "Migrate": 5, "Check": 6, "Cleanup": 7}
ROLLBACK_STEPS = ["Bring the source back and lock the target"]

STATUS_LABELS = {
    "draft": "Not checked yet", "ready": "Ready to migrate", "blocked": "Blocked", "migrating": "Migrating",
    "trial_done": "Trial migration done", "migrated": "Migrated", "failed": "Last run failed", "rolled_back": "Rolled back",
}
CHECK_LABELS = {
    "mig_transfer": "Backup transferred, checksums match", "mig_restore": "Restored on the target",
    "mig_versions": "Versions on the target", "mig_counts": "Record counts on key DocTypes",
    "mig_files": "Public and private files", "mig_scheduler": "Scheduler enabled", "mig_maintenance": "Maintenance mode off",
    "mig_workers": "Bench processes running", "mig_login": "Site loads and login works",
}
SITE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
PREFIX = re.compile(r"^[A-Za-z0-9!_.*'()/-]{0,512}$")
FILE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
APP_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
ADDRESS = re.compile(r"^[A-Za-z0-9.:-]{1,255}$")


class MigrationError(Exception):
    pass


# --------------------------------------------------------------------------- helpers


def _secret_name(mig: SiteMigration, what: str) -> str:
    return f"migration:{mig.id}:{what}"


def _migration_secret(db: Session, mig: SiteMigration, what: str) -> Secret | None:
    return db.scalar(select(Secret).where(Secret.client_id == mig.client_id, Secret.kind == SecretKind.other,
                                          Secret.name == _secret_name(mig, what)))


def _db_root_secret(db: Session, dep: Deployment) -> Secret | None:
    kind, name = deploy.CREDENTIALS[0]
    return db.scalar(select(Secret).where(Secret.deployment_id == dep.id, Secret.kind == kind, Secret.name == name))


def _backup_secret(db: Session, dep: Deployment, kind: SecretKind) -> Secret | None:
    names = {k: n for k, n, _ in deploy.BACKUP_CREDENTIALS}
    return db.scalar(select(Secret).where(Secret.deployment_id == dep.id, Secret.kind == kind, Secret.name == names[kind]))


def primary(dep: Deployment):
    apps = deploy.app_servers(dep)
    return apps[0] if apps else None


def is_production(dep: Deployment | None) -> bool:
    return bool(dep) and deploy.requires_admin(dep)


def major(version: str | None) -> int | None:
    """'15.40.1' / 'version-15' / 'v15' -> 15."""
    m = re.search(r"(\d+)", str(version or ""))
    return int(m.group(1)) if m else None


def version_tuple(version: str | None) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", str(version or ""))[:3])


def target_frappe_version(facts: dict) -> str | None:
    """The bench's Frappe, which is what a restored site runs on."""
    for a in facts.get("bench_apps") or []:
        if a.get("app") == "frappe" and a.get("version"):
            return a["version"]
    return facts.get("frappe_version")


def _known_sites(db: Session, dep: Deployment) -> set[str]:
    sites = {dep.site_name, *db.scalars(select(FrappeSite.site_name).where(FrappeSite.deployment_id == dep.id))}
    sites.update(s.get("site_name") for s in (getattr(dep, "extra_sites", None) or []) if s.get("site_name"))
    return {s for s in sites if s}


def _busy(db: Session, *deps: Deployment | None, kinds=None) -> bool:
    ids = [d.id for d in deps if d is not None]
    kinds = kinds or (*deploy.EXCLUSIVE_KINDS, *KINDS)
    return bool(ids) and bool(db.scalar(select(Run).where(Run.deployment_id.in_(ids), Run.kind.in_(kinds), Run.status.in_(ACTIVE))))


def runs_of(db: Session, mig: SiteMigration) -> list[Run]:
    rows = db.scalars(select(Run).where(Run.deployment_id == mig.target_deployment_id, Run.kind.in_(KINDS))
                      .order_by(Run.created_at.desc())).all()
    return [r for r in rows if (r.params or {}).get("migration_id") == str(mig.id)]


# --------------------------------------------------------------------------- create


def create(db: Session, user: User, body: dict) -> SiteMigration:
    """Validate and record a migration. `body` is the API's input as a dict. Raises MigrationError."""
    target = db.get(Deployment, body["target_deployment_id"])
    if target is None:
        raise MigrationError("Target deployment not found")
    if hosting.is_hosting(target):
        raise MigrationError("The target is an app hosting setup. Sites migrate onto Frappe setups only")
    if primary(target) is None:
        raise MigrationError("The target has no app server")
    target_site = (body.get("target_site") or target.site_name).strip().lower()
    if target_site not in _known_sites(db, target):
        raise MigrationError(f"{target_site} isn't a site of the target. Migrate into the target's own site, or add the site "
                             "to its bench first")
    if not existing.is_existing(target):
        if not db.scalar(select(Run).where(Run.deployment_id == target.id, Run.kind == RunKind.execute, Run.status == RunStatus.succeeded)):
            raise MigrationError("Install the target first: the migration restores into its running site")
    elif not target.discovery:
        raise MigrationError("Scan the target existing setup first, so Launchpad knows its bench")

    source_kind = body.get("source_kind") or "setup"
    settings: dict = {}
    source = None
    source_site = None
    if source_kind == "setup":
        if not body.get("source_deployment_id"):
            raise MigrationError("Pick the source setup")
        source = db.get(Deployment, body["source_deployment_id"])
        if source is None or source.client_id != target.client_id:
            raise MigrationError("The source must be a setup of the same client")
        if hosting.is_hosting(source):
            raise MigrationError("The source is an app hosting setup, not a Frappe site")
        if primary(source) is None:
            raise MigrationError("The source has no app server")
        source_site = (body.get("source_site") or source.site_name).strip().lower()
        if source_site not in _known_sites(db, source):
            raise MigrationError(f"{source_site} isn't a known site of the source. Scan the source first")
        if source.id == target.id and source_site == target_site:
            raise MigrationError("Source and target are the same site")
        transfer = body.get("transfer") or "direct"
        if transfer not in ("direct", "s3"):
            raise MigrationError("Transfer must be direct or s3")
        addr = (body.get("source_address") or "").strip()
        if addr:
            if not ADDRESS.match(addr):
                raise MigrationError("The source address must be an IP address or host name")
            settings["source_address"] = addr
    elif source_kind == "s3":
        transfer = "s3"
        declared = body.get("declared") or {}
        if not major(declared.get("frappe_version")):
            raise MigrationError("Enter the Frappe version the backup was taken on (for example 15.40.1)")
        apps = [a.strip() for a in declared.get("apps") or [] if a and a.strip()]
        bad = [a for a in apps if not APP_NAME.match(a)]
        if bad:
            raise MigrationError(f"Not app names: {', '.join(bad)}")
        settings["declared"] = {"frappe_version": str(declared["frappe_version"]).strip(), "apps": apps}
        source_site = (body.get("source_site") or "").strip().lower() or None
    else:
        raise MigrationError("The source must be a setup or backup files in S3")
    if source_site and not SITE.match(source_site):
        raise MigrationError("The source site isn't a valid site name")

    if transfer == "s3":
        s3 = dict(body.get("s3") or {})
        backup = deploy.backup_vars(target)
        bucket = (s3.get("bucket") or backup["s3_bucket"] or "").strip()
        if not bucket or not BUCKET.match(bucket):
            raise MigrationError("Enter the client's S3 bucket (or set the target's backup bucket)")
        prefix = (s3.get("prefix") or "").strip().strip("/")
        if source_kind == "s3" and not prefix:
            raise MigrationError("Enter the S3 folder (prefix) that holds the backup files")
        if prefix and not PREFIX.match(prefix):
            raise MigrationError("The S3 prefix has characters S3 keys shouldn't have")
        names = [n.strip() for n in s3.get("names") or [] if n and n.strip()]
        if any(not FILE_NAME.match(n) for n in names):
            raise MigrationError("Backup file names may only contain letters, digits, dots, dashes and underscores")
        settings["s3"] = {"bucket": bucket, "region": (s3.get("region") or backup["s3_region"] or "").strip(),
                          "endpoint_url": (s3.get("endpoint_url") or backup["s3_endpoint_url"] or "").strip(),
                          "prefix": prefix, "names": names}
        has_keys = bool(body.get("s3_access_key_id") and body.get("s3_secret_access_key"))
        if not has_keys and not (_backup_secret(db, target, SecretKind.s3_access_key) and _backup_secret(db, target, SecretKind.s3_secret_key)):
            raise MigrationError("Enter S3 keys for the client's bucket (the target has no backup keys to reuse)")

    root_pw = body.get("target_db_root_password") or ""
    if _db_root_secret(db, target) is None and not root_pw:
        raise MigrationError("Launchpad doesn't hold the target's MariaDB root password. Enter it (stored encrypted)")

    mig = SiteMigration(
        client_id=target.client_id, name=(body.get("name") or f"{source_site or 'S3 backup'} → {target_site}")[:255],
        target_deployment_id=target.id, target_site=target_site, source_kind=source_kind,
        source_deployment_id=source.id if source else None, source_site=source_site, transfer=transfer,
        settings=settings, purpose="migration", status="draft", cutover={}, notes=body.get("notes"), created_by_id=user.id,
    )
    db.add(mig)
    db.flush()
    if body.get("s3_access_key_id") and body.get("s3_secret_access_key"):
        for what, value in (("s3_access_key_id", body["s3_access_key_id"]), ("s3_secret_access_key", body["s3_secret_access_key"])):
            secrets.store(db, client_id=mig.client_id, deployment_id=None, kind=SecretKind.other, name=_secret_name(mig, what),
                          value=value, actor=user)
    if root_pw and _db_root_secret(db, target) is None:
        kind, name = deploy.CREDENTIALS[0]
        secrets.store(db, client_id=target.client_id, deployment_id=target.id, kind=kind, name=name, value=root_pw, actor=user)
    return mig


def delete(db: Session, mig: SiteMigration) -> None:
    if any(r.status in ACTIVE for r in runs_of(db, mig)):
        raise MigrationError("A run of this migration is still active")
    for what in ("s3_access_key_id", "s3_secret_access_key"):
        s = _migration_secret(db, mig, what)
        if s is not None:
            db.delete(s)
    db.delete(mig)


# --------------------------------------------------------------------------- inventory and variables


def _host(dep: Deployment, side: str, site: str) -> tuple[str, dict]:
    srv = primary(dep)
    hv = dict(preflight.build_inventory(dep)["all"]["hosts"][srv.hostname])
    hv.update(lp_mig_side=side, lp_site=site, lp_bench_user=existing.bench_user(dep), lp_bench_path=existing.bench_path(dep))
    return f"{side}-{srv.hostname}", hv


def build_inventory(mig: SiteMigration, *, with_source: bool = True) -> dict:
    hosts: dict[str, dict] = {}
    children: dict[str, dict] = {"source": {"hosts": {}}, "target": {"hosts": {}}}
    if with_source and mig.source_kind == "setup" and mig.source is not None:
        alias, hv = _host(mig.source, "source", mig.source_site or mig.source.site_name)
        hosts[alias] = hv
        children["source"]["hosts"][alias] = {}
    alias, hv = _host(mig.target, "target", mig.target_site)
    hosts[alias] = hv
    children["target"]["hosts"][alias] = {}
    return {"all": {"hosts": hosts, "children": children}}


def s3_vars(db: Session, mig: SiteMigration, purpose: str) -> dict:
    """Bucket settings plus keys (the migration's own, else the target's backup keys). Secrets: mask them."""
    s3 = dict((mig.settings or {}).get("s3") or {})
    ak, sk = _migration_secret(db, mig, "s3_access_key_id"), _migration_secret(db, mig, "s3_secret_access_key")
    if ak is None or sk is None:
        ak, sk = _backup_secret(db, mig.target, SecretKind.s3_access_key), _backup_secret(db, mig.target, SecretKind.s3_secret_key)
    if ak is None or sk is None:
        raise RuntimeError("No S3 keys for this migration")
    prefix = s3.get("prefix") or f"{mig.client.code}/migrations/{mig.id}"
    return {"bucket": s3["bucket"], "region": s3.get("region") or "", "endpoint_url": s3.get("endpoint_url") or "",
            "prefix": prefix, "access_key_id": secrets.read(db, ak, purpose=purpose),
            "secret_access_key": secrets.read(db, sk, purpose=purpose)}


def source_address(mig: SiteMigration) -> str:
    if (mig.settings or {}).get("source_address"):
        return mig.settings["source_address"]
    srv = primary(mig.source)
    return preflight.ssh_address(srv)


def target_ips(mig: SiteMigration) -> list[str]:
    srv = primary(mig.target)
    return [ip for ip in (srv.public_ip, srv.private_ip) if ip]


# --------------------------------------------------------------------------- reports


def _parse_json(v) -> dict:
    if isinstance(v, dict):
        return v
    try:
        out = json.loads(str(v or "") or "{}")
        return out if isinstance(out, dict) else {}
    except ValueError:
        return {}


def collect(reports: list[tuple[str, dict]]) -> dict:
    """[(host, msg)] -> {"source": {stage: msg}, "target": {...}, "s3": {...}} with facts/result parsed."""
    out: dict[str, dict] = {}
    for _host_alias, msg in reports:
        msg = verify._as_dict(msg)  # noqa: SLF001 — same tolerant parsing as verification
        side, stage = str(msg.get("side") or ""), str(msg.get("stage") or "")
        item = dict(msg)
        for key in ("facts", "result"):
            if key in item:
                item[key] = _parse_json(item[key])
        out.setdefault(side, {})[stage] = item
    return out


# --------------------------------------------------------------------------- compatibility (the plan)


def _issue(code: str, text: str) -> dict:
    return {"code": code, "text": text}


def evaluate_check(mig: SiteMigration, rep: dict) -> dict:
    """Facts from both sides -> blockers, warnings and notes. Any blocker stops the approval."""
    blockers: list[dict] = []
    warnings: list[dict] = []
    notes: list[dict] = []
    tgt = (rep.get("target") or {}).get("check") or {}
    tf = tgt.get("facts") or {}
    if not tf:
        blockers.append(_issue("target_unreadable", f"Couldn't read the target site: {tgt.get('err') or 'no report'}"))
    elif not tf.get("site_exists"):
        blockers.append(_issue("target_site_missing", f"{mig.target_site} doesn't exist on the target bench ({tf.get('bench_path')})"))
    elif tf.get("error"):
        blockers.append(_issue("target_error", f"The target site doesn't open: {tf['error']}"))

    if mig.source_kind == "setup":
        src = (rep.get("source") or {}).get("check") or {}
        sf = src.get("facts") or {}
        if not sf:
            blockers.append(_issue("source_unreadable", f"Couldn't read the source site: {src.get('err') or 'no report'}"))
        elif not sf.get("site_exists"):
            blockers.append(_issue("source_site_missing", f"{mig.source_site} doesn't exist on the source bench"))
        elif sf.get("error"):
            blockers.append(_issue("source_error", f"The source site doesn't open: {sf['error']}"))
        source_version = sf.get("frappe_version")
        source_apps = [a.get("app") for a in sf.get("apps") or [] if a.get("app")]
        source_versions = {a.get("app"): a.get("version") for a in sf.get("apps") or []}
        backup_bytes = int(sf.get("db_bytes") or 0)
    else:
        sf = {}
        declared = (mig.settings or {}).get("declared") or {}
        source_version = declared.get("frappe_version")
        source_apps = ["frappe", *[a for a in declared.get("apps") or [] if a != "frappe"]]
        source_versions = {"frappe": source_version}
        listed = (rep.get("s3") or {}).get("listed") or {}
        result = listed.get("result") or {}
        if not result.get("ok"):
            blockers.append(_issue("s3_files", f"The backup in S3 can't be used: {result.get('error') or listed.get('err') or 'no listing'}"))
        files = result.get("files") or []
        backup_bytes = sum(int(f.get("bytes") or 0) for f in files if f.get("kind") == "database") * 6  # gzip ~ 1:6
        notes.append(_issue("s3_files", "Backup in S3: " + (", ".join(f"{f['name']} ({human_bytes(f.get('bytes'))})" for f in files) or "nothing found")))
        warnings.append(_issue("declared", "Versions and apps are as declared. Launchpad reads the real ones only after the restore"))

    if tf and sf is not None and not blockers:
        tv = target_frappe_version(tf)
        smaj, tmaj = major(source_version), major(tv)
        if smaj and tmaj:
            if tmaj < smaj:
                blockers.append(_issue("downgrade", f"The source runs Frappe {source_version}, the target {tv}. A site can't move to an older major version"))
            elif tmaj > smaj + 1:
                blockers.append(_issue("major_jump", f"Frappe {source_version} → {tv} skips a major version. Upgrade one major version at a time"))
            elif tmaj == smaj + 1:
                warnings.append(_issue("major_upgrade", f"Major upgrade: Frappe {source_version} → {tv}. bench migrate upgrades the data; "
                                                        "into production it needs a successful trial into a "
                                                        "non-production copy on the same version first"))
            elif version_tuple(tv) < version_tuple(source_version):
                warnings.append(_issue("older_patch", f"The target's Frappe {tv} is older than the source's {source_version}. "
                                                      "Update the target bench first if migrate fails"))
        bench_apps = {a.get("app"): a for a in tf.get("bench_apps") or []}
        missing = [a for a in source_apps if a and a not in bench_apps]
        for a in missing:
            blockers.append(_issue("app_missing", f"{a} is installed on the source site but not on the target bench. Add it to the target first"))
        for a in source_apps:
            if a in bench_apps and a != "frappe":
                sv, tv_app = source_versions.get(a), bench_apps[a].get("version")
                if major(sv) and major(tv_app) and major(tv_app) < major(sv):
                    blockers.append(_issue("app_downgrade", f"{a} {sv} on the source, {tv_app} on the target: can't move to an older major version"))
        extra = [a for a in (x.get("app") for x in tf.get("apps") or []) if a and a not in source_apps]
        if extra:
            warnings.append(_issue("target_apps", f"Installed on the target site but not in the source: {', '.join(extra)}. "
                                                  "After the restore the site has the source's apps only"))
        counts = tf.get("counts") or {}
        if any(int(counts.get(dt) or 0) > 0 for dt in ("Sales Invoice", "Customer", "Item", "Employee", "Journal Entry")):
            warnings.append(_issue("target_has_data", f"{mig.target_site} already has data. It will be replaced; a backup of it is taken first"))

    # Disk: the dump, the files and the unpacked database must fit.
    if tf and not blockers:
        need = int(backup_bytes * 2.5) + 2 * GIB
        free = int(tf.get("disk_free_bytes") or 0)
        if free and free < need:
            blockers.append(_issue("disk", f"The target has {human_bytes(free)} free; about {human_bytes(need)} is needed"))
        else:
            notes.append(_issue("disk", f"Target disk: {human_bytes(free)} free, about {human_bytes(need)} needed"))
        db_free = tgt.get("db_free_bytes")
        if str(db_free or "").isdigit() and int(db_free) < int(backup_bytes * 1.5) + GIB:
            blockers.append(_issue("db_disk", f"MariaDB on the target has {human_bytes(int(db_free))} free; about "
                                              f"{human_bytes(int(backup_bytes * 1.5) + GIB)} is needed"))
    if sf and sf.get("disk_free_bytes") is not None and int(sf["disk_free_bytes"]) < int(backup_bytes * 0.6) + GIB:
        warnings.append(_issue("source_disk", f"The source has only {human_bytes(sf['disk_free_bytes'])} free for the backup"))
    if sf.get("encrypted"):
        notes.append(_issue("encryption", "The source's encryption key is copied to the target, so passwords and keys stored in "
                                          "the site stay readable"))
    if sf.get("counts"):
        notes.append(_issue("counts", "Records on the source: " + ", ".join(f"{k} {v}" for k, v in list(sf["counts"].items())[:12])))
    if mig.source_kind == "setup":
        notes.append(_issue("transfer", "Transfer: " + ("the target pulls the backup straight from the source over SSH, with a "
                                                        "temporary key that only works from the target"
                                                        if mig.transfer == "direct" else "through the client's S3 bucket")))
    return {"blockers": blockers, "warnings": warnings, "notes": notes, "source": _brief(sf, source_version), "target": _brief(tf, target_frappe_version(tf) if tf else None),
            "summary": {"blockers": len(blockers), "warnings": len(warnings), "ok": not blockers}}


def _brief(f: dict, version: str | None) -> dict:
    return {"frappe_version": version, "apps": f.get("apps") or [], "bench_apps": f.get("bench_apps") or [],
            "counts": f.get("counts") or {}, "files": f.get("files") or {}, "db_bytes": f.get("db_bytes"),
            "disk_free_bytes": f.get("disk_free_bytes"), "scheduler_enabled": f.get("scheduler_enabled")}


# --------------------------------------------------------------------------- post-migration checks


def _c(cid: str, status: str, detail: str) -> dict:
    return {"id": cid, "label": CHECK_LABELS[cid], "status": status, "detail": detail}


def evaluate_post(mig: SiteMigration, rep: dict, final: bool) -> list[dict]:
    tgt = rep.get("target") or {}
    received = (tgt.get("received") or {}).get("result") or {}
    after = (tgt.get("after") or {}).get("facts") or {}
    procs = tgt.get("processes") or {}
    base = ((rep.get("source") or {}).get("at_backup") or {}).get("facts") or {}
    manifest = ((rep.get("source") or {}).get("backup") or {}).get("result") or {}
    out = []
    files = received.get("files") or manifest.get("files") or []
    out.append(_c("mig_transfer", PASS if received.get("ok") else FAIL,
                  f"{len(files)} file(s), {human_bytes(sum(int(f.get('bytes') or 0) for f in files))}, SHA-256 verified"
                  if received.get("ok") else "; ".join(received.get("problems") or ["No transfer report"])))
    if not after:
        out.append(_c("mig_restore", FAIL, "No facts from the target after the restore"))
        return out
    if after.get("error") or not after.get("site_exists"):
        out.append(_c("mig_restore", FAIL, after.get("error") or "The site doesn't exist on the target"))
        return out
    out.append(_c("mig_restore", PASS, f"{mig.target_site} opens; database {human_bytes(after.get('db_bytes'))}"))
    apps = ", ".join(f"{a.get('app')} {a.get('version') or ''}".strip() for a in after.get("apps") or [])
    out.append(_c("mig_versions", PASS, apps or "frappe"))

    counts, before = after.get("counts") or {}, base.get("counts") or {}
    if before:
        diffs = [f"{dt}: {before[dt]} → {counts.get(dt, 0)}" for dt in before if int(counts.get(dt, 0)) != int(before[dt])]
        total = sum(int(v) for v in before.values())
        if not diffs:
            out.append(_c("mig_counts", PASS, f"All {len(before)} key DocTypes match ({total} records)"))
        else:
            # A trial copies a live source, so records may change between the backup and the count. The final
            # migration runs in maintenance mode: any difference is a failure.
            out.append(_c("mig_counts", FAIL if final else WARN, ("; ".join(diffs[:10]))
                          + ("" if final else ". The source was live during this trial, so small differences are expected")))
    else:
        out.append(_c("mig_counts", SKIP, "No counts from the source (backup from S3). Counts on the target: "
                      + ", ".join(f"{k} {v}" for k, v in list(counts.items())[:10])))

    f_after = after.get("files") or {}
    by_kind = {f.get("kind"): f for f in files}
    problems, seen = [], []
    for kind, label in (("public", "public"), ("private", "private")):
        m = (by_kind.get(kind) or {}).get("members")
        have = int(f_after.get(kind) or 0)
        seen.append(f"{have} {label}")
        if m is not None and have < int(m):
            problems.append(f"{label}: {have} on the target, {m} in the backup")
    out.append(_c("mig_files", FAIL if problems else PASS, "; ".join(problems) if problems else ", ".join(seen) + " files"))
    out.append(_c("mig_scheduler", PASS if after.get("scheduler_enabled") else FAIL,
                  "Enabled" if after.get("scheduler_enabled") else "Disabled after the restore"))
    out.append(_c("mig_maintenance", FAIL if after.get("maintenance_mode") else PASS,
                  "Still in maintenance mode" if after.get("maintenance_mode") else "Off"))
    not_running = procs.get("not_running") or []
    if isinstance(not_running, str):
        not_running = [not_running] if not_running.strip() not in ("", "[]") else []
    total = int(procs.get("total") or 0)
    out.append(_c("mig_workers", PASS if total and not not_running else FAIL,
                  f"{total} running" if total and not not_running else ("; ".join(not_running)[:400] or "No bench processes")))
    return out


# --------------------------------------------------------------------------- runs


def _new_run(db: Session, mig: SiteMigration, kind: RunKind, user: User, steps: list[str], status: RunStatus, **extra) -> Run:
    run = Run(deployment_id=mig.target_deployment_id, kind=kind, status=status, requested_by_id=user.id,
              params={"migration_id": str(mig.id), **extra.pop("params", {})}, **extra)
    run.steps = [RunStep(position=i + 1, name=n) for i, n in enumerate(steps)]
    db.add(run)
    db.flush()
    return run


def start_check(db: Session, mig: SiteMigration, user: User) -> Run:
    if ssh_keys.private_key_secret(db, mig.client_id) is None:
        raise MigrationError("Generate the client's SSH key and add it to both servers first")
    if _busy(db, mig.target, mig.source):
        raise MigrationError("An install, change or migration is already running on the source or the target")
    return _new_run(db, mig, RunKind.migration_check, user, CHECK_STEPS, RunStatus.pending)


def trials(db: Session, mig: SiteMigration) -> list[Run]:
    return [r for r in runs_of(db, mig) if r.kind == RunKind.migration and r.status == RunStatus.succeeded
            and not (r.params or {}).get("final")]


def approve(db: Session, mig: SiteMigration, check: Run, user: User, final: bool = False, now: datetime | None = None,
            override_window: bool = False) -> Run:
    """The approval gate: records who approved which check, when, and whether this is the final migration."""
    now = now or utcnow()
    if check.kind != RunKind.migration_check or (check.params or {}).get("migration_id") != str(mig.id):
        raise MigrationError("Approve a compatibility check of this migration")
    if check.status != RunStatus.succeeded:
        raise MigrationError("Only a finished compatibility check can be approved")
    newer = [r for r in runs_of(db, mig) if r.kind == RunKind.migration_check and r.created_at > check.created_at]
    if newer:
        raise MigrationError("A newer check exists. Review and approve that one")
    created = check.created_at if check.created_at.tzinfo else check.created_at.replace(tzinfo=now.tzinfo)
    if now - created > CHECK_MAX_AGE:
        raise MigrationError("This check is older than 24 hours. Run it again")
    if (check.result or {}).get("blockers"):
        raise MigrationError("The check found blockers. Fix them and check again")
    if final and mig.source_kind != "setup":
        raise MigrationError("Only a migration from a running setup has a final (maintenance mode) migration")
    if final and not trials(db, mig):
        raise MigrationError("Run a trial migration first and check its results")
    if _busy(db, mig.target, mig.source):
        raise MigrationError("An install, change or migration is already running on the source or the target")
    if user.role != UserRole.admin and (is_production(mig.target) or (final and is_production(mig.source))):
        raise MigrationError("Production is involved. Only an admin can approve this migration")
    extra_check = upgrade_gate(db, mig, check, final)
    if extra_check:
        raise MigrationError(extra_check)
    # Production on either side waits for the client's maintenance window (unless an admin overrides).
    window: dict = {}
    for dep in (mig.target, mig.source if final else None):
        if dep is not None and not window:
            try:
                window = maintenance.gate(dep, user, override_window, now)
            except maintenance.WindowError as exc:
                raise MigrationError(str(exc)) from None
    return _new_run(db, mig, RunKind.migration, user, MIGRATE_STEPS, RunStatus.approved, approved_by_id=user.id,
                    approved_at=now, plan_run_id=check.id, params={"final": bool(final), **window})


UPGRADE_TRIAL_MAX_AGE = timedelta(days=14)


def is_upgrade(check: Run) -> bool:
    res = check.result or {}
    s, t = major((res.get("source") or {}).get("frappe_version")), major((res.get("target") or {}).get("frappe_version"))
    return bool(s and t and t > s)


def upgrade_trials(db: Session, mig: SiteMigration, target_major: int, now: datetime) -> list[Run]:
    """Successful migrations of the same source site into a non-production setup on the same major version, recently."""
    q = select(SiteMigration).where(SiteMigration.client_id == mig.client_id, SiteMigration.id != mig.id)
    if mig.source_kind == "setup":
        q = q.where(SiteMigration.source_deployment_id == mig.source_deployment_id, SiteMigration.source_site == mig.source_site)
    else:
        q = q.where(SiteMigration.source_kind == "s3")
    out = []
    for other in db.scalars(q):
        if is_production(other.target) or major(other.target.frappe_version) != target_major:
            continue
        for r in runs_of(db, other):
            created = r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=now.tzinfo)
            if r.kind == RunKind.migration and r.status == RunStatus.succeeded and now - created <= UPGRADE_TRIAL_MAX_AGE:
                out.append(r)
    return out


def upgrade_gate(db: Session, mig: SiteMigration, check: Run, final: bool) -> str | None:
    """Major upgrade (Phase 16, D29): into production, only after the same upgrade passed on a non-production copy.

    A major upgrade is a migration onto a bench of the next version (blue/green), never an in-place switch. The trial
    restores the same source site into a non-production setup on the target's major version and runs bench migrate
    there, within the last 14 days. None = allowed."""
    if not is_upgrade(check):
        return None
    if not is_production(mig.target):
        return None
    tmaj = major((check.result or {}).get("target", {}).get("frappe_version"))
    if upgrade_trials(db, mig, tmaj, utcnow()):
        return None
    return (f"This is a major upgrade to v{tmaj} into production. First migrate the same site into a non-production "
            f"setup on v{tmaj} (a trial on a restored copy) and check it; then approve this one (within 14 days)")


def start_rollback(db: Session, mig: SiteMigration, user: User, lock_target: bool = True) -> Run:
    """Starting a rollback is its approval (recorded on the run), like a restore test. Admin on production."""
    if mig.source_kind != "setup" or mig.source is None:
        raise MigrationError("Only a migration from a running setup can be rolled back to its source")
    done = [r for r in runs_of(db, mig) if r.kind == RunKind.migration and r.status in (RunStatus.succeeded, RunStatus.failed)]
    if not done:
        raise MigrationError("Nothing to roll back yet")
    if _busy(db, mig.target, mig.source):
        raise MigrationError("An install, change or migration is already running on the source or the target")
    if user.role != UserRole.admin and (is_production(mig.target) or is_production(mig.source)):
        raise MigrationError("Production is involved. Only an admin can approve the rollback")
    return _new_run(db, mig, RunKind.migration_rollback, user, ROLLBACK_STEPS, RunStatus.approved, approved_by_id=user.id,
                    approved_at=utcnow(), params={"lock_target": bool(lock_target)})


def _finish(db: Session, run: Run, ok: bool, error: str | None = None) -> None:
    from app.services.security_ops import _finish as finish  # noqa: PLC0415 — same step bookkeeping

    finish(db, run, ok, error)


def _migration_of(db: Session, run: Run) -> SiteMigration:
    mig = db.get(SiteMigration, uuid.UUID((run.params or {})["migration_id"]))
    if mig is None:
        raise RuntimeError("The migration record is gone")
    return mig


def execute(db: Session, run: Run, runner: Callable[..., ansible_run.PlaybookOutcome] = ansible_run.run) -> Run:
    masker = Masker()
    reports: list[tuple[str, dict]] = []
    mig = None
    try:
        mig = _migration_of(db, run)
        if run.kind != RunKind.migration_check and (run.approved_by_id is None or run.approved_at is None):
            raise RuntimeError("Refusing to run without a recorded approval")
        window_error = maintenance.check_at_start(run) if run.kind == RunKind.migration else None
        if window_error:
            raise RuntimeError(window_error)
        run.status, run.started_at = RunStatus.running, utcnow()
        if run.kind == RunKind.migration:
            mig.status = "migrating"
        db.commit()
        key = ssh_keys.private_key_secret(db, mig.client_id)
        if key is None:
            raise RuntimeError("This client has no SSH key")
        purpose = f"{run.kind.value} run {run.id}"
        private_key = secrets.read(db, key, purpose=purpose)
        masker.add(private_key)
        token = uuid.UUID(str(run.id)).hex[:12]
        extravars: dict = {"lp_mig_mode": {RunKind.migration_check: "check", RunKind.migration: "migrate",
                                           RunKind.migration_rollback: "rollback"}[run.kind],
                           "lp_mig_token": token, "lp_mig_transfer": mig.transfer,
                           "lp_mig_final": bool((run.params or {}).get("final")),
                           "lp_mig_lock_target": bool((run.params or {}).get("lock_target", True)),
                           "lp_mig_s3_names": ((mig.settings or {}).get("s3") or {}).get("names") or []}
        with_source = True
        if mig.transfer == "s3" and (run.kind == RunKind.migration or (run.kind == RunKind.migration_check and mig.source_kind == "s3")):
            s3 = s3_vars(db, mig, purpose)
            masker.add(s3["secret_access_key"])
            masker.add(s3["access_key_id"])
            extravars["lp_mig_s3"] = s3
        else:
            extravars["lp_mig_s3"] = {}
        if run.kind == RunKind.migration:
            root = _db_root_secret(db, mig.target)
            if root is None:
                raise RuntimeError("The target has no MariaDB root password stored")
            pw = secrets.read(db, root, purpose=purpose)
            masker.add(pw)
            extravars["lp_db_root_password"] = pw
            if mig.transfer == "direct":
                tmp_private, tmp_public = ssh_keys.generate_keypair(f"launchpad-migration-{token}")
                masker.add(tmp_private)
                srv = primary(mig.source)
                extravars.update(lp_mig_key_private=tmp_private, lp_mig_key_public=tmp_public, lp_mig_target_ips=target_ips(mig),
                                 lp_mig_source_address=source_address(mig), lp_mig_source_port=srv.ssh_port)
        if run.kind == RunKind.migration_rollback:
            pass
        db.commit()
        log = StepLog(db, run, masker, MIGRATE_STEP_OF if run.kind == RunKind.migration else {})

        def on_event(event: dict) -> None:
            data = event.get("event_data", {}) or {}
            if event.get("event") == "playbook_on_task_start":
                log.task(str(data.get("task", "")))
            if event.get("stdout"):
                log.line(event["stdout"])
            if event.get("event") == "runner_on_ok" and data.get("task") == REPORT_TASK:
                reports.append((data.get("host"), (data.get("res") or {}).get("msg", {})))
            if event.get("event") in ("runner_on_ok", "runner_on_failed"):
                log.flush()

        playbook = str(get_settings().ansible_dir / "playbooks" / PLAYBOOK)
        outcome = runner(playbook, build_inventory(mig, with_source=with_source), private_key, extravars=extravars,
                         on_event=on_event, timeout=TIMEOUT if run.kind == RunKind.migration else 1800)
        del private_key
        rep = collect(reports)
        bad = {**outcome.unreachable, **outcome.failed}
        if run.kind == RunKind.migration_check:
            result = evaluate_check(mig, rep)
            run.result = {"migration_id": str(mig.id), **result}
            mig.check_result = {**result, "run_id": str(run.id), "at": utcnow().isoformat()}
            if bad and not result["blockers"]:
                host, msg = next(iter(bad.items()))
                _finish(db, run, False, masker(f"{host}: {msg}"))
            else:
                _finish(db, run, True)
            mig.status = "blocked" if result["blockers"] or bad else "ready"
            mig.purpose = "upgrade" if is_upgrade(run) else "migration"
        elif run.kind == RunKind.migration:
            final = bool((run.params or {}).get("final"))
            checks = [{**c, "detail": masker(c["detail"])} for c in evaluate_post(mig, rep, final)]
            groups = [{"hostname": mig.target_site, "address": "", "roles": [], "checks": checks}]
            summary = verify.summarize(groups)
            run.result = {"migration_id": str(mig.id), "final": final, "servers": groups, "summary": summary,
                          "manifest": ((rep.get("source") or {}).get("backup") or {}).get("result")
                          or ((rep.get("target") or {}).get("received") or {}).get("result"),
                          "target_backup": ((rep.get("target") or {}).get("target_backup") or {}).get("summary"),
                          "baseline": ((rep.get("source") or {}).get("at_backup") or {}).get("facts", {}).get("counts"),
                          "after": _brief(((rep.get("target") or {}).get("after") or {}).get("facts") or {}, None)}
            if bad:
                host, msg = next(iter(bad.items()))
                failed_step = next((s for s in run.steps if s.status == RunStepStatus.running), None)
                where = f" at step {failed_step.position} ({failed_step.name})" if failed_step else ""
                _finish(db, run, False, masker(f"Failed{where}: {host}: {msg}"))
                mig.status = "failed"
            elif not summary["passed"]:
                _finish(db, run, False, f"Migrated, but {summary[FAIL]} post-migration check(s) failed")
                mig.status = "failed"
            else:
                _finish(db, run, True)
                mig.status = "migrated" if final or mig.source_kind == "s3" else "trial_done"
                if not existing.is_existing(mig.target):
                    try:
                        v = verify.start(db, mig.target, None)
                        run.result = {**run.result, "verify_run_id": str(v.id)}
                    except verify.QueueUnavailable:
                        pass
        else:
            facts = {side: ((rep.get(side) or {}).get("rolled_back") or {}).get("facts") or {} for side in ("source", "target")}
            run.result = {"migration_id": str(mig.id), "source": _brief(facts["source"], facts["source"].get("frappe_version")),
                          "source_maintenance": facts["source"].get("maintenance_mode"),
                          "target_maintenance": facts["target"].get("maintenance_mode")}
            if bad:
                host, msg = next(iter(bad.items()))
                _finish(db, run, False, masker(f"{host}: {msg}"))
            else:
                _finish(db, run, True)
                mig.status = "rolled_back"
    except Exception as exc:  # noqa: BLE001 — any failure must end the run cleanly
        _finish(db, run, False, masker(str(exc)) or exc.__class__.__name__)
        if mig is not None and run.kind != RunKind.migration_check:
            mig.status = "failed"
    db.commit()
    return run


def queue(db: Session, run: Run) -> None:
    from app.workers import tasks  # noqa: PLC0415

    eta = maintenance.eta_of(run)
    try:
        run.celery_task_id = tasks.enqueue_migration(run.id, eta)
    except Exception:  # noqa: BLE001 — broker down
        run.status = RunStatus.failed
        run.error_summary = "The job queue is unavailable. Is the worker/Redis running?"
        db.commit()
        raise MigrationError(run.error_summary) from None
    db.commit()


# --------------------------------------------------------------------------- cutover


def cutover_items(mig: SiteMigration) -> list[tuple[str, str, bool]]:
    """(id, label, automatic). Automatic items are ticked by Launchpad from the runs."""
    site = mig.target_site
    items = []
    if mig.source_kind == "setup":
        items += [("trial", "Trial migration done and its checks pass", True),
                  ("notice", "Users told about the downtime window", False),
                  ("final", "Final migration: source in maintenance mode, final backup restored on the target", True)]
    else:
        items += [("final", "Migration from the backup in S3 done", True)]
    items += [("checks", "Post-migration checks match: record counts, files, scheduler, processes", True),
              ("login", "Signed in on the target and tested the key workflows", False),
              ("dns", f"DNS for {site} points to the target", False),
              ("ssl", f"SSL certificate on the target is valid for {site}", False),
              ("handover", "Client told the move is done; the source stays in maintenance mode as the rollback copy", False)]
    return items


ROLLBACK_PLAN = [
    "Point DNS for the site back to the source (lower the TTL before the cutover so this is quick).",
    "Run Roll back here: the source leaves maintenance mode and its scheduler resumes; the target goes into maintenance mode.",
    "The source has every record up to the final backup. Anything entered on the target after the cutover must be re-entered.",
]


def checklist(db: Session, mig: SiteMigration) -> list[dict]:
    runs = runs_of(db, mig)
    ok = [r for r in runs if r.kind == RunKind.migration and r.status == RunStatus.succeeded]
    final_ok = [r for r in ok if (r.params or {}).get("final") or mig.source_kind == "s3"]
    auto = {"trial": bool([r for r in ok if not (r.params or {}).get("final")]), "final": bool(final_ok),
            "checks": bool(final_ok) and all((r.result or {}).get("summary", {}).get("passed") for r in final_ok[:1])}
    out = []
    for item_id, label, automatic in cutover_items(mig):
        tick = (mig.cutover or {}).get(item_id) or {}
        out.append({"id": item_id, "label": label, "automatic": automatic,
                    "done": auto.get(item_id, False) if automatic else bool(tick.get("done")),
                    "by": tick.get("by"), "at": tick.get("at"), "note": tick.get("note")})
    return out


def tick(mig: SiteMigration, user: User, item_id: str, done: bool, note: str | None) -> None:
    items = {i: auto for i, _, auto in cutover_items(mig)}
    if item_id not in items:
        raise MigrationError("Unknown checklist item")
    if items[item_id]:
        raise MigrationError("Launchpad ticks this item from the runs")
    cut = dict(mig.cutover or {})
    cut[item_id] = {"done": bool(done), "by": user.full_name, "at": utcnow().isoformat(), "note": (note or "")[:500] or None}
    mig.cutover = cut


def dns_check(mig: SiteMigration, resolver: Callable[[str], list[str]] | None = None) -> dict:
    """Does the site resolve to the target's public web server? Read-only, from Launchpad."""
    def default(host: str) -> list[str]:
        try:
            return sorted({a[4][0] for a in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)})
        except OSError:
            return []

    resolved = (resolver or default)(mig.target_site)
    web = [s for s in mig.target.servers if "web" in s.roles] or [primary(mig.target)]
    ips = sorted({s.public_ip for s in web if s and s.public_ip})
    source_ips = sorted({s.public_ip for s in (mig.source.servers if mig.source else []) if s.public_ip and ("web" in s.roles or "app" in s.roles)})
    return {"site": mig.target_site, "resolved": resolved, "target_ips": ips, "source_ips": source_ips,
            "points_to_target": bool(resolved) and set(resolved) <= set(ips),
            "points_to_source": bool(resolved) and bool(source_ips) and set(resolved) <= set(source_ips)}


# --------------------------------------------------------------------------- views


def summary(db: Session, mig: SiteMigration) -> dict:
    return {
        "id": str(mig.id), "name": mig.name, "client_id": str(mig.client_id), "client_name": mig.client.name,
        "status": mig.status, "status_label": STATUS_LABELS.get(mig.status, mig.status), "purpose": mig.purpose,
        "source_kind": mig.source_kind, "transfer": mig.transfer,
        "source_deployment_id": str(mig.source_deployment_id) if mig.source_deployment_id else None,
        "source_name": (mig.source.name if mig.source else "Backup in S3"), "source_site": mig.source_site,
        "target_deployment_id": str(mig.target_deployment_id), "target_name": mig.target.name, "target_site": mig.target_site,
        "target_frappe_version": mig.target.frappe_version, "created_at": mig.created_at, "updated_at": mig.updated_at,
        "production": is_production(mig.target) or is_production(mig.source),
    }


def detail(db: Session, mig: SiteMigration) -> dict:
    runs = runs_of(db, mig)
    settings = dict(mig.settings or {})
    s3 = dict(settings.get("s3") or {})
    return {
        **summary(db, mig),
        "notes": mig.notes,
        "settings": {**settings, "s3": s3 or None},
        "has_own_s3_keys": _migration_secret(db, mig, "s3_access_key_id") is not None,
        "check": mig.check_result,
        "checklist": checklist(db, mig),
        "rollback_plan": ROLLBACK_PLAN,
        "can_final": mig.source_kind == "setup" and bool(trials(db, mig)),
        "can_rollback": mig.source_kind == "setup" and any(r.kind == RunKind.migration and r.status in (RunStatus.succeeded, RunStatus.failed) for r in runs),
        "runs": [{"id": str(r.id), "kind": r.kind.value, "status": r.status.value, "created_at": r.created_at,
                  "finished_at": r.finished_at, "final": bool((r.params or {}).get("final")),
                  "summary": (r.result or {}).get("summary"), "error_summary": r.error_summary,
                  "approved_at": r.approved_at} for r in runs],
    }


def report_rows(db: Session, dep: Deployment) -> list[dict]:
    """Migrations into this deployment, for the handover report."""
    rows = []
    for mig in db.scalars(select(SiteMigration).where(SiteMigration.target_deployment_id == dep.id).order_by(SiteMigration.created_at)):
        runs = [r for r in runs_of(db, mig) if r.kind == RunKind.migration and r.status == RunStatus.succeeded]
        last = runs[0] if runs else None
        checks = ((last.result or {}).get("servers") or [{}])[0].get("checks", []) if last else []
        rows.append({
            "name": mig.name, "source": f"{mig.source.name} ({mig.source_site})" if mig.source else "Backup files in S3",
            "target_site": mig.target_site, "status": STATUS_LABELS.get(mig.status, mig.status),
            "transfer": "server to server" if mig.transfer == "direct" else "through the client's S3 bucket",
            "finished_at": last.finished_at.strftime("%Y-%m-%d %H:%M UTC") if last and last.finished_at else "-",
            "final": bool(last and (last.params or {}).get("final")),
            "checks": [(c["label"], c["status"].upper(), c["detail"]) for c in checks],
            "cutover": [(i["label"], "done" if i["done"] else "open") for i in checklist(db, mig)],
        })
    return rows

