"use client";

import { ArrowRight, BellRing, HeartPulse, Plug, RefreshCw, Siren } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import { bytes } from "@/components/BackupHealth";
import { Sparkline } from "@/components/charts";
import { HealthBadge } from "@/components/FrappeHealth";
import { HostedAppsCard } from "@/components/HostedAppsCard";
import { SeverityBadge } from "@/components/incidents";
import { AgentStateBadge, ago, pct } from "@/components/monitoring";
import { Alert, Badge, Button, Card, CardHeader, EmptyState, LinkButton, PageHeader, Select, Spinner, cx } from "@/components/ui";
import { ApiError, alertsApi, monitoringApi } from "@/lib/api";
import type { HealthStatus, IncidentBrief, MonitoringOverview } from "@/lib/types";

function Tile({ label, value, hint, tone }: { label: string; value: React.ReactNode; hint?: React.ReactNode; tone?: "red" | "amber" | "green" }) {
  return (
    <Card className="p-5">
      <div className="text-xs text-slate-500">{label}</div>
      <div className={cx("mt-1 text-2xl font-semibold tabular-nums", tone === "red" ? "text-red-600" : tone === "amber" ? "text-amber-600" : "text-slate-900")}>{value}</div>
      {hint && <div className="mt-0.5 text-xs text-slate-500">{hint}</div>}
    </Card>
  );
}

function Breakdown({ counts }: { counts: Partial<Record<HealthStatus, number>> }) {
  const parts = (["fail", "warn", "unknown"] as HealthStatus[]).filter((k) => counts[k]);
  if (!parts.length) return <>all healthy</>;
  return <>{parts.map((k) => `${counts[k]} ${k === "fail" ? "failing" : k === "warn" ? "warning" : "no data"}`).join(" · ")}</>;
}

function IncidentPill({ inc }: { inc: IncidentBrief }) {
  if (!inc.count) return <span className="text-xs text-slate-400">—</span>;
  return <Badge tone={inc.worst === "critical" ? "red" : "amber"} dot>{inc.count}</Badge>;
}

function hoursAgo(iso: string) {
  return (Date.now() - new Date(iso).getTime()) / 3600000;
}

function Section({ title, description, action, children }: { title: string; description?: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <Card className="overflow-hidden">
      <CardHeader title={title} description={description} action={action} />
      <div className="overflow-x-auto">{children}</div>
    </Card>
  );
}

const TH = "px-4 py-2 first:pl-6";
const TD = "px-4 py-3 first:pl-6";

export default function MonitoringDashboard() {
  const [data, setData] = useState<MonitoringOverview | null>(null);
  const [client, setClient] = useState("");
  const [clients, setClients] = useState<[string, string][]>([]);
  const [error, setError] = useState<string | null>(null);
  const [evaluating, setEvaluating] = useState(false);

  const load = useCallback(() => {
    monitoringApi.overview(client || undefined).then((d) => {
      setData(d);
      setError(null);
      if (!client) setClients(Array.from(new Map(d.servers.map((s) => [s.client_id, s.client_name])).entries()));
    }).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the dashboard"));
  }, [client]);
  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [load]);

  async function evaluate() {
    setEvaluating(true);
    try {
      await alertsApi.evaluate();
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't evaluate alerts");
    } finally {
      setEvaluating(false);
    }
  }

  const t = data?.totals;
  const online = t?.agents.online ?? 0;
  const workers = useMemo(() => (data?.benches ?? []).reduce((n, b) => n + b.workers, 0), [data]);
  const queued = useMemo(() => (data?.benches ?? []).reduce((n, b) => n + b.queued, 0), [data]);

  return (
    <>
      <PageHeader
        title="Monitoring"
        description="Every monitored server, site, backup and bench in one place. Refreshes every 30 seconds; alert rules are evaluated every minute."
        actions={
          <>
            <LinkButton href="/monitoring/agents" variant="secondary" size="sm"><Plug className="size-4" /> Agents</LinkButton>
            <LinkButton href="/monitoring/alerts" variant="secondary" size="sm"><BellRing className="size-4" /> Alert rules</LinkButton>
            <LinkButton href="/incidents" variant="secondary" size="sm"><Siren className="size-4" /> Incidents</LinkButton>
          </>
        }
      />
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Select value={client} onChange={(e) => setClient(e.target.value)} className="w-auto min-w-56" aria-label="Client">
          <option value="">All clients</option>
          {clients.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </Select>
        <Button variant="ghost" size="sm" onClick={evaluate} loading={evaluating} title="Evaluate alert rules now instead of waiting for the next minute">
          <RefreshCw className="size-4" /> Evaluate alerts now
        </Button>
        {data && <span className="text-xs text-slate-500">Updated {ago(data.generated_at)}</span>}
      </div>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}
      {!data || !t ? (
        <Spinner />
      ) : t.servers === 0 ? (
        <Card><EmptyState icon={HeartPulse} title="Nothing monitored yet" description="Servers appear here once a deployment or existing setup is created and its agent is installed." /></Card>
      ) : (
        <div className="space-y-6">
          {/* ---------------------------------------------------------------- infrastructure overview */}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
            <Tile label="Servers online" value={`${online} / ${t.servers}`} tone={online < t.servers ? "amber" : undefined}
              hint={`${t.clients} client${t.clients === 1 ? "" : "s"} · ${t.deployments} setup${t.deployments === 1 ? "" : "s"}`} />
            <Tile label="Active incidents" value={t.incidents.critical + t.incidents.warning}
              tone={t.incidents.critical ? "red" : t.incidents.warning ? "amber" : "green"}
              hint={`${t.incidents.critical} critical · ${t.incidents.warning} warning${t.incidents.acknowledged ? ` · ${t.incidents.acknowledged} acknowledged` : ""}`} />
            <Tile label="Sites healthy" value={`${t.sites.ok ?? 0} / ${data.sites.length}`} tone={t.sites.fail ? "red" : t.sites.warn ? "amber" : undefined}
              hint={data.sites.length ? <Breakdown counts={t.sites} /> : "no probe data yet"} />
            <Tile label="Backups healthy" value={`${t.backups.ok ?? 0} / ${data.backups.length}`} tone={t.backups.fail ? "red" : t.backups.warn ? "amber" : undefined}
              hint={data.backups.length ? <Breakdown counts={t.backups} /> : "no backup data yet"} />
            <Tile label="Background workers" value={workers} hint={`${queued} job${queued === 1 ? "" : "s"} waiting · ${t.benches} bench${t.benches === 1 ? "" : "es"}`} />
          </div>

          {/* ---------------------------------------------------------------- incidents */}
          <Section title="Active incidents" description="Open and acknowledged, most severe first"
            action={<Link href="/incidents" className="inline-flex items-center gap-1 text-sm font-medium text-brand-700 hover:underline">All incidents <ArrowRight className="size-4" /></Link>}>
            {data.incidents.length ? (
              <ul className="divide-y divide-slate-100 text-sm">
                {data.incidents.map((i) => (
                  <li key={i.id} className="flex flex-wrap items-center gap-3 px-6 py-3">
                    <SeverityBadge severity={i.severity} />
                    <Link href={`/incidents/${i.id}`} className="min-w-0 flex-1 font-medium hover:underline">{i.title}</Link>
                    {i.status === "acknowledged" && <Badge tone="sky">acknowledged</Badge>}
                    <span className="text-xs text-slate-500">{i.client_name} · opened {ago(i.opened_at)}</span>
                  </li>
                ))}
              </ul>
            ) : <p className="px-6 py-5 text-sm text-slate-500">No active incidents.</p>}
          </Section>

          {/* ---------------------------------------------------------------- server health */}
          <Section title="Server health" description="Latest sample; trends are 10-minute averages over the last 6 hours">
            <table className="min-w-full text-sm">
              <thead>
                <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                  <th className={TH}>Server</th><th className={TH}>Agent</th><th className={TH}>CPU (6 h)</th><th className={cx(TH, "text-right")}>CPU</th>
                  <th className={TH}>Memory (6 h)</th><th className={cx(TH, "text-right")}>Mem</th><th className={cx(TH, "text-right")}>Disk</th>
                  <th className={TH}>Services</th><th className={TH}>Incidents</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {data.servers.map((s) => (
                  <tr key={s.server_id} className="align-middle">
                    <td className={TD}>
                      <Link href={`/monitoring/servers/${s.server_id}`} className="font-mono font-medium hover:underline">{s.hostname}</Link>
                      <div className="text-xs text-slate-500">{s.client_name} · {s.roles.join("/")} · {s.environment}</div>
                    </td>
                    <td className={TD}><AgentStateBadge state={s.state} /></td>
                    <td className={TD}><Sparkline values={s.spark.cpu} label={`CPU on ${s.hostname}`} /></td>
                    <td className={cx(TD, "text-right tabular-nums")}>{pct(s.latest?.cpu_pct)}</td>
                    <td className={TD}><Sparkline values={s.spark.mem} label={`Memory on ${s.hostname}`} /></td>
                    <td className={cx(TD, "text-right tabular-nums")}>{pct(s.latest?.mem_used_pct)}</td>
                    <td className={cx(TD, "text-right tabular-nums", (s.latest?.disk_used_pct ?? 0) >= 80 && "font-semibold text-amber-700")}>{pct(s.latest?.disk_used_pct)}</td>
                    <td className={TD}>
                      {!s.latest ? <span className="text-xs text-slate-400">—</span>
                        : s.services_down.length ? <span className="flex flex-wrap gap-1">{s.services_down.map((n) => <Badge key={n} tone="red">{n} down</Badge>)}</span>
                        : <Badge tone="green">all up</Badge>}
                    </td>
                    <td className={TD}><IncidentPill inc={s.incidents} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Section>

          {/* ---------------------------------------------------------------- site health */}
          <Section title="Site health" description="From the Frappe probe on each primary app server">
            {data.sites.length ? (
              <table className="min-w-full text-sm">
                <thead>
                  <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                    <th className={TH}>Site</th><th className={TH}>Status</th><th className={TH}>Versions</th>
                    <th className={cx(TH, "text-right")}>Errors / h</th><th className={TH}>Needs attention</th><th className={TH}>Incidents</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {data.sites.map((s) => (
                    <tr key={s.id} className="align-top">
                      <td className={TD}>
                        {s.server_id ? <Link href={`/monitoring/servers/${s.server_id}`} className="font-mono font-medium hover:underline">{s.site_name}</Link> : <span className="font-mono">{s.site_name}</span>}
                        <div className="text-xs text-slate-500">{s.client_name} · probed {ago(s.collected_at)}</div>
                      </td>
                      <td className={TD}><HealthBadge status={s.status} /></td>
                      <td className={cx(TD, "font-mono text-xs text-slate-600")}>
                        frappe {s.frappe_version ?? "?"}{s.erpnext_version && <><br />erpnext {s.erpnext_version}</>}
                        <div className="font-sans text-slate-400">{s.apps} apps</div>
                      </td>
                      <td className={cx(TD, "text-right tabular-nums")}>{s.errors_last_hour ?? "—"}</td>
                      <td className={TD}>
                        <span className="flex flex-wrap gap-1">
                          {s.problems.map((c) => <Badge key={c.id} tone={c.status === "fail" ? "red" : "amber"}><span title={c.detail}>{c.label}</span></Badge>)}
                          {!s.problems.length && <span className="text-xs text-slate-400">—</span>}
                        </span>
                      </td>
                      <td className={TD}><IncidentPill inc={s.incidents} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : <p className="px-6 py-5 text-sm text-slate-500">No sites discovered yet. The agent on each primary app server probes its bench every 5 minutes.</p>}
          </Section>

          {/* ---------------------------------------------------------------- backups */}
          <Section title="Backups" description="Newest complete database backup, integrity, offsite copy and last restore test per site">
            {data.backups.length ? (
              <table className="min-w-full text-sm">
                <thead>
                  <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                    <th className={TH}>Site</th><th className={TH}>Status</th><th className={TH}>Newest database</th>
                    <th className={TH}>Integrity</th><th className={TH}>Offsite</th><th className={TH}>Restore test</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {data.backups.map((b) => {
                    const check = (id: string) => b.checks[id];
                    const cell = (id: string) => {
                      const c = check(id);
                      return c ? <span title={c.detail}><HealthBadge status={c.status} /></span> : <span className="text-xs text-slate-400">—</span>;
                    };
                    const age = b.database ? hoursAgo(b.database.taken_at) : null;
                    return (
                      <tr key={b.site_id} className="align-top">
                        <td className={TD}>
                          {b.server_id ? <Link href={`/monitoring/servers/${b.server_id}`} className="font-mono font-medium hover:underline">{b.site_name}</Link> : <span className="font-mono">{b.site_name}</span>}
                          <div className="text-xs text-slate-500">{b.client_name} · {bytes(b.local_bytes)} on the server</div>
                        </td>
                        <td className={TD}><HealthBadge status={b.status} /></td>
                        <td className={cx(TD, "text-xs")}>
                          {b.database ? (
                            <>
                              <div className={cx("font-medium tabular-nums", check("database")?.status === "fail" ? "text-red-600" : check("database")?.status === "warn" ? "text-amber-700" : "text-slate-800")}>
                                {age !== null && (age < 48 ? `${age.toFixed(age < 10 ? 1 : 0)} h ago` : `${Math.round(age / 24)} days ago`)}
                              </div>
                              <div className="text-slate-500">{bytes(b.database.bytes)}</div>
                            </>
                          ) : <span className="text-red-600">{check("database")?.detail ?? "none found"}</span>}
                        </td>
                        <td className={TD}>{cell("integrity")}</td>
                        <td className={TD}>{b.offsite_configured ? cell("offsite") : <Badge tone="slate">not set up</Badge>}</td>
                        <td className={TD}>
                          {cell("restore_test")}
                          {b.last_restore_test && <div className="mt-1 text-[11px] text-slate-500">{ago(b.last_restore_test.at)}</div>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            ) : <p className="px-6 py-5 text-sm text-slate-500">No backup data yet.</p>}
          </Section>

          {/* ---------------------------------------------------------------- workers + scheduler */}
          <Section title="Workers and scheduler" description="RQ workers and queues per bench; scheduler state per site">
            {data.benches.length ? (
              <table className="min-w-full text-sm">
                <thead>
                  <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                    <th className={TH}>Bench</th><th className={TH}>Status</th><th className={cx(TH, "text-right")}>Workers</th>
                    <th className={cx(TH, "text-right")}>Waiting</th><th className={cx(TH, "text-right")}>Running</th><th className={cx(TH, "text-right")}>Failed</th>
                    <th className={cx(TH, "text-right")}>Over 10 min</th><th className={TH}>Scheduler</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {data.benches.map((b) => (
                    <tr key={b.deployment_id} className="align-top">
                      <td className={TD}>
                        <Link href={`/monitoring/servers/${b.server_id}`} className="font-mono font-medium hover:underline">{b.site_name}</Link>
                        <div className="text-xs text-slate-500">{b.client_name} · {b.hostname} · probed {ago(b.collected_at)}</div>
                      </td>
                      <td className={TD}><HealthBadge status={b.status} /></td>
                      <td className={cx(TD, "text-right tabular-nums")}>
                        <span className={cx(!b.workers && "font-semibold text-red-600")}>{b.workers}</span>
                        <div className="text-[11px] text-slate-500">{b.busy} busy{b.suspended ? ` · ${b.suspended} suspended` : ""}</div>
                      </td>
                      <td className={cx(TD, "text-right tabular-nums", b.queued > 100 && "font-semibold text-amber-700")} title={b.queues.map((q) => `${q.name}: ${q.queued}`).join(", ")}>{b.queued}</td>
                      <td className={cx(TD, "text-right tabular-nums")}>{b.running}</td>
                      <td className={cx(TD, "text-right tabular-nums")}>{b.failed}</td>
                      <td className={cx(TD, "text-right tabular-nums")}>{b.long_running}</td>
                      <td className={TD}>
                        <ul className="space-y-1">
                          {b.schedulers.map((s) => (
                            <li key={s.site_name} className="flex items-center gap-2 text-xs" title={s.detail}>
                              <HealthBadge status={s.status} /> <span className="font-mono text-slate-600">{s.site_name}</span>
                            </li>
                          ))}
                          {!b.schedulers.length && <li className="text-xs text-slate-400">—</li>}
                        </ul>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : <p className="px-6 py-5 text-sm text-slate-500">No bench data yet.</p>}
          </Section>

          <HostedAppsCard />

          <p className="text-xs text-slate-500">
            Historical charts for CPU, memory, disk, network and queues are on each server&apos;s page. Thresholds and notifications: Alert rules, and Settings → Alert notifications.
          </p>
        </div>
      )}
    </>
  );
}
