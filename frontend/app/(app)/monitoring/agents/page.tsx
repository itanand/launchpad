"use client";

import { ArrowLeft, ArrowRight, HeartPulse, KeyRound, Plug, RotateCw, ShieldOff } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";

import { SiteSummary } from "@/components/FrappeHealth";
import { AgentStateBadge, ServiceChips, ago, pct } from "@/components/monitoring";
import { Alert, Button, Card, CardHeader, EmptyState, PageHeader, Select, Spinner, cx } from "@/components/ui";
import { ApiError, monitoringApi, runsApi } from "@/lib/api";
import type { AgentState, FrappeOverview, MonitoredServer } from "@/lib/types";

export default function MonitoringAgentsPage() {
  const router = useRouter();
  const [data, setData] = useState<{ public_url: string; servers: MonitoredServer[] } | null>(null);
  const [frappe, setFrappe] = useState<FrappeOverview | null>(null);
  const [client, setClient] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    monitoringApi.agents().then(setData).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load monitoring"));
    monitoringApi.frappe().then(setFrappe).catch(() => setFrappe(null));
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [load]);

  const clients = useMemo(() => Array.from(new Map((data?.servers ?? []).map((s) => [s.client_id, s.client_name])).entries()), [data]);
  const shown = (data?.servers ?? []).filter((s) => !client || s.client_id === client);
  const byDep = Array.from(
    shown.reduce((m, s) => m.set(s.deployment_id, [...(m.get(s.deployment_id) ?? []), s]), new Map<string, MonitoredServer[]>()).values(),
  );
  const counts = shown.reduce((m, s) => ({ ...m, [s.health.state]: (m[s.health.state] ?? 0) + 1 }), {} as Partial<Record<AgentState, number>>);

  async function act(key: string, fn: () => Promise<unknown>, confirmText?: string) {
    if (confirmText && !confirm(confirmText)) return;
    setBusy(key);
    setError(null);
    try {
      await fn();
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't work");
    } finally {
      setBusy(null);
    }
  }

  async function installPlan(depId: string) {
    setBusy(`plan-${depId}`);
    setError(null);
    try {
      const run = await runsApi.startPlan(depId, "monitoring");
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't start the plan");
      setBusy(null);
    }
  }

  return (
    <>
      <Link href="/monitoring" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Monitoring
      </Link>
      <PageHeader
        title="Agents"
        description="The Launchpad agent on each server sends CPU, memory, disk, network and MariaDB / Redis / Nginx / Supervisor health over HTTPS."
      />
      {data && !data.public_url && (
        <Alert tone="warning" title="Agents can't be installed yet" className="mb-6">
          Set <code>LAUNCHPAD_PUBLIC_URL</code> on the Launchpad server (the HTTPS address agents report to), then restart the backend and worker.
        </Alert>
      )}
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}
      {!data ? (
        <Spinner />
      ) : data.servers.length === 0 ? (
        <Card><EmptyState icon={HeartPulse} title="No servers yet" description="Servers appear here once a deployment is created." /></Card>
      ) : (
        <>
          <div className="mb-6 flex flex-wrap items-center gap-3">
            <Select value={client} onChange={(e) => setClient(e.target.value)} className="w-auto min-w-56">
              <option value="">All clients</option>
              {clients.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </Select>
            {(["online", "stale", "offline", "never", "unregistered", "revoked"] as AgentState[]).filter((s) => counts[s]).map((s) => (
              <span key={s} className="flex items-center gap-1.5 text-sm text-slate-600"><AgentStateBadge state={s} /> {counts[s]}</span>
            ))}
          </div>
          <div className="space-y-6">
            {byDep.map((servers) => {
              const d = servers[0];
              return (
                <Card key={d.deployment_id} className="overflow-hidden">
                  <CardHeader
                    title={<Link href={`/deployments/${d.deployment_id}`} className="font-mono hover:underline">{d.site_name}</Link>}
                    description={`${d.client_name} · reports every ${d.config.interval_seconds}s · raw ${d.config.raw_retention_days}d, hourly ${d.config.rollup_retention_days}d`}
                    action={
                      <Button size="sm" variant="secondary" disabled={!data.public_url} loading={busy === `plan-${d.deployment_id}`} onClick={() => installPlan(d.deployment_id)}
                        title="Plan → approve → install, monitoring step only">
                        <Plug className="size-4" /> Install / update agent
                      </Button>
                    }
                  />
                  <div className="overflow-x-auto">
                    <table className="min-w-full text-sm">
                      <thead>
                        <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                          <th className="px-6 py-2">Server</th>
                          <th className="px-4 py-2">Agent</th>
                          <th className="px-4 py-2">Heartbeat</th>
                          <th className="px-4 py-2 text-right">CPU</th>
                          <th className="px-4 py-2 text-right">Memory</th>
                          <th className="px-4 py-2 text-right">Disk</th>
                          <th className="px-4 py-2">Services</th>
                          <th className="px-4 py-2" />
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {servers.map((s) => (
                          <tr key={s.server_id} className="align-top">
                            <td className="px-6 py-3">
                              <Link href={`/monitoring/servers/${s.server_id}`} className="font-mono font-medium hover:underline">{s.hostname}</Link>
                              <div className="text-xs text-slate-500">{s.roles.join(" · ")} · {s.environment}</div>
                            </td>
                            <td className="px-4 py-3">
                              <AgentStateBadge state={s.health.state} />
                              {s.agent && <div className="mt-1 font-mono text-[11px] text-slate-400">{s.agent.token_prefix}… {s.agent.agent_version && `v${s.agent.agent_version}`}</div>}
                            </td>
                            <td className="px-4 py-3 text-xs text-slate-600">
                              <div>{ago(s.agent?.last_heartbeat_at)}</div>
                              <div className={cx(s.agent?.last_heartbeat_at && !s.health.collecting && "text-amber-600")}>
                                data {ago(s.agent?.last_collection_at)}
                              </div>
                              {s.agent?.last_error && <div className="mt-1 line-clamp-2 max-w-56 text-red-600" title={s.agent.last_error}>{s.agent.last_error}</div>}
                            </td>
                            <td className="px-4 py-3 text-right tabular-nums">{pct(s.latest?.cpu_pct)}</td>
                            <td className="px-4 py-3 text-right tabular-nums">{pct(s.latest?.mem_used_pct)}</td>
                            <td className="px-4 py-3 text-right tabular-nums">{pct(s.latest?.disk_used_pct)}</td>
                            <td className="px-4 py-3"><ServiceChips services={s.latest?.services} /></td>
                            <td className="px-4 py-3">
                              <div className="flex justify-end gap-1">
                                {(!s.agent || s.agent.status === "revoked") ? (
                                  <Button size="sm" variant="ghost" loading={busy === `reg-${s.server_id}`} onClick={() => act(`reg-${s.server_id}`, () => monitoringApi.register(s.server_id))} title="Register an agent (new token)">
                                    <KeyRound className="size-4" />
                                  </Button>
                                ) : (
                                  <>
                                    <Button size="sm" variant="ghost" loading={busy === `rot-${s.server_id}`} title="Rotate the token (the old one stops working now)"
                                      onClick={() => act(`rot-${s.server_id}`, () => monitoringApi.rotate(s.server_id), `Rotate the agent token for ${s.hostname}? It stops reporting until the new token is installed (Install / update agent).`)}>
                                      <RotateCw className="size-4" />
                                    </Button>
                                    <Button size="sm" variant="ghost" loading={busy === `rev-${s.server_id}`} title="Revoke: the agent can't report any more"
                                      onClick={() => act(`rev-${s.server_id}`, () => monitoringApi.revoke(s.server_id), `Revoke the agent on ${s.hostname}? It can no longer send data.`)}>
                                      <ShieldOff className="size-4" />
                                    </Button>
                                  </>
                                )}
                                <Link href={`/monitoring/servers/${s.server_id}`} className="rounded-md p-2 text-slate-400 hover:bg-slate-100 hover:text-slate-700"><ArrowRight className="size-4" /></Link>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {(() => {
                    const f = frappe?.deployments.find((x) => x.deployment_id === d.deployment_id);
                    if (!f) return (
                      <div className="border-t border-slate-100 px-6 py-3 text-xs text-slate-500">
                        Frappe sites: no probe data yet (the agent on the primary app server reports every 5 minutes).
                      </div>
                    );
                    return (
                      <div className="border-t border-slate-100">
                        <div className="bg-slate-50/60 px-6 py-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">
                          Frappe sites · workers {f.bench?.workers.length ?? 0} · waiting {f.bench?.queues.reduce((n, q) => n + q.queued, 0) ?? 0} · failed {f.bench?.queues.reduce((n, q) => n + q.failed, 0) ?? 0}
                        </div>
                        <div className="divide-y divide-slate-50">{f.sites.map((s) => <SiteSummary key={s.id} site={s} />)}</div>
                      </div>
                    );
                  })()}
                </Card>
              );
            })}
          </div>
          <p className="mt-6 text-xs text-slate-500">
            Online: heard from within 3 report intervals. Late: within 15. Interval and retention are set in Settings (all clients) or on a client&apos;s page.
          </p>
        </>
      )}
    </>
  );
}
