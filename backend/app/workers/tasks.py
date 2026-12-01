import uuid

from app.db import SessionLocal
from app.models import Run
from app.workers.celery_app import celery_app


@celery_app.task(name="launchpad.ping")
def ping() -> str:
    """Smoke-test task: `celery -A app.workers.celery_app call launchpad.ping`."""
    return "pong"


@celery_app.task(name="launchpad.preflight", acks_late=True)
def preflight(run_id: str) -> str:
    from app.services import preflight as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_preflight(run_id: uuid.UUID) -> str:
    """Queue a preflight run. Returns the Celery task id. Patched in tests."""
    result = preflight.apply_async(args=[str(run_id)], retry=False)
    return result.id


@celery_app.task(name="launchpad.deploy", acks_late=False)
def deploy_run(run_id: str) -> str:
    """Plan (check mode) or execute (approved) run. Not acks_late: never re-run an install twice."""
    from app.services import deploy as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_deploy(run_id: uuid.UUID, eta=None) -> str:
    """Queue a plan/execute run (an approved install may wait for a maintenance window: eta). Patched in tests."""
    result = deploy_run.apply_async(args=[str(run_id)], eta=eta, retry=False)
    return result.id


@celery_app.task(name="launchpad.verify", acks_late=True)
def verify_run(run_id: str) -> str:
    """Post-install verification. Read-only, so it is safe to retry."""
    from app.services import verify as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_verify(run_id: uuid.UUID) -> str:
    """Queue a verify run. Returns the Celery task id. Patched in tests."""
    result = verify_run.apply_async(args=[str(run_id)], retry=False)
    return result.id


@celery_app.task(name="launchpad.restore_test", acks_late=False)
def restore_test_run(run_id: str) -> str:
    """Approved restore test. Not acks_late: a lost worker shouldn't start the import again unasked."""
    from app.services import restore_test as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_restore_test(run_id: uuid.UUID) -> str:
    """Queue a restore test. Patched in tests."""
    return restore_test_run.apply_async(args=[str(run_id)], retry=False).id


@celery_app.task(name="launchpad.refresh_pricing")
def refresh_pricing(provider: str | None = None, region: str | None = None, only_stale: bool = False,
                    client_id: str | None = None) -> int:
    """Fetch provider prices into the cache. Read-only calls to provider pricing APIs."""
    from app.services import pricing  # noqa: PLC0415

    with SessionLocal() as db:
        cid = uuid.UUID(client_id) if client_id else None
        if provider:
            pricing.refresh(db, provider, region or pricing.regions(db, cid).get(provider, ""), client_id=cid)
            db.commit()
            return 1
        if cid:
            for p, r in pricing.regions(db, cid).items():
                pricing.refresh(db, p, r, client_id=cid)
            db.commit()
            return len(pricing.regions(db, cid))
        return len(pricing.refresh_all(db, only_stale=only_stale))


def enqueue_pricing_refresh(provider: str | None, region: str | None, client_id: str | None = None) -> str:
    """Queue a pricing refresh (with a client's own credentials/regions if client_id). Patched in tests."""
    return refresh_pricing.apply_async(kwargs={"provider": provider, "region": region, "client_id": client_id}, retry=False).id


@celery_app.task(name="launchpad.usage", acks_late=True)
def usage_run(run_id: str) -> str:
    """Read-only usage collection (Phase 9)."""
    from app.services import optimize  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        optimize.execute(db, run)
        return run.status.value


def enqueue_usage(run_id: uuid.UUID) -> str:
    """Queue a usage run. Patched in tests."""
    return usage_run.apply_async(args=[str(run_id)], retry=False).id


@celery_app.task(name="launchpad.monitoring_maintenance")
def monitoring_maintenance() -> dict:
    """Hourly: roll raw agent samples up into hourly rows and purge data past retention."""
    from app.services import monitoring  # noqa: PLC0415

    with SessionLocal() as db:
        return monitoring.maintenance(db)


@celery_app.task(name="launchpad.evaluate_alerts")
def evaluate_alerts() -> dict:
    """Every minute: evaluate alert rules against stored monitoring data (read-only on servers)."""
    from app.services import alerts  # noqa: PLC0415

    with SessionLocal() as db:
        return alerts.evaluate(db)


@celery_app.task(name="launchpad.notify_incident", acks_late=True)
def notify_incident(incident_id: str, kind: str) -> int:
    """Send one incident notification by email/Slack. Each attempt is recorded on the incident timeline."""
    from app.services import notify  # noqa: PLC0415

    with SessionLocal() as db:
        return len(notify.notify_incident(db, uuid.UUID(incident_id), kind))


def enqueue_notification(incident_id: uuid.UUID, kind: str) -> str:
    """Queue an incident notification. Patched in tests."""
    return notify_incident.apply_async(args=[str(incident_id), kind], retry=False).id


@celery_app.task(name="launchpad.infra_run", acks_late=False)
def infra_run(run_id: str) -> str:
    """Terraform plan, or apply of an approved plan. Not acks_late: never apply twice unasked."""
    from app.models.iac import InfraRun  # noqa: PLC0415
    from app.services import iac  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(InfraRun, uuid.UUID(run_id))
        if run is None:
            return "missing"
        iac.execute(db, run)
        return run.status


def enqueue_infra(run_id: uuid.UUID) -> str:
    """Queue a Terraform run. Patched in tests."""
    return infra_run.apply_async(args=[str(run_id)], retry=False).id


@celery_app.task(name="launchpad.investigate", acks_late=True)
def investigate_incident(investigation_id: str) -> str:
    """AI investigation of one incident (Phase 11). Reads stored data only; changes nothing on servers."""
    from app.models.ai import AIInvestigation  # noqa: PLC0415
    from app.services import investigate as svc  # noqa: PLC0415

    with SessionLocal() as db:
        inv = db.get(AIInvestigation, uuid.UUID(investigation_id))
        if inv is None or inv.status not in ("queued", "running"):
            return "skipped"
        svc.run(db, inv)
        return inv.status


def enqueue_investigation(investigation_id: uuid.UUID) -> str:
    """Queue an AI investigation. Patched in tests."""
    return investigate_incident.apply_async(args=[str(investigation_id)], retry=False).id


@celery_app.task(name="launchpad.security_scan", acks_late=True)
def security_scan_run(run_id: str) -> str:
    """Security scan (Phase 19A). Read-only, so it is safe to retry."""
    from app.services import security as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_security_scan(run_id: uuid.UUID) -> str:
    """Queue a security scan. Patched in tests."""
    return security_scan_run.apply_async(args=[str(run_id)], retry=False).id


@celery_app.task(name="launchpad.security_op", acks_late=False)
def security_op(run_id: str) -> str:
    """Hardening or patch plan/run (Phase 19B/C). Not acks_late: never apply a change twice unasked."""
    from app.services import security_ops as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_security_op(run_id: uuid.UUID, eta=None) -> str:
    """Queue a hardening/patch run; an approved patch waits for its downtime window (eta). Patched in tests."""
    return security_op.apply_async(args=[str(run_id)], eta=eta, retry=False).id


@celery_app.task(name="launchpad.security_daily")
def security_daily() -> dict:
    """Daily (Phase 19D): check every site's certificate, and start the scheduled security scans that are due."""
    from app.services import security_monitor  # noqa: PLC0415

    with SessionLocal() as db:
        return security_monitor.daily(db)


@celery_app.task(name="launchpad.hosting_run", acks_late=False)
def hosting_run(run_id: str) -> str:
    """App deploy/rollback or action (Phase 18). Not acks_late: never deploy twice unasked."""
    from app.services import hosting as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_hosting(run_id: uuid.UUID) -> str:
    """Queue an approved app run. Patched in tests."""
    return hosting_run.apply_async(args=[str(run_id)], retry=False).id


@celery_app.task(name="launchpad.migration", acks_late=False)
def migration_run(run_id: str) -> str:
    """Site migration check, migration or rollback (Phase 15). Not acks_late: never restore twice unasked."""
    from app.services import migration as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_migration(run_id: uuid.UUID, eta=None) -> str:
    """Queue a migration run (an approved one may wait for a maintenance window: eta). Patched in tests."""
    return migration_run.apply_async(args=[str(run_id)], eta=eta, retry=False).id


@celery_app.task(name="launchpad.day2", acks_late=False)
def day2_run(run_id: str) -> str:
    """Day-2 change plan or approved change (Phase 16). Not acks_late: never apply a change twice unasked."""
    from app.services import day2 as svc  # noqa: PLC0415

    with SessionLocal() as db:
        run = db.get(Run, uuid.UUID(run_id))
        if run is None:
            return "missing"
        svc.execute(db, run)
        return run.status.value


def enqueue_day2(run_id: uuid.UUID, eta=None) -> str:
    """Queue a day-2 plan or change; an approved change may wait for the client's maintenance window. Patched in tests."""
    return day2_run.apply_async(args=[str(run_id)], eta=eta, retry=False).id


# --------------------------------------------------------------------------- Shield (Phase 20)


@celery_app.task(name="launchpad.exposure_scan", acks_late=True)
def exposure_scan(scan_id: str) -> str:
    """External port scan of one in-scope IP (nmap on this worker). Read-only, safe to retry."""
    from app.models import ExposureScan  # noqa: PLC0415
    from app.services import exposure  # noqa: PLC0415

    with SessionLocal() as db:
        scan = db.get(ExposureScan, uuid.UUID(scan_id))
        if scan is None or scan.status not in ("queued", "running"):
            return "skipped"
        exposure.execute(db, scan)
        return scan.status


def enqueue_exposure_scan(scan_id: uuid.UUID) -> str:
    """Queue an exposure scan. Patched in tests."""
    return exposure_scan.apply_async(args=[str(scan_id)], retry=False).id


@celery_app.task(name="launchpad.code_check_repo", acks_late=True)
def code_check_repo(client_id: str, deployment_id: str, app_name: str, repo: str, branch: str, run_id: str | None = None) -> str:
    """Code checks of a custom Frappe app in a temporary clone on this worker (deleted afterwards)."""
    from app.services import codecheck  # noqa: PLC0415

    with SessionLocal() as db:
        check = codecheck.check_repo(db, client_id=uuid.UUID(client_id), deployment_id=uuid.UUID(deployment_id),
                                     app_name=app_name, repo=repo, branch=branch,
                                     run_id=uuid.UUID(run_id) if run_id else None)
        return check.status


def enqueue_code_check_repo(client_id: str, deployment_id: str, app_name: str, repo: str, branch: str,
                            run_id: str | None = None) -> str:
    """Queue a custom Frappe app check. Patched in tests."""
    return code_check_repo.apply_async(args=[client_id, deployment_id, app_name, repo, branch, run_id], retry=False).id


@celery_app.task(name="launchpad.new_location_email", acks_late=True)
def new_location_email(to: list[str], account: str, where: str, ip: str, at: str, agent: str) -> str:
    from app.services import notify  # noqa: PLC0415

    with SessionLocal() as db:
        return notify.send_new_location(db, to, account, where, ip, at, agent)


def enqueue_new_location_email(to: list[str], account: str, where: str, ip: str, at: str, agent: str) -> str:
    """Queue the new-location email. Patched in tests."""
    return new_location_email.apply_async(args=[to, account, where, ip, at, agent], retry=False).id


@celery_app.task(name="launchpad.shield_hourly")
def shield_hourly() -> dict:
    """Hourly: start the scheduled exposure scans that are due."""
    from app.services import exposure  # noqa: PLC0415

    with SessionLocal() as db:
        return exposure.run_schedules(db)


@celery_app.task(name="launchpad.shield_daily")
def shield_daily() -> dict:
    """Daily: refresh the DB-IP Lite files when a new month's are out, and record every client's Shield score."""
    from app.services import geoip, shield  # noqa: PLC0415

    out = {"geoip": geoip.refresh()}
    with SessionLocal() as db:
        out["scores"] = shield.snapshot_scores(db)
    return out


@celery_app.task(name="launchpad.geoip_refresh")
def geoip_refresh() -> dict:
    """Download the DB-IP Lite files when missing or from an earlier month (queued when a worker starts)."""
    from app.services import geoip  # noqa: PLC0415

    return geoip.refresh()


# --------------------------------------------------------------------------- client portal (Phase 21)


@celery_app.task(name="launchpad.site_uptime")
def site_uptime() -> int:
    """Every 5 minutes: Launchpad's own HTTPS check of every site it installed (client dashboard uptime)."""
    from app.services import portal  # noqa: PLC0415

    with SessionLocal() as db:
        n = portal.check_uptime(db)
        db.commit()
        return n
