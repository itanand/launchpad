"""Phase 8: provider price fetchers (mocked APIs), caching, instance mapping, estimate and export."""

import json

import httpx
import pytest

from app.core.config import get_settings
from app.models import PriceCatalog
from app.schemas.intake import IntakeSpec
from app.services import pricing, sizing
from app.services.pricing import estimate as est
from app.services.pricing import providers
from tests.conftest import auth_headers
from tests.test_clients_deployments import make_client

ECB = "<Cube currency='USD' rate='1.0800'/><Cube currency='INR' rate='90.1'/>"


def transport(routes: dict):
    def handler(req: httpx.Request) -> httpx.Response:
        for prefix, resp in routes.items():
            if str(req.url).startswith(prefix):
                return resp(req) if callable(resp) else resp
        return httpx.Response(404, text=f"no route for {req.url}")
    return httpx.Client(transport=httpx.MockTransport(handler))


def azure_routes():
    def handler(req):
        flt = req.url.params.get("$filter", "")
        if "Storage" in flt:
            return httpx.Response(200, json={"Items": [
                {"meterName": "P10 LRS Disk", "unitOfMeasure": "1/Month", "retailPrice": 19.71},
                {"meterName": "P6 LRS Disk", "unitOfMeasure": "1/Month", "retailPrice": 10.21},
                {"meterName": "P10 LRS Disk Mount", "unitOfMeasure": "1/Month", "retailPrice": 1}]})
        if req.url.params.get("page") == "2":
            return httpx.Response(200, json={"Items": [
                {"productName": "Virtual Machines Esv5 Series", "armSkuName": "Standard_E4s_v5", "skuName": "E4s v5",
                 "unitOfMeasure": "1 Hour", "retailPrice": 0.252},
                # Real API spelling (seen 2026-11-05): "FSv2", and skuName may carry the full ARM name.
                {"productName": "Virtual Machines FSv2 Series", "armSkuName": "Standard_F2s_v2", "skuName": "F2s v2",
                 "unitOfMeasure": "1 Hour", "retailPrice": 0.085},
                {"productName": "Virtual Machines FSv2 Series", "armSkuName": "Standard_F2s_v2", "skuName": "F2s v2 Spot",
                 "unitOfMeasure": "1 Hour", "retailPrice": 0.0157}], "NextPageLink": None})
        return httpx.Response(200, json={"Items": [
            {"productName": "Virtual Machines Dsv5 Series", "armSkuName": "Standard_D4s_v5", "skuName": "D4s v5",
             "unitOfMeasure": "1 Hour", "retailPrice": 0.192},
            {"productName": "Virtual Machines Dsv5 Series", "armSkuName": "Standard_D4s_v5", "skuName": "D4s v5 Spot",
             "unitOfMeasure": "1 Hour", "retailPrice": 0.02},
            {"productName": "Virtual Machines Dsv5 Series", "armSkuName": "Standard_D8s_v5", "skuName": "D8s v5",
             "unitOfMeasure": "1 Hour", "retailPrice": 0.384}],
            "NextPageLink": "https://prices.azure.com/api/retail/prices?page=2"})
    return {"https://prices.azure.com": handler}


def test_azure_fetch_parses_specs_skips_spot_and_paginates():
    data = providers.azure("centralindia", transport(azure_routes()), {})
    skus = {i["sku"]: i for i in data["items"]}
    assert set(skus) == {"Standard_D4s_v5", "Standard_D8s_v5", "Standard_E4s_v5", "Standard_F2s_v2"}
    assert skus["Standard_F2s_v2"]["ram_gb"] == 4 and skus["Standard_F2s_v2"]["monthly"] == pytest.approx(0.085 * 730)
    assert skus["Standard_D4s_v5"]["ram_gb"] == 16 and skus["Standard_E4s_v5"]["ram_gb"] == 32
    assert skus["Standard_D4s_v5"]["monthly"] == pytest.approx(0.192 * 730)
    assert [t["size_gb"] for t in data["storage"]["tiers"]] == [64, 128]


def test_gcp_fetch_builds_shapes_from_core_and_ram_rates():
    sku = lambda desc, price, unit="h": {  # noqa: E731
        "description": desc, "category": {"usageType": "OnDemand"}, "serviceRegions": ["asia-south1"],
        "pricingInfo": [{"pricingExpression": {"usageUnit": unit, "tieredRates": [{"unitPrice": {"units": "0", "nanos": int(price * 1e9)}}]}}]}
    body = {"skus": [sku("E2 Instance Core running in Mumbai", 0.025), sku("E2 Instance Ram running in Mumbai", 0.0034),
                     sku("E2 Instance Core running in Mumbai", 0.009) | {"category": {"usageType": "Preemptible"}},
                     sku("Balanced PD Capacity in Mumbai", 0.11, "GiBy.mo")]}
    data = providers.gcp("asia-south1", transport({providers.GCP_URL: httpx.Response(200, json=body)}), {"gcp_api_key": "k"})
    e2s4 = next(i for i in data["items"] if i["sku"] == "e2-standard-4")
    assert e2s4["ram_gb"] == 16 and e2s4["monthly"] == pytest.approx((4 * 0.025 + 16 * 0.0034) * 730)
    assert data["storage"]["per_gb_month"] == pytest.approx(0.11)
    with pytest.raises(providers.PricingError):
        providers.gcp("asia-south1", transport({}), {})


def test_digitalocean_and_hetzner_fetch():
    do = {"sizes": [{"slug": "s-4vcpu-8gb", "vcpus": 4, "memory": 8192, "disk": 160, "price_monthly": 48, "available": True,
                     "regions": ["blr1"], "description": "Basic"},
                    {"slug": "s-2vcpu-4gb", "vcpus": 2, "memory": 4096, "disk": 80, "price_monthly": 24, "available": True,
                     "regions": ["nyc1"]}]}
    d = providers.digitalocean("blr1", transport({providers.DO_URL: httpx.Response(200, json=do)}), {"digitalocean_token": "t"})
    assert [i["sku"] for i in d["items"]] == ["s-4vcpu-8gb"] and d["items"][0]["ram_gb"] == 8
    hz = {"server_types": [
        {"name": "cx42", "cores": 8, "memory": 16.0, "disk": 160, "architecture": "x86", "cpu_type": "shared", "deprecation": None,
         "prices": [{"location": "sin", "price_monthly": {"net": "18.0", "gross": "21.4"}}]},
        {"name": "cax21", "cores": 4, "memory": 8.0, "disk": 80, "architecture": "arm", "prices": [{"location": "sin", "price_monthly": {"net": "7"}}]}]}
    pr = {"pricing": {"currency": "EUR", "volume": {"price_per_gb_month": {"net": "0.044"}}}}
    h = providers.hetzner("sin", transport({f"{providers.HETZNER_URL}/server_types": httpx.Response(200, json=hz),
                                            f"{providers.HETZNER_URL}/pricing": httpx.Response(200, json=pr)}), {"hcloud_token": "t"})
    assert [i["sku"] for i in h["items"]] == ["cx42"] and h["meta"]["currency"] == "EUR"


class FakePricing:
    def __init__(self):
        def prod(itype, vcpu, mem, price, proc="Intel Xeon"):
            return json.dumps({"product": {"attributes": {"instanceType": itype, "vcpu": str(vcpu), "memory": f"{mem} GiB",
                                                          "physicalProcessor": proc}},
                               "terms": {"OnDemand": {"x": {"priceDimensions": {"y": {"pricePerUnit": {"USD": str(price)}}}}}}})
        self.vm = [prod("m6i.xlarge", 4, 16, 0.192), prod("m7g.xlarge", 4, 16, 0.16, "AWS Graviton3")]
        self.gp3 = [json.dumps({"product": {"attributes": {}}, "terms": {"OnDemand": {"x": {"priceDimensions": {"y": {"pricePerUnit": {"USD": "0.0912"}}}}}}})]

    def get_products(self, ServiceCode, Filters, MaxResults, NextToken=None):  # noqa: N803
        f = {x["Field"]: x["Value"] for x in Filters}
        if f.get("productFamily") == "Storage":
            return {"PriceList": self.gp3}
        return {"PriceList": self.vm if f["instanceFamily"] == "General purpose" else []}


def test_aws_fetch_with_fake_pricing_client():
    d = providers.aws("ap-south-1", transport({}), {}, pricing_client=FakePricing())
    assert [i["sku"] for i in d["items"]] == ["m6i.xlarge"]  # Graviton excluded
    assert d["storage"]["per_gb_month"] == pytest.approx(0.0912)


def test_refresh_converts_currency_and_keeps_old_items_on_failure(db, monkeypatch):
    hz = {"server_types": [{"name": "cx42", "cores": 8, "memory": 16.0, "disk": 160, "architecture": "x86",
                            "prices": [{"location": "sin", "price_monthly": {"net": "10.0"}}]}]}
    pr = {"pricing": {"currency": "EUR", "volume": {"price_per_gb_month": {"net": "0.05"}}}}
    monkeypatch.setattr(get_settings(), "hcloud_token", "secret-token-123")
    http = transport({f"{providers.HETZNER_URL}/server_types": httpx.Response(200, json=hz),
                      f"{providers.HETZNER_URL}/pricing": httpx.Response(200, json=pr),
                      providers.ECB_URL: httpx.Response(200, text=ECB)})
    cat = pricing.refresh(db, "hetzner", "sin", http=http)
    assert cat.status == "ok" and cat.items[0]["monthly"] == pytest.approx(10.8)
    assert cat.storage["per_gb_month"] == pytest.approx(0.054) and cat.meta["original_currency"] == "EUR"
    assert not pricing.is_stale(cat)

    def boom(req):
        raise httpx.ConnectError("down secret-token-123")
    cat2 = pricing.refresh(db, "hetzner", "sin", http=transport({providers.HETZNER_URL: boom}))
    assert cat2.status == "error" and cat2.items  # old prices kept
    assert "secret-token-123" not in cat2.error


# --------------------------------------------------------------------------- mapping + estimate


def cat(provider, items, storage):
    return PriceCatalog(provider=provider, region="r", status="ok", items=items, storage=storage, meta={}, fetched_at=None)


ITEMS = [providers._item("small", 2, 8, 40, "x"), providers._item("mid", 4, 16, 80, "x"),
         providers._item("big", 8, 32, 160, "x"), providers._item("mid-highcpu", 4, 8, 60, "x")]


def test_nearest_picks_cheapest_that_fits():
    assert est.nearest(ITEMS, 4, 8)["sku"] == "mid-highcpu"
    assert est.nearest(ITEMS, 4, 16)["sku"] == "mid"
    assert est.nearest(ITEMS, 4, 15.5)["sku"] == "mid"  # GiB/GB slack
    assert est.nearest(ITEMS, 64, 512) is None


def test_storage_cost_modes():
    assert est.storage_cost({"per_gb_month": 0.1}, 100, 0)[0] == 10
    assert est.storage_cost({"per_gb_month": None, "tiers": [{"size_gb": 64, "monthly": 10}, {"size_gb": 128, "monthly": 19}]}, 100, 0)[0] == 19
    assert est.storage_cost({"per_gb_month": None}, 100, 160)[0] == 0
    cost, note = est.storage_cost({"per_gb_month": None}, 200, 160)
    assert cost is None and "no price" in note


def test_estimate_marks_cheapest_complete_provider_per_tier():
    rec = sizing.recommend(IntakeSpec(total_users=20, concurrent_users=10, production=False, background_jobs="low"))
    a = cat("aws", ITEMS, {"per_gb_month": 0.1})
    b = cat("digitalocean", [{**i, "monthly": i["monthly"] * 0.5, "disk_included_gb": 10} for i in ITEMS], {"per_gb_month": None})
    e = est.estimate(rec, [a, b])
    assert e["cheapest"]["1"] == "aws"  # DO is cheaper but incomplete (extra disk unpriced)
    t1 = next(p for p in e["providers"] if p["provider"] == "aws")["tiers"]["1"]
    assert t1["complete"] and t1["monthly_total"] > 0
    assert "aws" in est.to_csv(e).splitlines()[1].lower() or "AWS" in est.to_csv(e)
    assert "| AWS |" in est.to_markdown(e, "Acme")


def test_estimate_api_and_exports(client, engineer, db, monkeypatch):
    from app.workers import tasks

    h = auth_headers(client, engineer.email)
    c = make_client(client, h)
    intake = client.post("/api/intakes", json={"client_id": c["id"], "name": "S", "data": {
        "total_users": 50, "concurrent_users": 20}}, headers=h).json()
    db.add(PriceCatalog(provider="aws", region="ap-south-1", status="ok", items=ITEMS, storage={"per_gb_month": 0.1}, meta={}))
    db.commit()
    r = client.get(f"/api/pricing/estimate?intake={intake['id']}", headers=h).json()
    aws = next(p for p in r["providers"] if p["provider"] == "aws")
    assert aws["tiers"]["1"]["monthly_total"] > 0
    azure = next(p for p in r["providers"] if p["provider"] == "azure")
    assert azure["status"] == "never" and not azure["tiers"]
    assert client.get(f"/api/pricing/estimate.csv?intake={intake['id']}", headers=h).text.startswith("provider,")
    assert "Monthly cost estimate" in client.get(f"/api/pricing/estimate.md?intake={intake['id']}", headers=h).text
    cats = client.get("/api/pricing/catalogs", headers=h).json()
    assert {x["provider"] for x in cats} == {"aws", "azure", "gcp", "digitalocean", "hetzner"}
    assert next(x for x in cats if x["provider"] == "azure")["configured"] is True
    calls = []
    monkeypatch.setattr(tasks, "enqueue_pricing_refresh", lambda p, r, c=None: calls.append((p, r)) or "t1")
    assert client.post("/api/pricing/refresh", json={"provider": "azure"}, headers=h).status_code == 202
    assert calls == [("azure", None)]
    assert client.post("/api/pricing/refresh", json={"provider": "nope"}, headers=h).status_code == 422
