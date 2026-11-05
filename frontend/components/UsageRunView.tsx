"use client";

import { Activity, ArrowLeft } from "lucide-react";
import Link from "next/link";

import { RunStatusBadge, duration, isActive } from "@/components/runs";
import { Alert, Card, CardHeader, LinkButton, formatDate } from "@/components/ui";
import type { Run, ServerUsage } from "@/lib/types";

export function UsageRunView({ run }: { run: Run }) {
  const result = run.result as unknown as { servers?: { hostname: string; usage: ServerUsage | null; error?: string }[] } | null;
  return (
    <>
      <Link href={`/deployments/${run.deployment_id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> {run.site_name}
      </Link>
      <div className="mb-6">
        <div className="flex items-center gap-2 text-sm font-medium text-brand-600"><Activity className="size-4" /> Usage collection · read-only</div>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight">{run.site_name}</h1>
        <div className="mt-2 flex items-center gap-3 text-sm text-slate-500">
          <RunStatusBadge status={run.status} /> {formatDate(run.created_at)} {run.started_at && `· ${duration(run.started_at, run.finished_at)}`}
        </div>
      </div>
      {isActive(run.status) && <Alert tone="info">Reading sysstat history and node_exporter on each server…</Alert>}
      {run.error_summary && <Alert tone="error" className="mb-6">{run.error_summary}</Alert>}
      {result?.servers && (
        <Card className="mb-6 overflow-hidden">
          <CardHeader title="Measured usage" description="Last 14 days of 10-minute samples" action={<LinkButton size="sm" href="/optimization">Optimization</LinkButton>} />
          <table className="min-w-full text-sm">
            <thead>
              <tr className="bg-slate-50 text-left text-xs text-slate-500 uppercase">
                <th className="px-6 py-2">Server</th><th className="px-6 py-2">Window</th><th className="px-6 py-2">CPU avg / p95</th>
                <th className="px-6 py-2">Memory avg / p95</th><th className="px-6 py-2">Network avg</th><th className="px-6 py-2">Disk used</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {result.servers.map((s) => (
                <tr key={s.hostname}>
                  <td className="px-6 py-2 font-mono">{s.hostname}</td>
                  {s.usage ? (
                    <>
                      <td className="px-6 py-2">{s.usage.window_days ?? "—"} days ({s.usage.source})</td>
                      <td className="px-6 py-2 tabular-nums">{s.usage.cpu.avg ?? "—"}% / {s.usage.cpu.p95 ?? "—"}%</td>
                      <td className="px-6 py-2 tabular-nums">{s.usage.mem.avg ?? "—"}% / {s.usage.mem.p95 ?? "—"}%</td>
                      <td className="px-6 py-2 tabular-nums">{s.usage.net_kbps.avg ?? "—"} KB/s</td>
                      <td className="px-6 py-2 tabular-nums">{s.usage.disk_used_gb ?? "—"} / {s.usage.disk_size_gb ?? "—"} GB</td>
                    </>
                  ) : (
                    <td colSpan={5} className="px-6 py-2 text-red-600">{s.error}</td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </>
  );
}
