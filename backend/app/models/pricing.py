from datetime import datetime

from sqlalchemy import JSON, DateTime, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk


class PriceCatalog(UUIDPk, Timestamps, Base):
    """Cached on-demand prices for one provider + region (Phase 8). Fetched from provider APIs only."""

    __tablename__ = "price_catalogs"
    __table_args__ = (UniqueConstraint("provider", "region", name="uq_price_catalogs_provider_region"),)

    provider: Mapped[str] = mapped_column(String(32), index=True)
    region: Mapped[str] = mapped_column(String(64))
    # "ok" or "error". On error the previous items are kept, so a failed refresh never empties a catalog.
    status: Mapped[str] = mapped_column(String(16), default="ok")
    error: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # [{"sku", "vcpu", "ram_gb", "monthly", "disk_included_gb", "family"}], monthly in USD.
    items: Mapped[list] = mapped_column(JSON, default=list)
    # {"per_gb_month": float | None, "tiers": [{"size_gb", "monthly"}] | None, "product": str}
    storage: Mapped[dict] = mapped_column(JSON, default=dict)
    # Where the numbers came from: API, original currency, FX rate used.
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
