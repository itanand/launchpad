"use client";

import { CheckCircle2, CircleAlert, Download, RefreshCw, Star } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { PriceLists } from "@/components/PriceLists";
import { Alert, Badge, Button, Card, CardHeader, Input, PageHeader, Select, Spinner, cx, formatDate } from "@/components/ui";
import { ApiError, intakesApi, pricingApi } from "@/lib/api";
import type { CatalogStatus, CostEstimate, Intake } from "@/lib/types";

const usd = (n: number) => n.toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 0 });

function Costs() {
  const router = useRouter();
  const params = useSearchParams();
  const intakeId = params.get("intake") ?? "";
  const [intakes, setIntakes] = useState<Intake[] | null>(null);
  const [catalogs, setCatalogs] = useState<CatalogStatus[] | null>(null);
  const [regions, setRegions] = useState<Record<string, string>>({});
  const [est, setEst] = useState<CostEstimate | null>(null);
  const [tier, setTier] = useState<"1" | "2" | "3" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const regionParam = Object.entries(regions).filter(([, v]) => v).map(([k, v]) => `${k}:${v}`).join(",");

  const intakeClient = intakes?.find((i) => i.id === intakeId)?.client_id;
  const loadCatalogs = useCallback(() => pricingApi.catalogs(intakeClient).then((c) => {
    setCatalogs(c);
    setRegions(Object.fromEntries(c.map((x) => [x.provider, x.region])));
  }), [intakeClient]);

  useEffect(() => {
    intakesApi.list().then(setIntakes).catch(() => setIntakes([]));
    loadCatalogs().catch(() => setCatalogs([]));
  }, [loadCatalogs]);

  useEffect(() => {
    if (!intakeId) return;
    pricingApi.estimate(intakeId, regionParam).then((e) => {
      setEst(e);
      setTier((t) => t ?? (String(e.recommended_tier) as "1" | "2" | "3"));
    }).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't build the estimate"));
  }, [intakeId, regionParam, catalogs]);

  async function refresh() {
    setRefreshing(true);
    try {
      await pricingApi.refresh(undefined, undefined, intakeClient);
      // Regions edited on this page aren't the defaults: fetch those too.
      for (const c of catalogs ?? []) {
        const r = regions[c.provider];
        if (r && r !== c.region) await pricingApi.refresh(c.provider, r, intakeClient);
      }
      // The worker fetches in the background; poll the catalog status for a minute.
      for (let i = 0; i < 12; i++) {
        await new Promise((r) => setTimeout(r, 5000));
        await loadCatalogs();
      }
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't start the refresh");
    } finally {
      setRefreshing(false);
    }
  }

  const tiers = ["1", "2", "3"] as const;

  return (
    <>
      <PageHeader
        title="Cloud cost comparison"
        description="Monthly on-demand cost of a sizing recommendation on each provider, from the providers' own pricing APIs."
        actions={<Button variant="secondary" onClick={refresh} loading={refreshing}><RefreshCw className="size-4" /> Refresh prices</Button>}
      />

      <Card className="mb-6 overflow-hidden">
        <CardHeader title="Price catalogs" description="Cached per provider and region; refreshed daily. Edit a region to compare there (refresh to fetch it)." />
        {!catalogs ? <Spinner /> : (
          <div className="grid gap-px bg-slate-100 sm:grid-cols-5">
            {catalogs.map((c) => (
              <div key={c.provider} className="space-y-2 bg-white p-4 text-sm">
                <div className="flex items-center justify-between font-medium">
                  {c.label}
                  {c.status === "ok" ? <CheckCircle2 className={cx("size-4", c.stale ? "text-amber-500" : "text-emerald-600")} /> : <CircleAlert className="size-4 text-red-500" />}
                </div>
                <Input value={regions[c.provider] ?? c.region} onChange={(e) => setRegions((r) => ({ ...r, [c.provider]: e.target.value }))} className="font-mono text-xs" />
                <div className="text-xs text-slate-500">
                  {!c.configured ? "No API credentials set" : c.fetched_at ? `${c.count} types · ${formatDate(c.fetched_at)}` : "Not fetched yet"}
                </div>
                {c.error && <div className="line-clamp-3 text-xs text-red-600" title={c.error}>{c.error}</div>}
              </div>
            ))}
          </div>
        )}
      </Card>

      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Select value={intakeId} onChange={(e) => router.replace(`/costs?intake=${e.target.value}`)} className="w-auto min-w-72">
          <option value="">Pick a sizing intake</option>
          {(intakes ?? []).map((i) => <option key={i.id} value={i.id}>{i.client_name}: {i.name} (Tier {i.recommendation.recommended_tier})</option>)}
        </Select>
        {est && (
          <>
            <a href={pricingApi.csvUrl(intakeId, regionParam)} className="inline-flex h-10 items-center gap-2 rounded-lg bg-white px-4 text-sm font-medium text-slate-700 shadow-sm ring-1 ring-slate-200 hover:bg-slate-50">
              <Download className="size-4" /> CSV
            </a>
            <a href={pricingApi.mdUrl(intakeId, regionParam)} className="inline-flex h-10 items-center gap-2 rounded-lg bg-white px-4 text-sm font-medium text-slate-700 shadow-sm ring-1 ring-slate-200 hover:bg-slate-50">
              <Download className="size-4" /> Estimate (Markdown)
            </a>
          </>
        )}
      </div>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}

      {!intakeId ? (
        <Alert tone="info">Pick an intake to compare its recommended sizes across providers.</Alert>
      ) : !est ? (
        <Spinner />
      ) : (
        <>
          <Card className="mb-6 overflow-hidden">
            <table className="min-w-full text-sm">
              <thead>
                <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                  <th className="px-6 py-3">Provider</th>
                  {tiers.map((t) => (
                    <th key={t} className="px-6 py-3 text-right">
                      <button onClick={() => setTier(t)} className={cx("uppercase", tier === t && "text-brand-700 underline")}>
                        Tier {t}{String(est.recommended_tier) === t && " (recommended)"}
                      </button>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {est.providers.map((p) => (
                  <tr key={p.provider}>
                    <td className="px-6 py-3">
                      <div className="font-medium">{p.label}</div>
                      <div className="font-mono text-xs text-slate-500">{p.region}</div>
                    </td>
                    {tiers.map((t) => {
                      const v = p.tiers[t];
                      const best = est.cheapest[t] === p.provider;
                      return (
                        <td key={t} className={cx("px-6 py-3 text-right tabular-nums", best && "bg-emerald-50 font-semibold text-emerald-800")}>
                          {v ? (
                            <span className="inline-flex items-center gap-1">
                              {best && <Star className="size-3.5" />}
                              {usd(v.monthly_total)}
                              {!v.complete && <Badge tone="amber">partial</Badge>}
                            </span>
                          ) : <span className="text-xs text-slate-400">{p.status === "error" ? "error" : "no prices"}</span>}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="border-t border-slate-100 px-6 py-3 text-xs text-slate-500">{est.disclaimer} Per month, USD. ★ cheapest complete estimate.</div>
          </Card>

          {tier && (
            <div className="grid gap-4 lg:grid-cols-2">
              {est.providers.filter((p) => p.tiers[tier]).map((p) => {
                const v = p.tiers[tier]!;
                return (
                  <Card key={p.provider} className="overflow-hidden">
                    <CardHeader title={`${p.label} · Tier ${tier}`} description={`${p.region}${p.fetched_at ? ` · prices from ${formatDate(p.fetched_at)}` : ""}`}
                      action={<span className="font-semibold tabular-nums">{usd(v.monthly_total)}/mo</span>} />
                    <ul className="divide-y divide-slate-50 text-sm">
                      {v.servers.map((s, i) => (
                        <li key={i} className="flex flex-wrap items-center gap-3 px-6 py-3">
                          <span className="w-28 text-slate-500">{s.count > 1 ? `${s.count} × ` : ""}{s.role}</span>
                          <span className="font-mono text-xs">{s.sku ?? "none"}</span>
                          <span className="text-xs text-slate-500">
                            {s.sku ? `${s.sku_vcpu} vCPU / ${s.sku_ram_gb} GB` : s.note} {s.storage_note && `· ${s.storage_note}`}
                          </span>
                          <span className="ml-auto tabular-nums">{s.monthly_total !== undefined ? usd(s.monthly_total) : "—"}</span>
                        </li>
                      ))}
                    </ul>
                  </Card>
                );
              })}
            </div>
          )}
        </>
      )}
      <PriceLists />
    </>
  );
}

export default function CostsPage() {
  return (
    <Suspense fallback={<Spinner />}>
      <Costs />
    </Suspense>
  );
}
