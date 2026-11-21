"""Cached provider pricing (Phase 8). Refresh daily (Celery beat) or on demand; never hardcoded."""

from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.base import utcnow
from app.models.pricing import PriceCatalog
from app.services import integrations
from app.services.masking import Masker
from app.services.pricing.providers import FETCHERS, LABELS, PricingError, usd_per

__all__ = ["FETCHERS", "LABELS", "MANUAL", "ALL_LABELS", "PricingError", "regions", "credentials", "refresh", "catalog",
           "is_stale", "save_manual", "parse_csv"]

# Providers without a pricing API (Phase 12). An admin enters their price list, with where it came from;
# it's stored like a fetched catalog (meta.manual = true) and flagged for review after MANUAL_MAX_AGE.
MANUAL = {"contabo": "Contabo", "bare_metal": "Bare metal / colocation"}
ALL_LABELS = {**LABELS, **MANUAL}
MANUAL_MAX_AGE = timedelta(days=90)
MAX_ITEMS = 500


def regions(db: Session | None = None, client_id=None) -> dict[str, str]:
    """Provider -> region, from PRICING_REGIONS ("aws=ap-south-1,azure=centralindia,...").

    With a db session: the client's setting, else the all-clients setting, else .env."""
    raw = integrations.value(db, "PRICING_REGIONS", client_id) if db is not None else get_settings().pricing_regions
    out = {}
    for part in (raw or get_settings().pricing_regions).split(","):
        k, _, v = part.partition("=")
        if k.strip() in FETCHERS and v.strip():
            out[k.strip()] = v.strip()
    return out


# Fetcher credential name -> integration setting, per provider (Azure needs none).
PROVIDER_CREDS: dict[str, dict[str, str]] = {
    "aws": {"aws_access_key_id": "AWS_PRICING_ACCESS_KEY_ID", "aws_secret_access_key": "AWS_PRICING_SECRET_ACCESS_KEY"},
    "azure": {},
    "gcp": {"gcp_api_key": "GCP_BILLING_API_KEY"},
    "digitalocean": {"digitalocean_token": "DIGITALOCEAN_TOKEN"},
    "hetzner": {"hcloud_token": "HCLOUD_TOKEN"},
}
# The setting that tells whether a provider is configured.
PROVIDER_CRED = {p: next(iter(c.values())) for p, c in PROVIDER_CREDS.items() if c}


def credentials(db: Session | None = None, client_id=None, provider: str | None = None) -> dict:
    """Pricing API credentials: the client's, else all clients', else .env. Only `provider`'s if given."""
    needed = PROVIDER_CREDS.get(provider, {}) if provider else {k: v for c in PROVIDER_CREDS.values() for k, v in c.items()}
    if db is None:
        s = get_settings()
        return {k: getattr(s, v.lower()) for k, v in needed.items()}
    return {k: integrations.value(db, v, client_id, purpose="pricing refresh") for k, v in needed.items()}


def catalog(db: Session, provider: str, region: str) -> PriceCatalog | None:
    return db.scalar(select(PriceCatalog).where(PriceCatalog.provider == provider, PriceCatalog.region == region))


def is_stale(cat: PriceCatalog | None) -> bool:
    if cat is None or cat.fetched_at is None:
        return True
    fetched = cat.fetched_at if cat.fetched_at.tzinfo else cat.fetched_at.replace(tzinfo=utcnow().tzinfo)
    if (cat.meta or {}).get("manual"):
        return utcnow() - fetched > MANUAL_MAX_AGE
    return utcnow() - fetched > timedelta(hours=get_settings().pricing_max_age_hours)


def refresh(db: Session, provider: str, region: str, http: httpx.Client | None = None, client_id=None,
            **fetch_kw) -> PriceCatalog:
    """Fetch one provider/region and store it in USD. On failure keep the old items and record the error."""
    cat = catalog(db, provider, region) or PriceCatalog(provider=provider, region=region, items=[], storage={}, meta={})
    db.add(cat)
    creds = credentials(db, client_id, provider)
    mask = Masker([v for v in creds.values() if v])
    client = http or httpx.Client(timeout=60, follow_redirects=True)
    try:
        data = FETCHERS[provider](region, client, creds, **fetch_kw)
        if not data["items"]:
            raise PricingError(f"No instance prices returned for {region}. Is the region name right?")
        currency = data["meta"].get("currency", "USD")
        fx = usd_per(currency, client)
        for it in data["items"]:
            it["monthly"] = round(it["monthly"] * fx, 4)
        st = data["storage"]
        if st.get("per_gb_month") is not None:
            st["per_gb_month"] = round(st["per_gb_month"] * fx, 5)
        for t in st.get("tiers") or []:
            t["monthly"] = round(t["monthly"] * fx, 4)
        cat.items, cat.storage = data["items"], st
        cat.meta = {**data["meta"], "original_currency": currency, "usd_per_unit": round(fx, 6), "count": len(data["items"])}
        cat.status, cat.error, cat.fetched_at = "ok", None, utcnow()
    except Exception as exc:  # noqa: BLE001 — every failure is recorded, never raised to the caller
        cat.status = "error"
        cat.error = mask(f"{exc.__class__.__name__}: {exc}")[:1000]
    finally:
        if http is None:
            client.close()
    db.commit()
    return cat


def refresh_all(db: Session, only_stale: bool = False) -> list[PriceCatalog]:
    out = []
    for provider, region in regions(db).items():
        cat = catalog(db, provider, region)
        if only_stale and not is_stale(cat):
            continue
        out.append(refresh(db, provider, region))
    return out


# --------------------------------------------------------------------------- entered price lists (Phase 12)


def parse_csv(text: str) -> list[dict]:
    """"sku,vcpu,ram_gb,monthly[,disk_gb]" per line; a header line and blank lines are skipped."""
    items = []
    for n, line in enumerate((text or "").splitlines(), 1):
        parts = [p.strip() for p in line.split(",")]
        if not line.strip() or parts[0].lower() in ("sku", "name", "plan"):
            continue
        if len(parts) < 4:
            raise PricingError(f"Line {n}: expected sku, vcpu, ram_gb, monthly[, disk_gb]")
        try:
            items.append({"sku": parts[0], "vcpu": float(parts[1]), "ram_gb": float(parts[2]), "monthly": float(parts[3]),
                          "disk_included_gb": int(float(parts[4])) if len(parts) > 4 and parts[4] else 0})
        except ValueError:
            raise PricingError(f"Line {n}: vcpu, ram_gb, monthly and disk_gb must be numbers") from None
    return items


def save_manual(db: Session, provider: str, region: str, items: list[dict], source: str, currency: str, actor_email: str,
                http: httpx.Client | None = None, per_gb_month: float | None = None) -> PriceCatalog:
    """Store an entered price list in USD. Raises PricingError on bad input."""
    if provider not in MANUAL:
        raise PricingError(f"Only {', '.join(MANUAL)} price lists are entered by hand; the others come from provider APIs")
    region = (region or "").strip()
    if not region or len(region) > 64:
        raise PricingError("Region (or location) is required, up to 64 characters")
    if not (source or "").strip():
        raise PricingError("Say where the prices come from (the provider's price page and date, or the quote)")
    if not items or len(items) > MAX_ITEMS:
        raise PricingError(f"Enter between 1 and {MAX_ITEMS} plans")
    clean, seen = [], set()
    for it in items:
        sku = str(it.get("sku") or "").strip()[:64]
        try:
            vcpu, ram, monthly = float(it["vcpu"]), float(it["ram_gb"]), float(it["monthly"])
            disk = int(it.get("disk_included_gb") or 0)
        except (KeyError, TypeError, ValueError):
            raise PricingError(f"Plan {sku or '?'}: vcpu, ram_gb and monthly are required numbers") from None
        if not sku or sku in seen:
            raise PricingError(f"Plan names must be present and unique ({sku or 'empty'})")
        if not (0 < vcpu <= 512 and 0 < ram <= 8192 and 0 < monthly <= 100_000 and 0 <= disk <= 100_000):
            raise PricingError(f"Plan {sku}: values out of range")
        seen.add(sku)
        clean.append({"sku": sku, "vcpu": vcpu, "ram_gb": ram, "monthly": monthly, "disk_included_gb": disk})
    currency = (currency or "USD").upper()
    client = http or httpx.Client(timeout=30, follow_redirects=True)
    try:
        fx = usd_per(currency, client)
    except Exception as exc:  # noqa: BLE001
        raise PricingError(f"Couldn't convert {currency} to USD: {exc}") from None
    finally:
        if http is None:
            client.close()
    cat = catalog(db, provider, region) or PriceCatalog(provider=provider, region=region, items=[], storage={}, meta={})
    db.add(cat)
    cat.items = [{**i, "monthly": round(i["monthly"] * fx, 4), "family": "entered"} for i in clean]
    cat.storage = {"per_gb_month": round(per_gb_month * fx, 5) if per_gb_month else None, "product": "entered"}
    cat.meta = {"manual": True, "source": source.strip()[:500], "entered_by": actor_email, "original_currency": currency,
                "usd_per_unit": round(fx, 6), "count": len(clean)}
    cat.status, cat.error, cat.fetched_at = "ok", None, utcnow()
    db.flush()
    return cat
