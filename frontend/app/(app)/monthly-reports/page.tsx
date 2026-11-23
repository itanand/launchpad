"use client";

import { Download, FileText } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { Alert, Badge, Card, CardHeader, PageHeader, Select, Spinner, cx, formatDate } from "@/components/ui";
import { ApiError, clientsApi, opsApi } from "@/lib/api";
import type { Client, MonthlyReport } from "@/lib/types";

const usd = (n: number | null | undefined) =>
  n === null || n === undefined ? "—" : n.toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const pct = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${v}%`);
const short = (iso: string) => new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const mins = (m: number | null) => (m === null ? "—" : m < 120 ? `${Math.round(m)} min` : `${(m / 60).toFixed(1)} h`);

function Delta({ v }: { v: number | null }) {
  if (v === null || v === 0) return null;
  const up = v > 0;
  return <span className={cx("ml-1 text-xs", up ? "text-amber-700" : "text-emerald-700")}>{up ? "▲" : "▼"}{Math.abs(v)}</span>;
}

function Table({ head, rows }: { head: string[]; rows: React.ReactNode[][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="bg-slate-50 text-left text-xs text-slate-500">
          <tr>{head.map((h) => <th key={h} className="px-4 py-2 font-medium whitespace-nowrap first:pl-6 last:pr-6">{h}</th>)}</tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j} className="px-4 py-2 align-top first:pl-6 last:pr-6">{c}</td>)}</tr>)}
        </tbody>
      </table>
    </div>
  );
}

function Report() {
  const router = useRouter();
  const params = useSearchParams();
  const clientId = params.get("client") ?? "";
  const month = params.get("month") ?? "";
  const [clients, setClients] = useState<Client[] | null>(null);
  const [rep, setRep] = useState<MonthlyReport | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    clientsApi.list().then(setClients).catch(() => setClients([]));
  }, []);
  useEffect(() => {
    if (!clientId) return;
    setRep(null);
    setError(null);
    opsApi.monthly(clientId, month || undefined).then(setRep).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't build the report"));
  }, [clientId, month]);

  const go = (c: string, m: string) => router.replace(`/monthly-reports?client=${c}${m ? `&month=${m}` : ""}`);
  const s = rep?.summary;

  return (
    <>
      <PageHeader title="Monthly reports" description="The client-facing month: availability, incidents, backups, utilisation trends, changes, costs and right-sizing. Download as PDF or Markdown." />
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Select value={clientId} onChange={(e) => go(e.target.value, month)} className="w-auto min-w-64">
          <option value="">Pick a client</option>
          {(clients ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </Select>
        {rep && (
          <>
            <Select value={rep.period.month} onChange={(e) => go(clientId, e.target.value)} className="w-auto">
              {rep.months.map((m) => <option key={m} value={m}>{new Date(`${m}-01T00:00:00Z`).toLocaleDateString(undefined, { month: "long", year: "numeric", timeZone: "UTC" })}</option>)}
            </Select>
            <a href={opsApi.monthlyUrl(clientId, rep.period.month, "pdf")} className="inline-flex h-10 items-center gap-2 rounded-lg bg-slate-950 px-4 text-sm font-medium text-white shadow-sm hover:bg-slate-800">
              <FileText className="size-4" /> PDF
            </a>
            <a href={opsApi.monthlyUrl(clientId, rep.period.month, "md")} className="inline-flex h-10 items-center gap-2 rounded-lg bg-white px-4 text-sm font-medium text-slate-700 shadow-sm ring-1 ring-slate-200 hover:bg-slate-50">
              <Download className="size-4" /> Markdown
            </a>
          </>
        )}
      </div>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}
      {!clientId ? (
        <Alert tone="info">Pick a client. The report is built from what Launchpad already stores: monitoring, incidents, backups, runs and prices.</Alert>
      ) : !rep || !s ? (
        !error && <Spinner />
      ) : (
        <div className="space-y-6">
          <div className="flex flex-wrap items-baseline gap-2">
            <h2 className="text-xl font-semibold text-slate-900">{rep.client.name} · {rep.period.label}</h2>
            {rep.period.partial && <Badge tone="amber">month to date</Badge>}
            <span className="text-xs text-slate-500">generated {formatDate(rep.generated_at)}</span>
          </div>

          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {[
              ["Monitoring coverage", pct(s.availability_pct), `${s.servers} servers, ${s.sites} sites`],
              ["Incidents", `${s.incidents}`, `${s.critical} critical · ack ${mins(s.median_minutes_to_acknowledge)} · resolve ${mins(s.median_minutes_to_resolve)}`],
              ["Backups", `${s.backups_ok_sites} / ${s.backup_sites}`, "sites backed up and verified"],
              ["Monthly cost", usd(s.monthly_cost), `save ${usd(s.saving_same_provider)} resizing · ${usd(s.saving_best_provider)} best price`],
            ].map(([l, v, h]) => (
              <Card key={l} className="p-5">
                <div className="text-xs text-slate-500">{l}</div>
                <div className="mt-1 text-2xl font-semibold tabular-nums">{v}</div>
                <div className="text-xs text-slate-500">{h}</div>
              </Card>
            ))}
          </div>

          {rep.recommendations.length > 0 && (
            <Card className="p-6">
              <h3 className="font-semibold">Recommendations</h3>
              <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-700">{rep.recommendations.map((r) => <li key={r}>{r}</li>)}</ul>
            </Card>
          )}

          <Card className="overflow-hidden">
            <CardHeader title="Utilisation" description="Hourly averages for the month; arrows compare with the previous month." />
            <Table
              head={["Server", "Size", "Coverage", "CPU avg", "CPU p95", "Memory avg", "Memory p95", "Disk peak", "Disk forecast", "Last months (CPU avg)"]}
              rows={rep.servers.map((x) => [
                <span key="h"><span className="font-mono">{x.hostname}</span><div className="text-xs text-slate-500">{x.site}{x.provider ? ` · ${x.provider}` : ""}</div></span>,
                <span key="s" className="text-xs">{x.size}</span>,
                pct(x.month?.coverage_pct),
                <span key="c">{pct(x.month?.cpu_avg)}<Delta v={x.change.cpu_avg} /></span>,
                <span key="p">{pct(x.month?.cpu_p95)}<Delta v={x.change.cpu_p95} /></span>,
                <span key="m">{pct(x.month?.mem_avg)}<Delta v={x.change.mem_avg} /></span>,
                pct(x.month?.mem_p95),
                <span key="d">{pct(x.month?.disk_max)}<Delta v={x.change.disk_max} /></span>,
                x.disk_forecast ? (x.disk_forecast.days_to_90 !== null
                  ? <span key="f" className={cx(x.disk_forecast.days_to_90 < 60 && "font-medium text-amber-700")}>90% in ~{x.disk_forecast.days_to_90} d</span>
                  : <span key="f" className="text-slate-500">stable</span>) : "—",
                <span key="hist" className="flex h-6 items-end gap-0.5" title={x.history.map((m) => `${m.month}: ${m.cpu_avg ?? "—"}%`).join(" · ")}>
                  {x.history.slice(-12).map((m) => {
                    const top = Math.max(1, ...x.history.map((h) => h.cpu_avg ?? 0));
                    return <span key={m.month} className={cx("w-2 rounded-sm", m.month === rep.period.month ? "bg-slate-950" : "bg-brand-300")}
                      style={{ height: `${Math.max(2, ((m.cpu_avg ?? 0) / top) * 24)}px` }} />;
                  })}
                </span>,
              ])}
            />
          </Card>

          <div className="grid gap-6 lg:grid-cols-2">
            <Card className="overflow-hidden">
              <CardHeader title="Incidents" description="Opened this month" />
              {rep.incidents.length === 0 ? <p className="px-6 pb-6 text-sm text-slate-500">None.</p> : (
                <Table head={["Opened", "What", "Where", "Severity", "Duration", "Resolved"]}
                  rows={rep.incidents.map((i) => [<span key="o" className="whitespace-nowrap">{short(i.opened_at)}</span>, i.what, <span key="t" className="font-mono text-xs">{i.target}</span>,
                    <Badge key="s" tone={i.severity === "critical" ? "red" : "amber"}>{i.severity}</Badge>, mins(i.duration_minutes), i.resolution ?? i.status])} />
              )}
            </Card>
            <Card className="overflow-hidden">
              <CardHeader title="Backups" />
              {rep.backups.length === 0 ? <p className="px-6 pb-6 text-sm text-slate-500">No backup data from the monitoring agent.</p> : (
                <Table head={["Site", "DB backups", "Verified", "Offsite", "Failed", "Restore test"]}
                  rows={rep.backups.map((b) => [<span key="s" className="font-mono text-xs">{b.site}</span>, b.database_backups, b.verified_ok, b.offsite_confirmed,
                    b.failed_checks ? <Badge key="f" tone="red">{b.failed_checks}</Badge> : 0,
                    b.restore_test ? <Badge key="r" tone={b.restore_test.ok ? "green" : "red"}>{b.restore_test.ok ? "passed" : "failed"}</Badge> : "—"])} />
              )}
            </Card>
          </div>

          <Card className="overflow-hidden">
            <CardHeader title="Changes" description="Installs, verifications, restore tests and app version changes" />
            {rep.changes.length === 0 ? <p className="px-6 pb-6 text-sm text-slate-500">None this month.</p> : (
              <Table head={["When", "Site", "What", "Result"]} rows={rep.changes.map((c) => [<span key="a" className="whitespace-nowrap">{short(c.at)}</span>, <span key="s" className="font-mono text-xs">{c.site}</span>, c.what, c.result])} />
            )}
          </Card>

          <Card className="overflow-hidden">
            <CardHeader title="Costs and right-sizing" description={`Prices: ${rep.optimization.prices_from.join(", ") || "none cached"}. On-demand list prices before tax and discounts.`} />
            <Table head={["Server", "Now", "Findings", "Recommended", "Cost now", "Same provider", "Best price", "Data"]}
              rows={rep.optimization.servers.map((x) => [<span key="h" className="font-mono">{x.hostname}</span>, `${x.current.vcpu} vCPU / ${x.current.ram_gb} GB`,
                <span key="f" className="flex flex-wrap gap-1">{x.flags.map((f) => <Badge key={f}>{f.replaceAll("_", " ")}</Badge>)}</span>,
                x.recommended ? `${x.recommended.vcpu} vCPU / ${x.recommended.ram_gb} GB` : "keep", usd(x.current_monthly),
                x.same_provider ? `${x.same_provider.sku} ${usd(x.same_provider.monthly)}` : "—",
                x.cheapest ? `${x.cheapest.label} ${x.cheapest.sku} ${usd(x.cheapest.monthly)}` : "—",
                <span key="d" className="text-xs text-slate-500">{x.usage_source ?? "—"}</span>])} />
            {rep.optimization.providers.length > 0 && (
              <div className="border-t border-slate-100">
                <Table head={["The whole environment on…", "Region", "Per month", "Vs now"]}
                  rows={rep.optimization.providers.map((p) => [<span key="l">{p.label}{p.entered && <Badge className="ml-1">entered prices</Badge>}</span>,
                    <span key="r" className="font-mono text-xs">{p.region}</span>, usd(p.monthly),
                    p.saving === null ? "—" : <span key="s" className={cx(p.saving > 0 && "text-emerald-700")}>{p.saving > 0 ? `save ${usd(p.saving)}` : `+${usd(-p.saving)}`}</span>])} />
              </div>
            )}
          </Card>
        </div>
      )}
    </>
  );
}

export default function MonthlyReportsPage() {
  return (
    <Suspense fallback={<Spinner />}>
      <Report />
    </Suspense>
  );
}
