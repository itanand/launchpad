"""Sizing rules engine (Phase 7): intake -> recommended tier + vCPU/RAM/disk per server, for every tier.

Deterministic and explainable: every number comes from a rule below, and the result lists the
reasons. Sizes are rounded up to common cloud shapes, then raised to company minimums
(app/core/standards.py). Phase 8 prices every tier from the `tiers` section.

Rules of thumb (Frappe/ERPNext production experience; tune here, nowhere else):
- App CPU: one vCPU per 15 concurrent users; heavy modules (+10% each), integrations
  (+0.25 vCPU each) and background jobs (+0/1/2 vCPU) add to it.
- App RAM: 2 GB per app vCPU + 2 GB (gunicorn workers, RQ workers, Redis), minimum 4 GB.
- DB CPU: half the app CPU, minimum 2. DB RAM: 25% of the 3-year data size for the InnoDB buffer
  pool + 2 GB, minimum 4 GB.
- Disk: 3-year data size x 1.5 on the DB (indexes, binlogs, temp), files x 2 on the app server
  (7 days of local backups), 40 GB base each.
- Tier 1 up to 25 concurrent users, 4 app vCPU and 50 GB of data in 3 years, without high
  availability. Tier 3 from 150 concurrent users, 16 app vCPU, or when high availability is
  needed (2+ app servers). Tier 2 in between.
"""

import math

from app.core import standards
from app.schemas.intake import IntakeSpec

VCPU_SHAPES = [1, 2, 4, 8, 16, 32, 48, 64, 96]
RAM_SHAPES = [2, 4, 8, 16, 32, 64, 128, 256, 384]
HEAVY_MODULES = {"manufacturing", "stock", "pos", "payroll", "ecommerce"}
JOB_VCPU = {"low": 0.0, "medium": 1.0, "high": 2.0}
USERS_PER_VCPU = 15
YEARS = 3
FILES_SHARE = 0.4  # share of data volume that is attachments/files (rest is the database)

TIER1_MAX = {"concurrent": 25, "app_vcpu": 4, "data_gb": 50}
TIER3_MIN = {"concurrent": 150, "app_vcpu": 16}
MAX_APP_VCPU_PER_SERVER = 16


def _shape(value: float, shapes: list[int]) -> int:
    for s in shapes:
        if value <= s:
            return s
    return shapes[-1]


def _disk(gb: float) -> int:
    """Round disk up to a multiple of 10 GB, at least the company minimum."""
    return max(standards.MIN_DISK_GB, int(math.ceil(gb / 10.0) * 10))


def _server(role: str, roles: list[str], vcpu: float, ram: float, disk: float, production: bool, count: int = 1) -> dict:
    v = max(standards.MIN_VCPU, _shape(vcpu, VCPU_SHAPES))
    r = max(standards.MIN_RAM_GB, _shape(ram, RAM_SHAPES))
    d = _disk(disk)
    if production and role != "web":
        rec = standards.RECOMMENDED_PRODUCTION
        v, r, d = max(v, rec["vcpu"]), max(r, rec["ram_gb"]), max(d, rec["disk_gb"])
    return {"role": role, "roles": roles, "count": count, "vcpu": v, "ram_gb": r, "disk_gb": d}


def demand(spec: IntakeSpec) -> dict:
    """Raw resource demand before rounding, plus the reasons behind it."""
    heavy = sorted(HEAVY_MODULES & set(spec.modules))
    base = spec.concurrent_users / USERS_PER_VCPU
    app_vcpu = base * (1 + 0.1 * len(heavy)) + 0.25 * len(spec.integrations) + JOB_VCPU[spec.background_jobs]
    app_vcpu = max(1.0, app_vcpu)
    data_3y = spec.data_volume_gb + YEARS * spec.yearly_growth_gb
    db_gb, files_gb = data_3y * (1 - FILES_SHARE), data_3y * FILES_SHARE
    reasons = [
        f"{spec.concurrent_users} concurrent users / {USERS_PER_VCPU} per vCPU = {base:.1f} app vCPU",
    ]
    if heavy:
        reasons.append(f"Heavy modules ({', '.join(heavy)}): +{10 * len(heavy)}% app CPU")
    if spec.integrations:
        reasons.append(f"{len(spec.integrations)} integration(s): +{0.25 * len(spec.integrations):.2f} vCPU")
    if JOB_VCPU[spec.background_jobs]:
        reasons.append(f"{spec.background_jobs.capitalize()} background job load: +{JOB_VCPU[spec.background_jobs]:.0f} vCPU")
    reasons.append(f"Data in {YEARS} years: {spec.data_volume_gb:g} GB + {YEARS} x {spec.yearly_growth_gb:g} GB = {data_3y:.0f} GB")
    return {
        "app_vcpu": round(app_vcpu, 2),
        "app_ram_gb": round(max(4.0, 2 * app_vcpu + 2), 1),
        "db_vcpu": round(max(2.0, app_vcpu / 2), 2),
        "db_ram_gb": round(max(4.0, 0.25 * db_gb + 2), 1),
        "data_3y_gb": round(data_3y, 1),
        "db_disk_gb": round(40 + db_gb * 1.5, 1),
        "app_disk_gb": round(40 + files_gb * 2, 1),
        "reasons": reasons,
    }


def pick_tier(spec: IntakeSpec, d: dict) -> tuple[int, str]:
    if spec.high_availability:
        return 3, "High availability needs at least two app servers behind a web server: Tier 3"
    if spec.concurrent_users >= TIER3_MIN["concurrent"] or d["app_vcpu"] >= TIER3_MIN["app_vcpu"]:
        return 3, (f"{spec.concurrent_users} concurrent users / {d['app_vcpu']:.1f} app vCPU is beyond one app server's "
                   "comfortable range: Tier 3 (separate web, app and DB servers)")
    if (spec.concurrent_users <= TIER1_MAX["concurrent"] and d["app_vcpu"] <= TIER1_MAX["app_vcpu"]
            and d["data_3y_gb"] <= TIER1_MAX["data_gb"]):
        return 1, (f"Up to {TIER1_MAX['concurrent']} concurrent users, ≤ {TIER1_MAX['app_vcpu']} app vCPU and "
                   f"≤ {TIER1_MAX['data_gb']} GB of data in {YEARS} years fit on one server: Tier 1")
    return 2, "Too much for one server, but one app server is enough: Tier 2 (app server + separate DB server)"


def layouts(spec: IntakeSpec, d: dict) -> dict[int, dict]:
    prod = spec.production
    tier1 = [_server("all", ["web", "app", "db"], d["app_vcpu"] + d["db_vcpu"] / 2, d["app_ram_gb"] + d["db_ram_gb"],
                     d["app_disk_gb"] + d["db_disk_gb"] - 40, prod)]
    tier2 = [
        _server("app", ["web", "app"], d["app_vcpu"], d["app_ram_gb"], d["app_disk_gb"], prod),
        _server("db", ["db"], d["db_vcpu"], d["db_ram_gb"], d["db_disk_gb"], prod),
    ]
    n_apps = max(2 if spec.high_availability else 1, math.ceil(d["app_vcpu"] / MAX_APP_VCPU_PER_SERVER))
    per_app = d["app_vcpu"] / n_apps
    tier3 = [
        _server("web", ["web"], 2 if spec.concurrent_users < 300 else 4, 4, 40, prod),
        _server("app", ["app"], per_app, max(4.0, 2 * per_app + 2), d["app_disk_gb"], prod, count=n_apps),
        _server("db", ["db"], d["db_vcpu"], d["db_ram_gb"], d["db_disk_gb"], prod),
    ]
    out = {}
    for tier, servers in ((1, tier1), (2, tier2), (3, tier3)):
        total = {k: sum(s[k] * s["count"] for s in servers) for k in ("vcpu", "ram_gb", "disk_gb")}
        out[tier] = {"servers": servers, "totals": total, "server_count": sum(s["count"] for s in servers)}
    out[3]["notes"] = (["The first app server shares the sites directory over NFS and runs the scheduler and Redis."]
                       if n_apps > 1 else [])
    return out


def recommend(spec: IntakeSpec) -> dict:
    d = demand(spec)
    tier, why = pick_tier(spec, d)
    lay = layouts(spec, d)
    warnings = []
    if tier == 1 and spec.production and spec.total_users > 50:
        warnings.append("Tier 1 has no separation between app and database; consider Tier 2 for easier scaling.")
    if spec.high_availability:
        warnings.append("Launchpad's Tier 3 has one DB server: the database is not highly available.")
    return {
        "recommended_tier": tier,
        "reason": why,
        "reasons": d["reasons"] + [why],
        "demand": {k: v for k, v in d.items() if k != "reasons"},
        "tiers": {str(t): v for t, v in lay.items()},
        "warnings": warnings,
        "apps": suggested_apps(spec),
        "rules_version": 1,
    }


def suggested_apps(spec: IntakeSpec) -> list[str]:
    apps = ["erpnext"]
    if {"hr", "payroll"} & set(spec.modules):
        apps.append("hrms")
    if {"ecommerce", "pos"} & set(spec.modules) or any("payment" in i.lower() for i in spec.integrations):
        apps.append("payments")
    return apps


def wizard_prefill(rec: dict, spec: dict, tier: int | None = None) -> dict:
    """Deployment-wizard data (same shape as an uploaded inventory) for the chosen tier."""
    tier = tier or rec["recommended_tier"]
    env = "production" if spec.get("production", True) else "staging"
    servers = []
    for s in rec["tiers"][str(tier)]["servers"]:
        for i in range(s["count"]):
            name = {"all": "erp-01", "web": "web-01", "db": "db-01"}.get(s["role"], f"app-{i + 1:02d}")
            servers.append({"hostname": name, "roles": s["roles"], "vcpu": s["vcpu"], "ram_gb": s["ram_gb"],
                            "disk_gb": s["disk_gb"], "environment": env})
    out = {"tier": tier, "apps": [{"name": a} for a in rec.get("apps", ["erpnext"])], "servers": servers}
    if spec.get("frappe_version"):
        out["frappe_version"] = spec["frappe_version"]
    return out
