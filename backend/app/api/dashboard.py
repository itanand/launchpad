"""One call for the internal dashboard: counts, what needs attention, recent activity, site health."""

from datetime import timedelta

from fastapi import APIRouter
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core.deps import CurrentUser, DbSession
from app.models import Client, Deployment, Intake, Run, RunKind, RunStatus, Server
from app.models.base import utcnow
from app.models.pricing import PriceCatalog
from app.services import deploy, pricing

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


def _latest(runs: list[Run], kind: RunKind) -> Run | None:
    items = [r for r in runs if r.kind == kind]
    return max(items, key=lambda r: r.created_at) if items else None


@router.get("/summary")
def summary(_: CurrentUser, db: DbSession):
    deps = db.scalars(select(Deployment).options(selectinload(Deployment.runs), selectinload(Deployment.client),
                                                 selectinload(Deployment.servers))).all()
    attention, health = [], {"healthy": 0, "issues": 0, "unverified": 0}
    reports = 0
    for d in deps:
        runs = list(d.runs)
        plan, ex, ver = _latest(runs, RunKind.plan), _latest(runs, RunKind.execute), _latest(runs, RunKind.verify)
        base = {"deployment_id": str(d.id), "site_name": d.site_name, "client_name": d.client.name,
                "production": deploy.requires_admin(d)}
        if plan and plan.status == RunStatus.succeeded and not any(r.plan_run_id == plan.id for r in runs):
            attention.append({**base, "kind": "approval", "run_id": str(plan.id), "text": "Plan ready for approval",
                              "at": plan.finished_at})
        if ex and ex.status == RunStatus.failed:
            failed = (ex.result or {}).get("failure", {}) or {}
            attention.append({**base, "kind": "failed_install", "run_id": str(ex.id),
                              "text": f"Install stopped{' at ' + failed['step_name'] if failed.get('step_name') else ''}: resume it",
                              "at": ex.finished_at})
        if any(r.kind == RunKind.execute and r.status == RunStatus.succeeded for r in runs):
            reports += 1
            if ver is None:
                health["unverified"] += 1
            elif ver.status == RunStatus.succeeded:
                health["healthy"] += 1
            elif ver.status == RunStatus.failed:
                health["issues"] += 1
                attention.append({**base, "kind": "verify_failed", "run_id": str(ver.id),
                                  "text": ver.error_summary or "Verification failed", "at": ver.finished_at})
            else:
                health["unverified"] += 1
    attention.sort(key=lambda a: str(a["at"] or ""), reverse=True)

    since = utcnow() - timedelta(days=7)
    week = db.execute(select(Run.status, func.count()).where(Run.created_at >= since).group_by(Run.status)).all()
    recent = db.scalars(select(Run).options(selectinload(Run.deployment).selectinload(Deployment.client))
                        .order_by(Run.created_at.desc()).limit(8)).all()

    cats = []
    for provider, region in pricing.regions(db).items():
        cat = pricing.catalog(db, provider, region)
        cats.append({"provider": provider, "label": pricing.LABELS[provider], "region": region,
                     "status": cat.status if cat else "never", "fetched_at": cat.fetched_at if cat else None,
                     "stale": pricing.is_stale(cat)})

    return {
        "counts": {
            "clients": db.scalar(select(func.count()).select_from(Client)) or 0,
            "deployments": len(deps),
            "servers": db.scalar(select(func.count()).select_from(Server)) or 0,
            "production_deployments": sum(1 for d in deps if deploy.requires_admin(d)),
            "intakes": db.scalar(select(func.count()).select_from(Intake)) or 0,
            "reports": reports,
            "price_catalogs": db.scalar(select(func.count()).select_from(PriceCatalog).where(PriceCatalog.status == "ok")) or 0,
        },
        "by_tier": {str(t): sum(1 for d in deps if d.tier == t) for t in (1, 2, 3)},
        "by_status": {s: sum(1 for d in deps if d.status.value == s) for s in sorted({d.status.value for d in deps})},
        "health": health,
        "attention": attention[:10],
        "runs_7d": {s.value: n for s, n in week},
        "recent_runs": [
            {"id": str(r.id), "kind": r.kind.value, "status": r.status.value, "created_at": r.created_at,
             "site_name": r.deployment.site_name, "client_name": r.deployment.client.name}
            for r in recent
        ],
        "pricing": cats,
    }


@router.get("/certificates")
def certificates(_: CurrentUser, db: DbSession):
    """SSL certificates of every site: days left and renewal status (Phase 16). Checked daily from Launchpad."""
    from app.services import security_monitor  # noqa: PLC0415

    return security_monitor.certificates(db)
