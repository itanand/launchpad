"""Map sized servers to the nearest instance per provider and build a monthly estimate (Phase 8)."""

import csv
import io

from app.models.base import utcnow
from app.models.pricing import PriceCatalog
from app.services.pricing.providers import LABELS

RAM_SLACK = 0.95  # providers quote GiB, sizing uses GB; allow 5% so a "16 GB" need matches a 15.x GiB shape


def nearest(items: list[dict], vcpu: float, ram_gb: float) -> dict | None:
    """Cheapest instance with at least the vCPU and RAM required (ties: fewer vCPU, then less RAM)."""
    fits = [i for i in items if i["vcpu"] >= vcpu and i["ram_gb"] >= ram_gb * RAM_SLACK]
    return min(fits, key=lambda i: (i["monthly"], i["vcpu"], i["ram_gb"]), default=None)


def storage_cost(storage: dict, disk_gb: float, included_gb: int) -> tuple[float | None, str]:
    extra = max(0.0, disk_gb - included_gb)
    if extra == 0:
        return 0.0, f"{disk_gb:g} GB included" if included_gb else ""
    if storage.get("per_gb_month") is not None:
        return round(extra * storage["per_gb_month"], 2), f"{extra:g} GB {storage.get('product', 'disk')}"
    tiers = storage.get("tiers") or []
    tier = next((t for t in tiers if t["size_gb"] >= extra), None)
    if tier:
        return round(tier["monthly"], 2), f"{tier.get('name', '')} {tier['size_gb']} GB {storage.get('product', '')}".strip()
    return None, f"{extra:g} GB extra disk: the provider's API gives no price for it"


def price_tier(cat: PriceCatalog, layout: dict) -> dict:
    lines, total, complete = [], 0.0, True
    for s in layout["servers"]:
        inst = nearest(cat.items, s["vcpu"], s["ram_gb"])
        if inst is None:
            lines.append({**s, "sku": None, "note": "No instance this large in the catalog"})
            complete = False
            continue
        disk, note = storage_cost(cat.storage, s["disk_gb"], inst["disk_included_gb"])
        each = inst["monthly"] + (disk or 0)
        complete = complete and disk is not None
        lines.append({**s, "sku": inst["sku"], "sku_vcpu": inst["vcpu"], "sku_ram_gb": inst["ram_gb"],
                      "compute_monthly": round(inst["monthly"], 2), "storage_monthly": disk, "storage_note": note,
                      "monthly_each": round(each, 2), "monthly_total": round(each * s["count"], 2)})
        total += each * s["count"]
    return {"servers": lines, "monthly_total": round(total, 2), "complete": complete}


def estimate(recommendation: dict, catalogs: list[PriceCatalog]) -> dict:
    providers = []
    for cat in catalogs:
        label = LABELS.get(cat.provider) or {"contabo": "Contabo", "bare_metal": "Bare metal / colocation"}.get(cat.provider, cat.provider)
        entry = {"provider": cat.provider, "label": label + (" (entered prices)" if (cat.meta or {}).get("manual") else ""), "region": cat.region,
                 "fetched_at": cat.fetched_at, "status": cat.status, "error": cat.error, "meta": cat.meta, "tiers": {}}
        if cat.items:
            entry["tiers"] = {t: price_tier(cat, lay) for t, lay in recommendation["tiers"].items()}
        providers.append(entry)
    cheapest = {}
    for t in ("1", "2", "3"):
        priced = [(p["tiers"][t]["monthly_total"], p["provider"]) for p in providers
                  if p["tiers"].get(t) and p["tiers"][t]["complete"]]
        cheapest[t] = min(priced)[1] if priced else None
    return {"generated_at": utcnow(), "recommended_tier": recommendation["recommended_tier"], "currency": "USD",
            "providers": providers, "cheapest": cheapest,
            "disclaimer": "On-demand list prices from each provider's API, before tax, discounts, bandwidth and support. "
                          "Monthly = hourly x 730."}


def to_csv(est: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["provider", "region", "tier", "role", "count", "need_vcpu", "need_ram_gb", "need_disk_gb", "instance",
                "instance_vcpu", "instance_ram_gb", "compute_usd_month", "storage_usd_month", "total_usd_month", "note"])
    for p in est["providers"]:
        for t, tier in p["tiers"].items():
            for s in tier["servers"]:
                w.writerow([p["label"], p["region"], t, s["role"], s["count"], s["vcpu"], s["ram_gb"], s["disk_gb"],
                            s.get("sku") or "", s.get("sku_vcpu", ""), s.get("sku_ram_gb", ""), s.get("compute_monthly", ""),
                            "" if s.get("storage_monthly") is None else s["storage_monthly"], s.get("monthly_total", ""),
                            s.get("storage_note") or s.get("note", "")])
    return buf.getvalue()


def to_markdown(est: dict, title: str) -> str:
    rows = ["| Provider | Region | Tier 1 | Tier 2 | Tier 3 |", "|---|---|---:|---:|---:|"]
    for p in est["providers"]:
        cells = []
        for t in ("1", "2", "3"):
            tier = p["tiers"].get(t)
            if not tier:
                cells.append("n/a")
                continue
            mark = " ★" if est["cheapest"].get(t) == p["provider"] else ""
            cells.append(f"${tier['monthly_total']:,.2f}{'' if tier['complete'] else ' (partial)'}{mark}")
        rows.append(f"| {p['label']} | {p['region']} | " + " | ".join(cells) + " |")
    lines = [f"# Monthly cost estimate: {title}", "", f"Generated {est['generated_at']:%Y-%m-%d %H:%M} UTC. "
             f"Recommended: **Tier {est['recommended_tier']}**. ★ = cheapest complete estimate for the tier.", "", *rows, ""]
    t = str(est["recommended_tier"])
    lines += [f"## Tier {t} by provider", ""]
    for p in est["providers"]:
        tier = p["tiers"].get(t)
        if not tier:
            lines += [f"- **{p['label']}**: no prices ({p.get('error') or 'not fetched'})"]
            continue
        lines += [f"**{p['label']}** ({p['region']}): ${tier['monthly_total']:,.2f}/month", ""]
        lines += [f"- {s['count']} x {s['role']} ({s['vcpu']} vCPU / {s['ram_gb']} GB / {s['disk_gb']} GB) -> "
                  f"`{s.get('sku') or 'none'}`: ${s.get('monthly_total', 0):,.2f} {s.get('storage_note') or s.get('note', '')}"
                  for s in tier["servers"]]
        lines += [""]
    lines += ["", est["disclaimer"], ""]
    return "\n".join(lines)
