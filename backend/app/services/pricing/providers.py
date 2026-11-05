"""Fetch on-demand Linux VM and block-storage prices from each provider's own API.

Nothing here is a hardcoded price. What *is* fixed is how to read each API and, where an API
doesn't return machine specs, the provider's published naming convention for its shapes
(documented per provider below and in docs/decisions.md D15).

Each fetcher returns {"items": [...], "storage": {...}, "meta": {...}} with prices in the
provider's currency; refresh() converts to USD. HOURS_PER_MONTH = 730 (provider convention).
"""

import json
import re
from collections.abc import Callable

import httpx

HOURS_PER_MONTH = 730


class PricingError(Exception):
    pass


def _item(sku: str, vcpu: float, ram_gb: float, monthly: float, family: str, disk_included_gb: int = 0) -> dict:
    return {"sku": sku, "vcpu": float(vcpu), "ram_gb": round(float(ram_gb), 2), "monthly": round(float(monthly), 4),
            "family": family, "disk_included_gb": int(disk_included_gb)}


# --------------------------------------------------------------------------- AWS (Price List Query API)

AWS_FAMILIES = ["General purpose", "Compute optimized", "Memory optimized"]


def aws(region: str, http: httpx.Client, creds: dict, pricing_client=None) -> dict:
    """boto3 `pricing.get_products` (needs IAM `pricing:GetProducts`). x86 only: Graviton excluded."""
    if pricing_client is None:
        import boto3  # noqa: PLC0415

        if not creds.get("aws_access_key_id"):
            raise PricingError("Set AWS_PRICING_ACCESS_KEY_ID / AWS_PRICING_SECRET_ACCESS_KEY (IAM: pricing:GetProducts)")
        pricing_client = boto3.client(
            "pricing", region_name="us-east-1",
            aws_access_key_id=creds["aws_access_key_id"], aws_secret_access_key=creds["aws_secret_access_key"],
        )

    def products(filters: dict) -> list[dict]:
        out, token = [], None
        flt = [{"Type": "TERM_MATCH", "Field": k, "Value": v} for k, v in filters.items()]
        while True:
            kw = {"ServiceCode": "AmazonEC2", "Filters": flt, "MaxResults": 100}
            if token:
                kw["NextToken"] = token
            page = pricing_client.get_products(**kw)
            out += [json.loads(p) if isinstance(p, str) else p for p in page.get("PriceList", [])]
            token = page.get("NextToken")
            if not token:
                return out

    def usd(product: dict) -> float:
        for term in product.get("terms", {}).get("OnDemand", {}).values():
            for dim in term.get("priceDimensions", {}).values():
                return float(dim.get("pricePerUnit", {}).get("USD", 0) or 0)
        return 0.0

    items = []
    for family in AWS_FAMILIES:
        for p in products({"regionCode": region, "instanceFamily": family, "operatingSystem": "Linux", "tenancy": "Shared",
                           "preInstalledSw": "NA", "capacitystatus": "Used", "currentGeneration": "Yes"}):
            a = p.get("product", {}).get("attributes", {})
            price = usd(p)
            if price <= 0 or "Graviton" in a.get("physicalProcessor", ""):
                continue
            mem = float(str(a.get("memory", "0")).split()[0].replace(",", ""))
            items.append(_item(a["instanceType"], float(a.get("vcpu", 0)), mem, price * HOURS_PER_MONTH, family))
    gp3 = products({"regionCode": region, "productFamily": "Storage", "volumeApiName": "gp3"})
    per_gb = next((usd(p) for p in gp3 if usd(p) > 0), None)
    return {"items": items, "storage": {"per_gb_month": per_gb, "product": "EBS gp3"},
            "meta": {"currency": "USD", "source": "AWS Price List Query API (pricing:GetProducts)"}}


# --------------------------------------------------------------------------- Azure (Retail Prices API, public)

AZURE_URL = "https://prices.azure.com/api/retail/prices"
# GiB of RAM per vCPU, from Azure's published series definitions (the API returns no specs).
AZURE_SERIES = {"Dsv5": 4, "Dasv5": 4, "Esv5": 8, "Easv5": 8, "FSv2": 2}  # exact API product-name spelling
# Premium SSD tier sizes (GiB), from Azure's disk tier naming. Prices come from the API.
AZURE_DISK_TIERS = {"P4": 32, "P6": 64, "P10": 128, "P15": 256, "P20": 512, "P30": 1024, "P40": 2048, "P50": 4096}


def _azure_pages(http: httpx.Client, flt: str) -> list[dict]:
    out, url, params = [], AZURE_URL, {"api-version": "2023-01-01-preview", "$filter": flt}
    for _ in range(200):
        r = http.get(url, params=params)
        r.raise_for_status()
        data = r.json()
        out += data.get("Items", [])
        url, params = data.get("NextPageLink"), None
        if not url:
            break
    return out


def azure(region: str, http: httpx.Client, creds: dict) -> dict:
    names = " or ".join(f"productName eq 'Virtual Machines {s} Series'" for s in AZURE_SERIES)
    rows = _azure_pages(http, f"serviceName eq 'Virtual Machines' and armRegionName eq '{region}' "
                              f"and priceType eq 'Consumption' and ({names})")
    items = []
    for r in rows:
        sku_name = r.get("skuName", "")
        if "Spot" in sku_name or "Low Priority" in sku_name or r.get("unitOfMeasure") != "1 Hour":
            continue
        series = r.get("productName", "").replace("Virtual Machines ", "").replace(" Series", "")
        m = re.match(r"Standard_[A-Z]+(\d+)", r.get("armSkuName", ""))
        if series not in AZURE_SERIES or not m:
            continue
        vcpu = int(m.group(1))
        items.append(_item(r["armSkuName"], vcpu, vcpu * AZURE_SERIES[series], float(r["retailPrice"]) * HOURS_PER_MONTH, series))
    disks = _azure_pages(http, f"serviceName eq 'Storage' and armRegionName eq '{region}' and priceType eq 'Consumption' "
                               "and productName eq 'Premium SSD Managed Disks'")
    tiers = []
    for d in disks:
        m = re.match(r"^(P\d+) LRS Disk$", d.get("meterName", ""))
        if m and m.group(1) in AZURE_DISK_TIERS and d.get("unitOfMeasure") == "1/Month":
            tiers.append({"size_gb": AZURE_DISK_TIERS[m.group(1)], "monthly": float(d["retailPrice"]), "name": m.group(1)})
    tiers = sorted({t["size_gb"]: t for t in tiers}.values(), key=lambda t: t["size_gb"])
    return {"items": items, "storage": {"per_gb_month": None, "tiers": tiers, "product": "Premium SSD (LRS)"},
            "meta": {"currency": "USD", "source": AZURE_URL}}


# --------------------------------------------------------------------------- GCP (Cloud Billing Catalog API)

GCP_URL = "https://cloudbilling.googleapis.com/v1/services/6F81-5844-456A/skus"  # Compute Engine
# Predefined machine types are priced per vCPU-hour + per GiB-hour; shapes follow Google's naming.
GCP_SHAPES = {"standard": 4, "highmem": 8, "highcpu": 1}
GCP_SIZES = {"e2": [2, 4, 8, 16, 32], "n2": [2, 4, 8, 16, 32, 48, 64], "n2d": [2, 4, 8, 16, 32, 48, 64]}


def _gcp_price(sku: dict) -> float:
    rates = sku["pricingInfo"][0]["pricingExpression"]["tieredRates"]
    p = rates[-1]["unitPrice"]
    return int(p.get("units", 0) or 0) + p.get("nanos", 0) / 1e9


def gcp(region: str, http: httpx.Client, creds: dict) -> dict:
    if not creds.get("gcp_api_key"):
        raise PricingError("Set GCP_BILLING_API_KEY (an API key with the Cloud Billing API enabled)")
    skus, token = [], None
    for _ in range(100):
        params = {"key": creds["gcp_api_key"], "currencyCode": "USD", "pageSize": 5000}
        if token:
            params["pageToken"] = token
        r = http.get(GCP_URL, params=params)
        r.raise_for_status()
        data = r.json()
        skus += [s for s in data.get("skus", []) if region in s.get("serviceRegions", [])]
        token = data.get("nextPageToken")
        if not token:
            break
    rates: dict[tuple[str, str], float] = {}
    per_gb = None
    for s in skus:
        desc, cat = s.get("description", ""), s.get("category", {})
        if cat.get("usageType") != "OnDemand":
            continue
        m = re.match(r"^(E2|N2|N2D) Instance (Core|Ram) running in ", desc)
        if m and "Custom" not in desc:
            rates[(m.group(1).lower(), m.group(2))] = _gcp_price(s)
        elif desc.startswith("Balanced PD Capacity"):
            per_gb = _gcp_price(s)
    items = []
    for fam, sizes in GCP_SIZES.items():
        core, ram = rates.get((fam, "Core")), rates.get((fam, "Ram"))
        if core is None or ram is None:
            continue
        for shape, ratio in GCP_SHAPES.items():
            for v in sizes:
                items.append(_item(f"{fam}-{shape}-{v}", v, v * ratio, (v * core + v * ratio * ram) * HOURS_PER_MONTH, fam))
    return {"items": items, "storage": {"per_gb_month": per_gb, "product": "Balanced persistent disk"},
            "meta": {"currency": "USD", "source": GCP_URL}}


# --------------------------------------------------------------------------- DigitalOcean (API v2)

DO_URL = "https://api.digitalocean.com/v2/sizes"


def digitalocean(region: str, http: httpx.Client, creds: dict) -> dict:
    if not creds.get("digitalocean_token"):
        raise PricingError("Set DIGITALOCEAN_TOKEN (a read-only API token)")
    r = http.get(DO_URL, params={"per_page": 200}, headers={"Authorization": f"Bearer {creds['digitalocean_token']}"})
    r.raise_for_status()
    items = []
    for s in r.json().get("sizes", []):
        if not s.get("available") or region not in s.get("regions", []) or "gpu" in s.get("slug", ""):
            continue
        items.append(_item(s["slug"], s["vcpus"], s["memory"] / 1024, s["price_monthly"], s.get("description") or "droplet",
                           disk_included_gb=s.get("disk", 0)))
    # The sizes API has no block-storage price; servers needing more disk than included are flagged.
    return {"items": items, "storage": {"per_gb_month": None, "product": "included droplet disk"},
            "meta": {"currency": "USD", "source": DO_URL}}


# --------------------------------------------------------------------------- Hetzner Cloud (API v1)

HETZNER_URL = "https://api.hetzner.cloud/v1"


def hetzner(region: str, http: httpx.Client, creds: dict) -> dict:
    if not creds.get("hcloud_token"):
        raise PricingError("Set HCLOUD_TOKEN (a read-only Hetzner Cloud API token)")
    h = {"Authorization": f"Bearer {creds['hcloud_token']}"}
    r = http.get(f"{HETZNER_URL}/server_types", params={"per_page": 50}, headers=h)
    r.raise_for_status()
    items = []
    for t in r.json().get("server_types", []):
        if t.get("deprecation") or t.get("architecture", "x86") != "x86":
            continue
        price = next((p for p in t.get("prices", []) if p.get("location") == region), None)
        if price:
            items.append(_item(t["name"], t["cores"], t["memory"], float(price["price_monthly"]["net"]),
                               t.get("cpu_type", ""), disk_included_gb=t.get("disk", 0)))
    p = http.get(f"{HETZNER_URL}/pricing", headers=h)
    p.raise_for_status()
    pricing = p.json().get("pricing", {})
    vol = pricing.get("volume", {}).get("price_per_gb_month", {}).get("net")
    return {"items": items, "storage": {"per_gb_month": float(vol) if vol else None, "product": "Volume"},
            "meta": {"currency": pricing.get("currency", "EUR"), "source": HETZNER_URL, "prices": "net (excl. VAT)"}}


FETCHERS: dict[str, Callable[..., dict]] = {
    "aws": aws, "azure": azure, "gcp": gcp, "digitalocean": digitalocean, "hetzner": hetzner,
}
LABELS = {"aws": "AWS", "azure": "Azure", "gcp": "Google Cloud", "digitalocean": "DigitalOcean", "hetzner": "Hetzner"}


# --------------------------------------------------------------------------- FX (ECB reference rates, public)

ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"


def usd_per(currency: str, http: httpx.Client) -> float:
    """How many USD one unit of `currency` is worth, from the ECB's daily reference rates."""
    if currency == "USD":
        return 1.0
    r = http.get(ECB_URL)
    r.raise_for_status()
    rates = {m.group(1): float(m.group(2)) for m in re.finditer(r"currency='([A-Z]{3})' rate='([\d.]+)'", r.text)}
    rates["EUR"] = 1.0
    if "USD" not in rates or currency not in rates:
        raise PricingError(f"No ECB rate for {currency}")
    return rates["USD"] / rates[currency]
