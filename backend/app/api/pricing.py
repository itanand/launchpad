import uuid

from fastapi import APIRouter, Body, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import CurrentUser, DbSession
from app.models import Intake, UserRole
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
    # Entered price lists (Contabo, bare metal) are compared too: every region that has one.
    cats += [c for c in db.scalars(select(PriceCatalog).where(PriceCatalog.provider.in_(list(pricing.MANUAL)),
                                                             PriceCatalog.status == "ok")) if c.items]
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


# --------------------------------------------------------------------------- entered price lists (Phase 12)


class ManualPriceList(BaseModel):
    provider: str
    region: str = Field(max_length=64)
    source: str = Field(max_length=500)
    currency: str = Field(default="USD", max_length=3)
    items: list[dict] | None = None
    csv: str | None = Field(default=None, max_length=200_000)
    per_gb_month: float | None = Field(default=None, ge=0, le=100)


def _manual_out(cat: PriceCatalog) -> dict:
    return {"provider": cat.provider, "label": pricing.ALL_LABELS.get(cat.provider, cat.provider), "region": cat.region,
            "fetched_at": cat.fetched_at, "stale": pricing.is_stale(cat), "meta": cat.meta, "storage": cat.storage,
            "items": sorted(cat.items, key=lambda x: x["monthly"])}


@router.get("/manual")
def manual_lists(_: CurrentUser, db: DbSession):
    """Price lists entered by hand for providers without a pricing API (Contabo, bare metal)."""
    cats = db.scalars(select(PriceCatalog).where(PriceCatalog.provider.in_(list(pricing.MANUAL))).order_by(PriceCatalog.provider,
                                                                                                         PriceCatalog.region))
    return {"providers": pricing.MANUAL, "max_age_days": pricing.MANUAL_MAX_AGE.days, "lists": [_manual_out(c) for c in cats]}


@router.put("/manual")
def save_manual_list(body: ManualPriceList, user: CurrentUser, request: Request, db: DbSession):
    """Admins only. Replaces the list for that provider + region. Non-USD prices are converted with ECB rates."""
    if user.role != UserRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can maintain price lists")
    try:
        items = body.items if body.items is not None else pricing.parse_csv(body.csv or "")
        cat = pricing.save_manual(db, body.provider, body.region, items, body.source, body.currency, user.email,
                                  per_gb_month=body.per_gb_month)
    except pricing.PricingError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    audit.record(db, AuditAction.PRICE_LIST_UPDATED, actor=user, target_type="price_list", target_id=f"{cat.provider}/{cat.region}",
                 details={"provider": cat.provider, "region": cat.region, "plans": len(cat.items), "currency": body.currency.upper(),
                          "source": cat.meta.get("source")}, request=request)
    db.commit()
    return _manual_out(cat)


@router.delete("/manual/{provider}/{region}", status_code=status.HTTP_204_NO_CONTENT)
def delete_manual_list(provider: str, region: str, user: CurrentUser, request: Request, db: DbSession):
    if user.role != UserRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an admin can maintain price lists")
    cat = pricing.catalog(db, provider, region) if provider in pricing.MANUAL else None
    if cat is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such price list")
    db.delete(cat)
    audit.record(db, AuditAction.PRICE_LIST_DELETED, actor=user, target_type="price_list", target_id=f"{provider}/{region}",
                 request=request)
    db.commit()
