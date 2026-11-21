"use client";

import { Activity, CalendarRange, Download, Save, TrendingDown } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { Alert, Badge, Button, Card, CardHeader, Input, PageHeader, Select, Spinner, cx, formatDate, type BadgeTone } from "@/components/ui";
import { ApiError, clientsApi, optimizationApi } from "@/lib/api";
import type { Client, OptimizationReport, OptimizedServer } from "@/lib/types";

const PROVIDERS = ["aws", "azure", "gcp", "digitalocean", "hetzner", "contabo", "bare_metal", "other"];
const usd = (n: number | null | undefined) =>
  n === null || n === undefined ? "—" : n.toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 0 });

const FLAG: Record<string, { label: string; tone: BadgeTone }> = {
  oversized_cpu: { label: "CPU oversized", tone: "amber" },
  oversized_ram: { label: "RAM oversized", tone: "amber" },
  oversized_disk: { label: "Disk oversized", tone: "slate" },
  idle: { label: "Idle", tone: "red" },
  undersized_cpu: { label: "CPU undersized", tone: "red" },
  undersized_ram: { label: "RAM undersized", tone: "red" },
  right_sized: { label: "Right-sized", tone: "green" },
  insufficient_data: { label: "Not enough data", tone: "slate" },
  no_data: { label: "No usage yet", tone: "slate" },
};

function HostingEditor({ s, onSaved }: { s: OptimizedServer; onSaved: () => void }) {
  const [provider, setProvider] = useState(s.provider ?? "");
  const [region, setRegion] = useState(s.region ?? "");
  const [instance, setInstance] = useState(s.instance_type ?? "");
  const [cost, setCost] = useState(s.monthly_cost_usd?.toString() ?? "");
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try {
      await optimizationApi.setHosting(s.id, {
        provider: provider || null, region: region || null, instance_type: instance || null, monthly_cost_usd: cost ? Number(cost) : null,
      });
      onSaved();
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Select value={provider} onChange={(e) => setProvider(e.target.value)} className="w-32 text-xs">
        <option value="">Provider</option>
        {PROVIDERS.map((p) => <option key={p} value={p}>{p === "bare_metal" ? "bare metal" : p}</option>)}
      </Select>
      <Input value={region} onChange={(e) => setRegion(e.target.value)} placeholder="region" className="w-28 font-mono text-xs" />
      <Input value={instance} onChange={(e) => setInstance(e.target.value)} placeholder="instance type" className="w-36 font-mono text-xs" />
      <Input value={cost} onChange={(e) => setCost(e.target.value)} placeholder="$/month" type="number" min={0} className="w-24 text-xs" />
      <Button size="sm" variant="secondary" onClick={save} loading={busy}><Save className="size-3.5" /></Button>
    </div>
  );
}

function ServerRow({ s, onSaved }: { s: OptimizedServer; onSaved: () => void }) {
  const u = s.usage;
  const a = s.analysis;
  const sv = s.savings;
  return (
    <div className="space-y-3 px-6 py-4">
      <div className="flex flex-wrap items-center gap-3">
        <span className="font-mono font-medium">{s.hostname}</span>
        <span className="text-xs text-slate-500">{s.roles.join(" · ")} · {s.environment}</span>
        <span className="ml-auto flex flex-wrap gap-1.5">
          {a.flags.map((f) => <Badge key={f} tone={FLAG[f]?.tone ?? "slate"}>{FLAG[f]?.label ?? f}</Badge>)}
        </span>
      </div>
      <div className="grid gap-4 text-sm md:grid-cols-4">
        <div>
          <div className="text-xs text-slate-500">Now</div>
          <div className="font-medium">{a.current.vcpu} vCPU · {a.current.ram_gb} GB · {a.current.disk_gb} GB</div>
          {a.recommended && <div className="text-emerald-700">→ {a.recommended.vcpu} vCPU · {a.recommended.ram_gb} GB</div>}
        </div>
        <div>
          <div className="text-xs text-slate-500">CPU avg / p95 / max</div>
          <div className="tabular-nums">{u ? `${u.cpu.avg ?? "—"}% / ${u.cpu.p95 ?? "—"}% / ${u.cpu.max ?? "—"}%` : "—"}</div>
          <div className="text-xs text-slate-500">Memory p95 {u?.mem.p95 ?? "—"}% · disk {u?.disk_used_gb ?? "—"} GB used</div>
        </div>
        <div>
          <div className="text-xs text-slate-500">Current cost</div>
          <div className="font-medium">{usd(sv.current_monthly)}</div>
          <div className="text-xs text-slate-500">{sv.current_basis}</div>
        </div>
        <div>
          <div className="text-xs text-slate-500">Cheaper options</div>
          {sv.same_provider && (
            <div className={cx((sv.same_provider.saving ?? 0) > 0 && "text-emerald-700")}>
              {sv.same_provider.sku} {usd(sv.same_provider.monthly)}{sv.same_provider.saving !== undefined && ` (save ${usd(sv.same_provider.saving)})`}
            </div>
          )}
          {sv.cheapest && (
            <div className="text-xs text-slate-600">
              Best: {sv.cheapest.label} {sv.cheapest.sku} {usd(sv.cheapest.monthly)}{sv.cheapest.saving !== undefined && ` (save ${usd(sv.cheapest.saving)})`}
            </div>
          )}
          {!sv.same_provider && !sv.cheapest && <div className="text-xs text-slate-400">No prices cached</div>}
        </div>
      </div>
      {a.notes.length > 0 && (
        <ul className="list-disc space-y-0.5 pl-5 text-xs text-slate-600">
          {a.notes.map((n) => <li key={n}>{n}</li>)}
          {u && <li>Window {u.window_days} days, {u.cpu.samples} {u.source === "monitoring agent" ? "hourly averages" : "samples"} ({u.source}).</li>}
        </ul>
      )}
      <HostingEditor s={s} onSaved={onSaved} />
    </div>
  );
}

function Optimization() {
  const router = useRouter();
  const params = useSearchParams();
  const clientId = params.get("client") ?? "";
  const [clients, setClients] = useState<Client[] | null>(null);
  const [rep, setRep] = useState<OptimizationReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [collecting, setCollecting] = useState<string | null>(null);

  useEffect(() => {
    clientsApi.list().then(setClients).catch(() => setClients([]));
  }, []);
  const load = useCallback(() => {
    if (!clientId) return;
    optimizationApi.report(clientId).then(setRep).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the report"));
  }, [clientId]);
  useEffect(load, [load]);

  async function collect(depId: string) {
    setCollecting(depId);
    setError(null);
    try {
      const r = await optimizationApi.collect(depId);
      router.push(`/runs/${r.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't start the usage collection");
      setCollecting(null);
    }
  }

  return (
    <>
      <PageHeader title="Cost optimization" description="Actual usage of a client's servers against what they pay, with right-sized specs and cheaper options on every priced provider, including Contabo and bare metal." />
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Select value={clientId} onChange={(e) => router.replace(`/optimization?client=${e.target.value}`)} className="w-auto min-w-64">
          <option value="">Pick a client</option>
          {(clients ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </Select>
        {rep && (
          <a href={optimizationApi.markdownUrl(clientId)} className="inline-flex h-10 items-center gap-2 rounded-lg bg-white px-4 text-sm font-medium text-slate-700 shadow-sm ring-1 ring-slate-200 hover:bg-slate-50">
            <Download className="size-4" /> Report (Markdown)
          </a>
        )}
        {clientId && (
          <Link href={`/monthly-reports?client=${clientId}`} className="inline-flex h-10 items-center gap-2 rounded-lg bg-white px-4 text-sm font-medium text-slate-700 shadow-sm ring-1 ring-slate-200 hover:bg-slate-50">
            <CalendarRange className="size-4" /> Monthly report
          </Link>
        )}
      </div>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}
      {!clientId ? (
        <Alert tone="info">Pick a client. Usage comes from the monitoring agent (last 30 days, also for existing setups); servers without a day of agent data use the last SSH usage collection.</Alert>
      ) : !rep ? (
        <Spinner />
      ) : (
        <>
          <div className="mb-6 grid gap-4 sm:grid-cols-3">
            {[
              { label: "Current monthly cost", value: rep.totals.current, hint: `${rep.totals.known} server(s) with a known cost` },
              { label: "Saving: resize on the same provider", value: rep.totals.same_provider, hint: "per month" },
              { label: "Saving: best price, any provider", value: rep.totals.cheapest, hint: "per month" },
            ].map((t) => (
              <Card key={t.label} className="p-5">
                <div className="text-xs text-slate-500">{t.label}</div>
                <div className="mt-1 flex items-center gap-2 text-2xl font-semibold tabular-nums">
                  {t.label.startsWith("Saving") && <TrendingDown className="size-5 text-emerald-600" />}
                  {usd(t.value)}
                </div>
                <div className="text-xs text-slate-500">{t.hint}</div>
              </Card>
            ))}
          </div>
          {rep.providers.length > 0 && (
            <Card className="mb-6 overflow-hidden">
              <CardHeader title="The whole environment on each provider" description="Right-sized where recommended, otherwise the current size; the nearest instance for every server." />
              <table className="w-full text-sm">
                <thead className="bg-slate-50 text-left text-xs text-slate-500">
                  <tr><th className="px-6 py-2 font-medium">Provider</th><th className="px-3 py-2 font-medium">Region</th><th className="px-3 py-2 text-right font-medium">Per month</th><th className="px-6 py-2 text-right font-medium">Vs now</th></tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {rep.providers.map((p, i) => (
                    <tr key={`${p.provider}-${p.region}`} title={p.servers.map((x) => `${x.hostname}: ${x.sku} ${usd(x.monthly)}`).join(" · ")}>
                      <td className="px-6 py-2 font-medium">{p.label} {i === 0 && <Badge tone="green">cheapest</Badge>} {p.entered && <Badge>entered prices</Badge>}</td>
                      <td className="px-3 py-2 font-mono text-xs">{p.region}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{usd(p.monthly)}</td>
                      <td className={cx("px-6 py-2 text-right tabular-nums", (p.saving ?? 0) > 0 ? "text-emerald-700" : "text-slate-500")}>
                        {p.saving === null ? "—" : p.saving > 0 ? `save ${usd(p.saving)}` : `+${usd(-p.saving)}`}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          )}
          <p className="mb-6 text-xs text-slate-500">
            Prices: {rep.prices_from.join(", ") || <Link href="/costs" className="underline">none cached; refresh on Cloud costs</Link>}. On-demand list prices.
          </p>
          <div className="space-y-6">
            {rep.deployments.map((d) => (
              <Card key={d.id} className="overflow-hidden">
                <CardHeader
                  title={<Link href={`/deployments/${d.id}`} className="font-mono hover:underline">{d.site_name}</Link>}
                  description={d.servers.some((s) => s.usage?.source === "monitoring agent")
                    ? "Usage from the monitoring agent, last 30 days"
                    : d.usage_run ? `Usage collected ${formatDate(d.usage_run.finished_at)}` : "No usage yet: install the monitoring agent or collect usage"}
                  action={
                    <Button size="sm" variant="secondary" onClick={() => collect(d.id)} loading={collecting === d.id}>
                      <Activity className="size-4" /> Collect usage
                    </Button>
                  }
                />
                <div className="divide-y divide-slate-100">
                  {d.servers.map((s) => <ServerRow key={s.id} s={s} onSaved={load} />)}
                </div>
              </Card>
            ))}
            {rep.deployments.length === 0 && <Alert tone="info">This client has no deployments.</Alert>}
          </div>
        </>
      )}
    </>
  );
}

export default function OptimizationPage() {
  return (
    <Suspense fallback={<Spinner />}>
      <Optimization />
    </Suspense>
  );
}
