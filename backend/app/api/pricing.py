import uuid

from fastapi import APIRouter, Body, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import select

from app.core.deps import CurrentUser, DbSession
from app.models import Intake
from app.models.pricing import PriceCatalog
from app.services import audit, integrations, pricing
from app.services.audit import AuditAction
from app.services.pricing import estimate as est_svc
from app.workers import tasks

router = APIRouter(prefix="/pricing", tags=["pricing"])

def _parse_regions(db, raw: str | None, client_id=None) -> dict[str, str]:
    regs = pricing.regions(db, client_id)
    for part in (raw or "").split(","):
        k, _, v = part.partition(":")
        if k.strip() in pricing.FETCHERS and v.strip():
            regs[k.strip()] = v.strip()
    return regs


@router.get("/catalogs")
def catalogs(_: CurrentUser, db: DbSession, client_id: uuid.UUID | None = None):
    out = []
    for provider, region in pricing.regions(db, client_id).items():
        cat = pricing.catalog(db, provider, region)
        need = pricing.PROVIDER_CRED.get(provider)
        out.append({
            "provider": provider, "label": pricing.LABELS[provider], "region": region,
            "configured": not need or integrations.is_set(db, need, client_id),
            "status": cat.status if cat else "never", "error": cat.error if cat else None,
            "fetched_at": cat.fetched_at if cat else None, "count": len(cat.items) if cat else 0,
            "stale": pricing.is_stale(cat), "source": (cat.meta or {}).get("source") if cat else None,
        })
    return out


@router.post("/refresh", status_code=status.HTTP_202_ACCEPTED)
def refresh(user: CurrentUser, request: Request, db: DbSession,
            provider: str | None = Body(default=None, embed=True), region: str | None = Body(default=None, embed=True),
            client_id: uuid.UUID | None = Body(default=None, embed=True)):
    if provider and provider not in pricing.FETCHERS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Unknown provider {provider}")
    try:
        task_id = tasks.enqueue_pricing_refresh(provider, region, str(client_id) if client_id else None)
    except Exception:  # noqa: BLE001 — broker down
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="The job queue is unavailable. Is the worker/Redis running?") from None
    audit.record(db, AuditAction.PRICING_REFRESHED, actor=user, details={"provider": provider or "all", "region": region}, request=request)
    db.commit()
    return {"task_id": task_id}


def _estimate(db, intake_id: uuid.UUID, regions: str | None) -> tuple[Intake, dict]:
    intake = db.get(Intake, intake_id)
    if not intake:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Intake not found")
    cats = []
    for provider, region in _parse_regions(db, regions, intake.client_id).items():
        cat = pricing.catalog(db, provider, region) or PriceCatalog(
            provider=provider, region=region, status="never", error="Not fetched yet: click Refresh prices", items=[], storage={}, meta={})
        cats.append(cat)
    return intake, est_svc.estimate(intake.recommendation, cats)


@router.get("/estimate")
def estimate(_: CurrentUser, db: DbSession, intake: uuid.UUID, regions: str | None = None):
    i, est = _estimate(db, intake, regions)
    return {**est, "intake": {"id": str(i.id), "name": i.name, "client_name": i.client.name}, "recommendation": i.recommendation}


@router.get("/estimate.csv", response_class=PlainTextResponse)
def estimate_csv(user: CurrentUser, request: Request, db: DbSession, intake: uuid.UUID, regions: str | None = None):
    i, est = _estimate(db, intake, regions)
    audit.record(db, AuditAction.ESTIMATE_EXPORTED, actor=user, target_type="intake", target_id=str(i.id),
                 details={"format": "csv"}, request=request)
    db.commit()
    return PlainTextResponse(est_svc.to_csv(est), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="estimate-{i.client.code}.csv"'})


@router.get("/estimate.md", response_class=PlainTextResponse)
def estimate_md(user: CurrentUser, request: Request, db: DbSession, intake: uuid.UUID, regions: str | None = None):
    i, est = _estimate(db, intake, regions)
    audit.record(db, AuditAction.ESTIMATE_EXPORTED, actor=user, target_type="intake", target_id=str(i.id),
                 details={"format": "md"}, request=request)
    db.commit()
    return PlainTextResponse(est_svc.to_markdown(est, f"{i.client.name}: {i.name}"), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="estimate-{i.client.code}.md"'})


@router.get("/catalogs/{provider}/{region}")
def catalog_items(provider: str, region: str, _: CurrentUser, db: DbSession):
    cat = db.scalar(select(PriceCatalog).where(PriceCatalog.provider == provider, PriceCatalog.region == region))
    if not cat:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not fetched yet")
    return {"provider": provider, "region": region, "fetched_at": cat.fetched_at, "meta": cat.meta, "storage": cat.storage,
            "items": sorted(cat.items, key=lambda x: x["monthly"])}
