"use client";

import { ArrowLeft, BellRing, BellOff, CheckCircle2, Eye, MessageSquare, RotateCcw, Siren, Sparkles, TrendingDown, TrendingUp, Wrench } from "lucide-react";
import Link from "next/link";
import { use, useCallback, useEffect, useState } from "react";

import { AIInvestigationPanel } from "@/components/AIInvestigation";
import { LineChart } from "@/components/charts";
import { CheckList } from "@/components/FrappeHealth";
import { IncidentStatusBadge, SeverityBadge, duration } from "@/components/incidents";
import { ago } from "@/components/monitoring";
import { Alert, Badge, Button, Card, CardHeader, Spinner, Textarea, cx, formatDate } from "@/components/ui";
import { ApiError, incidentsApi } from "@/lib/api";
import type { HealthCheck, IncidentDetail, IncidentEvent } from "@/lib/types";

const KIND: Record<IncidentEvent["kind"], { label: string; icon: React.ComponentType<{ className?: string }>; cls: string }> = {
  opened: { label: "Opened", icon: Siren, cls: "bg-red-50 text-red-600" },
  escalated: { label: "Escalated", icon: TrendingUp, cls: "bg-red-50 text-red-600" },
  deescalated: { label: "Severity lowered", icon: TrendingDown, cls: "bg-amber-50 text-amber-600" },
  reopened: { label: "Reopened", icon: RotateCcw, cls: "bg-red-50 text-red-600" },
  acknowledged: { label: "Acknowledged", icon: Eye, cls: "bg-sky-50 text-sky-600" },
  note: { label: "Note", icon: MessageSquare, cls: "bg-slate-100 text-slate-600" },
  resolved: { label: "Resolved", icon: CheckCircle2, cls: "bg-emerald-50 text-emerald-600" },
  notified: { label: "Notified", icon: BellRing, cls: "bg-slate-100 text-slate-600" },
  notify_failed: { label: "Notification failed", icon: BellOff, cls: "bg-amber-50 text-amber-700" },
  ai_investigated: { label: "AI investigation", icon: Sparkles, cls: "bg-slate-100 text-slate-900" },
  fix_prepared: { label: "Fix prepared", icon: Wrench, cls: "bg-violet-50 text-violet-600" },
};

type Sample = { at: string; value: number | null };

function fmt(unit: string) {
  return (v: number) => (unit === "%" ? `${v.toFixed(0)}%` : `${Number.isInteger(v) ? v : v.toFixed(1)}${unit ? ` ${unit}` : ""}`);
}

function Raw({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === "") return <span className="text-slate-400">—</span>;
  if (typeof value !== "object") return <span className="break-all">{String(value)}</span>;
  return <pre className="max-h-64 overflow-auto rounded-lg bg-slate-50 p-3 font-mono text-[11px] leading-relaxed text-slate-700 ring-1 ring-slate-200">{JSON.stringify(value, null, 2)}</pre>;
}

/** Evidence snapshot: a chart for metric samples, a check list for backup checks, the rest as data. */
function Evidence({ evidence, unit, warn, crit }: { evidence: Record<string, unknown>; unit: string; warn?: number | null; crit?: number | null }) {
  const samples = Array.isArray(evidence.samples) ? (evidence.samples as Sample[]) : null;
  const checks = Array.isArray(evidence.checks) ? (evidence.checks as HealthCheck[]) : null;
  const states = Array.isArray(evidence.states) ? (evidence.states as ({ at: string; up?: boolean } & Record<string, unknown>)[]) : null;
  const skip = new Set(["samples", "checks", "states", "detail", "value", "threshold"]);
  const rest = Object.entries(evidence).filter(([k, v]) => !skip.has(k) && v !== null && v !== undefined && !(Array.isArray(v) && !v.length));
  return (
    <div className="space-y-4">
      {samples && samples.length > 0 && (
        <LineChart
          title="Samples at the time"
          times={samples.map((s) => new Date(s.at).getTime())}
          series={[{ name: "value", values: samples.map((s) => s.value) }]}
          format={fmt(unit)}
          yMax={unit === "%" ? 100 : undefined}
          thresholds={[...(warn != null ? [{ value: warn, level: "warning" as const }] : []), ...(crit != null ? [{ value: crit, level: "critical" as const }] : [])]}
          height={140}
        />
      )}
      {checks && <div className="-mx-6 border-y border-slate-100"><CheckList checks={checks} /></div>}
      {states && (
        <table className="text-xs">
          <tbody>
            {states.map((s, i) => (
              <tr key={i}>
                <td className="py-0.5 pr-4 text-slate-500">{formatDate(s.at)}</td>
                <td className="py-0.5 pr-4"><Badge tone={s.up ? "green" : "red"}>{s.up ? "up" : "down"}</Badge></td>
                <td className="py-0.5 font-mono text-slate-600">{Object.entries(s).filter(([k]) => k !== "at" && k !== "up").map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join(" · ")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {rest.length > 0 && (
        <dl className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[11rem_1fr]">
          {rest.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-slate-500">{k.replaceAll("_", " ")}</dt>
              <dd className="min-w-0 text-slate-800"><Raw value={v} /></dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

export default function IncidentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [inc, setInc] = useState<IncidentDetail | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());

  const load = useCallback(() => {
    incidentsApi.get(id).then(setInc).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the incident"));
  }, [id]);
  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [load]);

  async function act(key: string, fn: () => Promise<IncidentDetail>) {
    setBusy(key);
    setError(null);
    try {
      setInc(await fn());
      setNote("");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't work");
    } finally {
      setBusy(null);
    }
  }

  if (!inc) return error ? <Alert tone="error">{error}</Alert> : <Spinner />;
  const resolved = inc.status === "resolved";

  return (
    <>
      <Link href="/incidents" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Incidents
      </Link>
      <div className="mb-6">
        <div className="flex flex-wrap items-center gap-2"><SeverityBadge severity={inc.severity} /> <IncidentStatusBadge status={inc.status} /> <Badge>{inc.rule_label}</Badge></div>
        <h1 className="mt-2 text-2xl font-semibold tracking-tight text-slate-900">{inc.title}</h1>
        <div className="mt-1 flex flex-wrap gap-x-2 text-sm text-slate-500">
          {inc.client_name && <span>{inc.client_name}</span>}
          {inc.deployment_id && <>· <Link href={`/deployments/${inc.deployment_id}`} className="font-mono hover:underline">{inc.site_name}</Link></>}
          {inc.server_id && <>· <Link href={`/monitoring/servers/${inc.server_id}`} className="font-mono hover:underline">{inc.hostname}</Link></>}
          {inc.frappe_site && inc.frappe_site !== inc.site_name && <>· <span className="font-mono">{inc.frappe_site}</span></>}
        </div>
      </div>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}

      <div className="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {[
          ["Opened", formatDate(inc.opened_at), ago(inc.opened_at)],
          ["Duration", duration(inc.opened_at, inc.resolved_at), resolved ? `resolved ${inc.resolution === "auto" ? "automatically" : `by ${inc.resolved_by ?? "hand"}`}` : "still active"],
          ["Latest value", inc.value === null ? "—" : fmt(inc.unit)(inc.value), inc.threshold !== null ? `threshold ${fmt(inc.unit)(inc.threshold)}` : inc.peak_severity !== inc.severity ? `peaked ${inc.peak_severity}` : ""],
          ["Seen", `×${inc.occurrences}`, `last ${ago(inc.last_seen_at)}${inc.reopen_count ? ` · reopened ×${inc.reopen_count}` : ""}`],
        ].map(([label, value, hint]) => (
          <Card key={label} className="p-5">
            <div className="text-xs text-slate-500">{label}</div>
            <div className="mt-1 text-lg font-semibold tabular-nums">{value}</div>
            <div className="text-xs text-slate-500">{hint}</div>
          </Card>
        ))}
      </div>

      <div className="grid gap-6 lg:grid-cols-[1fr_22rem]">
        <div className="min-w-0 space-y-6">
          <Card className="overflow-hidden">
            <CardHeader title="Evidence" description="The latest data behind this incident" />
            <div className="space-y-4 p-6">
              {inc.detail && <p className="text-sm whitespace-pre-line text-slate-700">{inc.detail}</p>}
              <Evidence evidence={inc.evidence} unit={inc.unit} {...(inc.severity === "warning" ? { warn: inc.threshold } : { crit: inc.threshold })} />
            </div>
          </Card>

          <AIInvestigationPanel incidentId={inc.id} resolved={resolved} onTimelineChange={load} />

          <Card className="overflow-hidden">
            <CardHeader title="Timeline" description="Every change, note and notification, oldest first" />
            <ol className="relative space-y-0 px-6 py-4">
              {inc.events.map((e, idx) => {
                const k = KIND[e.kind] ?? KIND.note;
                const Icon = k.icon;
                const hasEvidence = Object.keys(e.evidence ?? {}).length > 0 && !["notified", "notify_failed", "ai_investigated", "fix_prepared"].includes(e.kind);
                return (
                  <li key={e.id} className="relative flex gap-3 pb-5">
                    {idx < inc.events.length - 1 && <span className="absolute top-8 left-4 h-[calc(100%-1.5rem)] w-px bg-slate-200" />}
                    <span className={cx("grid size-8 shrink-0 place-items-center rounded-full", k.cls)}><Icon className="size-4" /></span>
                    <div className="min-w-0 flex-1 pt-1">
                      <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
                        <span className="font-medium text-slate-900">{k.label}</span>
                        {e.severity && ["opened", "escalated", "deescalated", "reopened"].includes(e.kind) && <SeverityBadge severity={e.severity} />}
                        <span className="text-xs text-slate-500">{formatDate(e.at)}{e.actor_email && ` · ${e.actor_email}`}</span>
                      </div>
                      {e.message && <p className="mt-0.5 text-sm whitespace-pre-line text-slate-600">{e.message}</p>}
                      {e.kind === "fix_prepared" && typeof e.evidence?.run_id === "string" && (
                        <Link href={`/runs/${e.evidence.run_id}`} className="mt-1 inline-block text-xs font-medium text-brand-700 hover:underline">Open the run</Link>
                      )}
                      {hasEvidence && (
                        <button className="mt-1 text-xs font-medium text-brand-700 hover:underline" onClick={() => setOpen((s) => { const n = new Set(s); if (n.has(e.id)) n.delete(e.id); else n.add(e.id); return n; })}>
                          {open.has(e.id) ? "Hide evidence" : "Show evidence at this point"}
                        </button>
                      )}
                      {open.has(e.id) && <div className="mt-3 rounded-xl p-4 ring-1 ring-slate-200"><Evidence evidence={e.evidence} unit={inc.unit} /></div>}
                    </div>
                  </li>
                );
              })}
            </ol>
          </Card>
        </div>

        <Card className="h-fit p-6">
          <h3 className="font-semibold">Respond</h3>
          <p className="mt-1 text-xs text-slate-500">
            {resolved ? "Resolved. If the problem returns within 30 minutes this incident reopens." :
              "Acknowledge to show someone is on it. Resolving by hand while the condition still holds reopens it at the next evaluation."}
          </p>
          <Textarea className="mt-4" placeholder="What you found or did (optional for acknowledge / resolve)" value={note} onChange={(e) => setNote(e.target.value)} maxLength={4000} />
          <div className="mt-3 flex flex-wrap gap-2">
            {inc.status === "open" && (
              <Button size="sm" loading={busy === "ack"} onClick={() => act("ack", () => incidentsApi.acknowledge(inc.id, note))}><Eye className="size-4" /> Acknowledge</Button>
            )}
            {!resolved && (
              <Button size="sm" variant="secondary" loading={busy === "resolve"} onClick={() => act("resolve", () => incidentsApi.resolve(inc.id, note))}><CheckCircle2 className="size-4" /> Resolve</Button>
            )}
            <Button size="sm" variant="ghost" disabled={!note.trim()} loading={busy === "note"} onClick={() => act("note", () => incidentsApi.note(inc.id, note))}><MessageSquare className="size-4" /> Add note</Button>
          </div>
          {inc.acknowledged_by && <p className="mt-4 text-xs text-slate-500">Acknowledged by {inc.acknowledged_by} {ago(inc.acknowledged_at)}.</p>}
        </Card>
      </div>
    </>
  );
}
