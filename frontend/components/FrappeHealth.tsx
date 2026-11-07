"use client";

import { CheckCircle2, CircleHelp, TriangleAlert, XCircle } from "lucide-react";

import { ago } from "@/components/monitoring";
import { Badge, Card, CardHeader, cx, formatDate, type BadgeTone } from "@/components/ui";
import type { FrappeBenchInfo, FrappeSiteInfo, HealthCheck, HealthStatus } from "@/lib/types";

const STATUS: Record<HealthStatus, { tone: BadgeTone; label: string; icon: React.ComponentType<{ className?: string }>; cls: string }> = {
  ok: { tone: "green", label: "Healthy", icon: CheckCircle2, cls: "text-emerald-600" },
  warn: { tone: "amber", label: "Warning", icon: TriangleAlert, cls: "text-amber-500" },
  fail: { tone: "red", label: "Failing", icon: XCircle, cls: "text-red-600" },
  unknown: { tone: "slate", label: "No data", icon: CircleHelp, cls: "text-slate-300" },
};

export function HealthBadge({ status }: { status: HealthStatus }) {
  return <Badge tone={STATUS[status].tone} dot>{STATUS[status].label}</Badge>;
}

export function CheckList({ checks }: { checks: HealthCheck[] }) {
  return (
    <ul className="divide-y divide-slate-50">
      {checks.map((c) => {
        const S = STATUS[c.status];
        return (
          <li key={c.id} className={cx("flex gap-3 px-6 py-2.5 text-sm", c.status === "fail" && "bg-red-50/40")}>
            <S.icon className={cx("mt-0.5 size-4 shrink-0", S.cls)} />
            <span className="w-44 shrink-0 font-medium text-slate-700">{c.label}</span>
            <span className={cx("min-w-0", c.status === "fail" ? "text-red-700" : "text-slate-600")}>{c.detail}</span>
          </li>
        );
      })}
    </ul>
  );
}

/** Compact summary of a site for the Monitoring overview. */
export function SiteSummary({ site }: { site: FrappeSiteInfo }) {
  const bad = [...site.checks, ...(site.backup?.checks ?? []).map((c) => ({ ...c, id: `backup-${c.id}` }))].filter((c) => c.status === "fail" || c.status === "warn");
  return (
    <div className="flex flex-wrap items-center gap-3 px-6 py-3 text-sm">
      <span className="font-mono font-medium">{site.site_name}</span>
      <HealthBadge status={site.status} />
      <span className="text-xs text-slate-500">
        Frappe {site.frappe_version ?? "?"}{site.erpnext_version && ` · ERPNext ${site.erpnext_version}`} · {site.apps.length} apps
      </span>
      <span className="ml-auto flex flex-wrap gap-1.5">
        {bad.map((c) => <Badge key={c.id} tone={c.status === "fail" ? "red" : "amber"}>{c.label}</Badge>)}
      </span>
    </div>
  );
}

function JobTable({ jobs, kind }: { jobs: FrappeBenchInfo["failed_jobs"]; kind: "failed" | "long" }) {
  if (!jobs.length) return <p className="px-6 py-4 text-sm text-slate-500">None.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="min-w-full text-sm">
        <thead className="bg-slate-50 text-left text-xs text-slate-500 uppercase">
          <tr><th className="px-6 py-2">Job</th><th className="px-4 py-2">Site</th><th className="px-4 py-2">Queue</th>
            <th className="px-4 py-2">{kind === "long" ? "Running for" : "Failed"}</th>{kind === "failed" && <th className="px-4 py-2">Error</th>}</tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {jobs.map((j) => (
            <tr key={j.id + j.queue} className="align-top">
              <td className="px-6 py-2 font-mono text-xs">{j.method || j.id}</td>
              <td className="px-4 py-2 text-xs">{j.site || "—"}</td>
              <td className="px-4 py-2 text-xs text-slate-500">{j.queue.split(":").pop()}</td>
              <td className="px-4 py-2 text-xs">{kind === "long" ? `${Math.round((j.running_seconds ?? 0) / 60)} min` : ago(j.ended_at)}</td>
              {kind === "failed" && <td className="px-4 py-2 font-mono text-xs text-red-700">{j.error}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Full bench detail: workers, queues, failed and long-running jobs. */
export function BenchDetail({ bench }: { bench: FrappeBenchInfo }) {
  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <Card className="overflow-hidden">
        <CardHeader title="Workers" description={`${bench.workers.length} RQ workers · probed ${ago(bench.collected_at)}`} />
        <ul className="divide-y divide-slate-50 text-sm">
          {bench.workers.map((w) => (
            <li key={w.name} className="flex flex-wrap items-center gap-3 px-6 py-2">
              <Badge tone={w.state === "busy" ? "brand" : w.state === "idle" ? "green" : "amber"}>{w.state}</Badge>
              <span className="font-mono text-xs">{w.name}</span>
              <span className="text-xs text-slate-500">{w.queues.join(", ")}</span>
              {w.current_job && <span className="ml-auto font-mono text-xs text-slate-600">{w.current_job}</span>}
            </li>
          ))}
          {!bench.workers.length && <li className="px-6 py-4 text-sm text-red-600">No workers are running.</li>}
        </ul>
      </Card>
      <Card className="overflow-hidden">
        <CardHeader title="Queues" description="Backlog, running and failed per RQ queue" />
        <table className="min-w-full text-sm">
          <thead className="bg-slate-50 text-left text-xs text-slate-500 uppercase">
            <tr><th className="px-6 py-2">Queue</th><th className="px-4 py-2 text-right">Waiting</th><th className="px-4 py-2 text-right">Running</th><th className="px-4 py-2 text-right">Failed</th></tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {bench.queues.map((q) => (
              <tr key={q.name}>
                <td className="px-6 py-2 font-mono text-xs">{q.name.split(":").pop()}</td>
                <td className={cx("px-4 py-2 text-right tabular-nums", q.queued > 100 && "font-semibold text-amber-700")}>{q.queued}</td>
                <td className="px-4 py-2 text-right tabular-nums">{q.running}</td>
                <td className={cx("px-4 py-2 text-right tabular-nums", q.failed > 0 && "text-red-600")}>{q.failed}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      <Card className="overflow-hidden lg:col-span-2">
        <CardHeader title="Long-running jobs" description="Running for more than 10 minutes" />
        <JobTable jobs={bench.long_running} kind="long" />
      </Card>
      <Card className="overflow-hidden lg:col-span-2">
        <CardHeader title="Failed background jobs" description="Latest entries in the RQ failed registry" />
        <JobTable jobs={bench.failed_jobs} kind="failed" />
      </Card>
    </div>
  );
}

/** Full site detail: checks, apps and versions, scheduler, recent errors. */
export function SiteDetail({ site, children }: { site: FrappeSiteInfo; children?: React.ReactNode }) {
  const errs = site.error_log.latest ?? [];
  const jf = site.scheduled_job_failures.latest ?? [];
  return (
    <Card className="overflow-hidden">
      <CardHeader
        title={<span className="flex items-center gap-2 font-mono">{site.site_name} <HealthBadge status={site.status} /></span>}
        description={`First seen ${formatDate(site.first_seen_at)}${site.collected_at ? ` · probed ${ago(site.collected_at)}` : ""}`}
      />
      <CheckList checks={site.checks} />
      <div className="grid gap-6 border-t border-slate-100 p-6 lg:grid-cols-2">
        <div>
          <div className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">Installed apps</div>
          <div className="flex flex-wrap gap-1.5">
            {site.apps.map((a) => (
              <Badge key={a.app} tone={a.app === "frappe" || a.app === "erpnext" ? "brand" : "slate"}>
                {a.app} <span className="font-mono opacity-70">{a.version}</span>
              </Badge>
            ))}
          </div>
          <div className="mt-4 mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">Scheduler</div>
          <p className="text-sm text-slate-600">
            {site.scheduler.disabled || site.scheduler.inactive ? "Disabled" : "Enabled"}
            {site.scheduler.maintenance_mode && " · maintenance mode"}
            {site.scheduler.last_run_at && ` · last job ${ago(site.scheduler.last_run_at)}`}
          </p>
        </div>
        <div className="space-y-4">
          <div>
            <div className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">
              Recent application errors ({site.error_log.last_hour ?? 0} last hour, {site.error_log.last_day ?? 0} last day)
            </div>
            {errs.length ? (
              <ul className="space-y-1.5 text-xs">
                {errs.map((e) => (
                  <li key={e.name}><span className="text-slate-500">{ago(e.at)} · {e.method}</span><div className="font-mono text-red-700">{e.error}</div></li>
                ))}
              </ul>
            ) : <p className="text-sm text-slate-500">None.</p>}
          </div>
          {jf.length > 0 && (
            <div>
              <div className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">Failed scheduled jobs (last day)</div>
              <ul className="space-y-1.5 text-xs">
                {jf.map((f) => <li key={f.job + f.at}><span className="font-mono">{f.job}</span> <span className="text-slate-500">{ago(f.at)}</span><div className="font-mono text-red-700">{f.error}</div></li>)}
              </ul>
            </div>
          )}
        </div>
      </div>
      {children}
    </Card>
  );
}
