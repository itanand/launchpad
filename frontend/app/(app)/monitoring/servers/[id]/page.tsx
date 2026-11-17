"use client";

import { ArrowLeft } from "lucide-react";
import Link from "next/link";
import { use, useCallback, useEffect, useState } from "react";

import { BackupDetail } from "@/components/BackupHealth";
import { LineChart, type Threshold } from "@/components/charts";
import { BenchDetail, CheckList, SiteDetail } from "@/components/FrappeHealth";
import { IncidentTable } from "@/components/incidents";
import { AgentStateBadge, ServiceChips, ago, pct, rate } from "@/components/monitoring";
import { Alert, Badge, Card, CardHeader, Spinner, cx, formatDate } from "@/components/ui";
import { ApiError, alertsApi, incidentsApi, monitoringApi } from "@/lib/api";
import type { AlertRule, Incident, MetricHistory, MetricPoint, MonitoredServer, RollupPoint, ServerFrappe } from "@/lib/types";

const RANGES = ["1h", "6h", "24h", "7d", "30d", "90d"];

export default function ServerMonitoringPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [srv, setSrv] = useState<MonitoredServer | null>(null);
  const [range, setRange] = useState("1h");
  const [hist, setHist] = useState<MetricHistory | null>(null);
  const [fr, setFr] = useState<ServerFrappe | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [rules, setRules] = useState<AlertRule[]>([]);

  const load = useCallback(() => {
    monitoringApi.agent(id).then(setSrv).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the server"));
    monitoringApi.metrics(id, range).then(setHist).catch(() => setHist(null));
    monitoringApi.serverFrappe(id).then(setFr).catch(() => setFr(null));
    incidentsApi.list({ server_id: id, status: "active" }).then((r) => setIncidents(r.incidents)).catch(() => setIncidents([]));
  }, [id, range]);
  const clientId = srv?.client_id;
  useEffect(() => {
    if (clientId) alertsApi.rules(clientId).then((r) => setRules(r.rules)).catch(() => setRules([]));
  }, [clientId]);
  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [load]);

  if (error) return <Alert tone="error">{error}</Alert>;
  if (!srv) return <Spinner />;
  const l = srv.latest;
  const a = srv.agent;
  const points = [...(hist?.points ?? [])].reverse();
  const hourly = hist?.resolution === "hourly";
  const asc = hist?.points ?? [];
  const times = asc.map((p) => new Date(hourly ? (p as RollupPoint).hour : (p as MetricPoint).collected_at).getTime());
  const col = (raw: keyof MetricPoint, roll: keyof RollupPoint) =>
    asc.map((p) => ((hourly ? (p as RollupPoint)[roll] : (p as MetricPoint)[raw]) as number | null) ?? null);
  const limits = (key: string): Threshold[] => {
    const r = rules.find((x) => x.key === key)?.effective;
    if (!r?.enabled) return [];
    return [...(r.warn_enabled && r.warn !== null ? [{ value: r.warn, level: "warning" as const }] : []), ...(r.crit !== null ? [{ value: r.crit, level: "critical" as const }] : [])];
  };
  const pctFmt = (v: number) => `${v.toFixed(0)}%`;

  return (
    <>
      <Link href="/monitoring" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Monitoring
      </Link>
      <div className="mb-6">
        <div className="text-sm text-slate-500">{srv.client_name} · <Link href={`/deployments/${srv.deployment_id}`} className="font-mono hover:underline">{srv.site_name}</Link></div>
        <h1 className="mt-1 flex items-center gap-3 font-mono text-2xl font-semibold">{srv.hostname} <AgentStateBadge state={srv.health.state} /></h1>
        <div className="mt-1 text-sm text-slate-500">{srv.roles.join(" · ")} · {srv.environment}</div>
      </div>

      <div className="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {[
          ["CPU", pct(l?.cpu_pct), l?.load1 !== null && l?.load1 !== undefined ? `load ${l.load1}` : ""],
          ["Memory", pct(l?.mem_used_pct), l?.mem_total_mb ? `of ${(l.mem_total_mb / 1024).toFixed(1)} GB · swap ${pct(l.swap_used_pct)}` : ""],
          ["Disk /", pct(l?.disk_used_pct), l?.disk_total_gb ? `of ${l.disk_total_gb} GB` : ""],
          ["Network", rate((l?.net_rx_bps ?? 0) + (l?.net_tx_bps ?? 0)), l ? `in ${rate(l.net_rx_bps)} · out ${rate(l.net_tx_bps)}` : ""],
        ].map(([label, value, hint]) => (
          <Card key={label} className="p-5">
            <div className="text-xs text-slate-500">{label}</div>
            <div className="mt-1 text-2xl font-semibold tabular-nums">{value}</div>
            <div className="text-xs text-slate-500">{hint}</div>
          </Card>
        ))}
      </div>

      <div className="mb-6 grid gap-6 lg:grid-cols-2">
        <Card className="overflow-hidden">
          <CardHeader title="Services" description={l ? `As of ${formatDate(l.collected_at)}` : "No data yet"} />
          <ul className="divide-y divide-slate-100 text-sm">
            {Object.entries(l?.services ?? {}).map(([name, st]) => (
              <li key={name} className="flex items-start gap-3 px-6 py-3">
                <Badge tone={st?.up ? "green" : "red"}>{st?.up ? "up" : "down"}</Badge>
                <div className="min-w-0">
                  <div className="font-medium">{name}</div>
                  <div className="font-mono text-xs break-all text-slate-500">
                    {Object.entries(st ?? {}).filter(([k]) => k !== "up").map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(" · ") || "—"}
                  </div>
                </div>
              </li>
            ))}
            {!l && <li className="px-6 py-6 text-center text-slate-500">The agent hasn&apos;t reported yet.</li>}
          </ul>
        </Card>
        <Card className="p-6">
          <h3 className="font-semibold">Agent</h3>
          {!a ? (
            <p className="mt-2 text-sm text-slate-500">No agent registered. Register it on the Monitoring page, then run Install / update agent.</p>
          ) : (
            <dl className="mt-4 grid grid-cols-[9rem_1fr] gap-y-2 text-sm">
              <dt className="text-slate-500">Token</dt><dd className="font-mono">{a.token_prefix}… ({a.status})</dd>
              <dt className="text-slate-500">Version</dt><dd>{a.agent_version ?? "—"}</dd>
              <dt className="text-slate-500">Last heartbeat</dt><dd>{ago(a.last_heartbeat_at)}{a.last_ip && <span className="text-slate-400"> from {a.last_ip}</span>}</dd>
              <dt className="text-slate-500">Last data</dt><dd className={cx(!srv.health.collecting && a.last_heartbeat_at && "text-amber-600")}>{ago(a.last_collection_at)}</dd>
              <dt className="text-slate-500">Reports every</dt><dd>{srv.config.interval_seconds}s</dd>
              <dt className="text-slate-500">Retention</dt><dd>raw {srv.config.raw_retention_days} days · hourly {srv.config.rollup_retention_days} days</dd>
              <dt className="text-slate-500">Registered</dt><dd>{formatDate(a.created_at)}{a.rotated_at && ` · rotated ${formatDate(a.rotated_at)}`}</dd>
              {a.last_error && (<><dt className="text-slate-500">Last error</dt><dd className="text-red-600">{a.last_error}</dd></>)}
            </dl>
          )}
        </Card>
      </div>

      {incidents.length > 0 && (
        <Card className="mb-6 overflow-hidden">
          <CardHeader title="Active incidents" description="On this server and its sites" />
          <IncidentTable incidents={incidents} showClient={false} />
        </Card>
      )}

      <Card className="mb-6 overflow-hidden">
        <CardHeader
          title="History"
          description={hist ? `${hourly ? "Hourly averages (disk: hourly max)" : "Every sample"} · dashed lines are this client's alert thresholds` : undefined}
          action={
            <div className="flex gap-1">
              {RANGES.map((r) => (
                <button key={r} onClick={() => setRange(r)} className={cx("rounded-md px-2.5 py-1 text-xs font-medium", r === range ? "bg-brand-600 text-white" : "text-slate-600 hover:bg-slate-100")}>{r}</button>
              ))}
            </div>
          }
        />
        <div className="grid gap-6 p-6 md:grid-cols-2">
          <LineChart title="CPU" times={times} series={[{ name: "CPU", values: col("cpu_pct", "cpu_avg") }]} format={pctFmt} yMax={100} thresholds={limits("cpu")} />
          <LineChart title="Memory" times={times} series={[{ name: "Memory", values: col("mem_used_pct", "mem_avg") }]} format={pctFmt} yMax={100} thresholds={limits("memory")} />
          <LineChart title="Disk /" times={times} series={[{ name: "Disk", values: col("disk_used_pct", "disk_max") }]} format={pctFmt} yMax={100} thresholds={limits("disk")} />
          <LineChart title="Network" times={times} series={[{ name: "in", values: col("net_rx_bps", "net_rx_avg") }, { name: "out", values: col("net_tx_bps", "net_tx_avg") }]} format={rate} />
          {fr && fr.history.length > 0 && range !== "7d" && range !== "30d" && range !== "90d" && (
            <>
              <LineChart title="Jobs waiting (24 h)" times={fr.history.map((h) => new Date(h.collected_at).getTime())}
                series={[{ name: "waiting", values: fr.history.map((h) => h.queued) }]} format={(v) => v.toFixed(0)} thresholds={limits("queue_backlog")} />
              <LineChart title="Application errors in the last hour (24 h)" times={fr.history.map((h) => new Date(h.collected_at).getTime())}
                series={[{ name: "errors", values: fr.history.map((h) => h.errors_last_hour) }]} format={(v) => v.toFixed(0)} thresholds={limits("app_errors")} />
            </>
          )}
        </div>
      </Card>

      {fr && (fr.bench || fr.sites.length > 0) && (
        <section className="mb-6 space-y-6">
          <h2 className="font-semibold text-slate-900">Frappe</h2>
          <Card className="overflow-hidden">
            <CardHeader title="Bench health" description={`Probe every ${Math.round(fr.probe_interval_seconds / 60)} min${fr.bench?.probe_version ? ` · probe v${fr.bench.probe_version}` : ""}`} />
            <CheckList checks={fr.bench_checks} />
          </Card>
          {fr.sites.map((s) => <SiteDetail key={s.id} site={s}><BackupDetail site={s} /></SiteDetail>)}
          {fr.bench && <BenchDetail bench={fr.bench} />}
          <Card className="overflow-hidden">
            <CardHeader title="Version history" description="App installs, upgrades and removals seen by the probe" />
            {fr.version_events.length ? (
              <table className="min-w-full text-sm">
                <tbody className="divide-y divide-slate-100">
                  {fr.version_events.map((e, i) => (
                    <tr key={i}>
                      <td className="px-6 py-2 text-xs text-slate-500">{formatDate(e.at)}</td>
                      <td className="px-4 py-2 font-mono text-xs">{e.site}</td>
                      <td className="px-4 py-2 font-medium">{e.app}</td>
                      <td className="px-4 py-2 font-mono text-xs">{e.old_version ?? "—"} → {e.new_version ?? "—"}</td>
                      <td className="px-4 py-2"><Badge tone={e.note === "upgraded" ? "green" : e.note === "removed" || e.note === "downgraded" ? "amber" : "slate"}>{e.note}</Badge></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : <p className="px-6 py-4 text-sm text-slate-500">No changes since the site was first seen.</p>}
          </Card>
        </section>
      )}

      <Card className="overflow-hidden">
        <CardHeader
          title="Collected data"
          description={hist ? `${hist.points.length} ${hist.resolution === "raw" ? "samples" : "hourly rollups"} · ${range} (the table behind the charts)` : undefined}
        />
        <div className="max-h-[28rem] overflow-auto">
          <table className="min-w-full text-sm">
            <thead className="sticky top-0 bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
              {hist?.resolution === "hourly" ? (
                <tr><th className="px-6 py-2">Hour</th><th className="px-4 py-2 text-right">Samples</th><th className="px-4 py-2 text-right">CPU avg / max</th><th className="px-4 py-2 text-right">Memory avg / max</th><th className="px-4 py-2 text-right">Disk max</th><th className="px-4 py-2">Down</th></tr>
              ) : (
                <tr><th className="px-6 py-2">Time</th><th className="px-4 py-2 text-right">CPU</th><th className="px-4 py-2 text-right">Memory</th><th className="px-4 py-2 text-right">Disk</th><th className="px-4 py-2 text-right">Net in / out</th><th className="px-4 py-2">Services</th></tr>
              )}
            </thead>
            <tbody className="divide-y divide-slate-100">
              {hist?.resolution === "hourly"
                ? (points as RollupPoint[]).map((p) => (
                    <tr key={p.hour}>
                      <td className="px-6 py-2">{formatDate(p.hour)}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{p.samples}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{pct(p.cpu_avg)} / {pct(p.cpu_max)}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{pct(p.mem_avg)} / {pct(p.mem_max)}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{pct(p.disk_max)}</td>
                      <td className="px-4 py-2 text-xs text-red-600">{Object.entries(p.service_down).map(([k, v]) => `${k} ×${v}`).join(", ")}</td>
                    </tr>
                  ))
                : (points as MetricPoint[]).map((p) => (
                    <tr key={p.collected_at}>
                      <td className="px-6 py-2">{formatDate(p.collected_at)}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{pct(p.cpu_pct)}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{pct(p.mem_used_pct)}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{pct(p.disk_used_pct)}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{rate(p.net_rx_bps)} / {rate(p.net_tx_bps)}</td>
                      <td className="px-4 py-2"><ServiceChips services={p.services} /></td>
                    </tr>
                  ))}
              {hist && hist.points.length === 0 && <tr><td colSpan={6} className="px-6 py-8 text-center text-slate-500">No data in this range.</td></tr>}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}
