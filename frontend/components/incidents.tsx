"use client";

import { AlertOctagon, TriangleAlert } from "lucide-react";
import Link from "next/link";

import { ago } from "@/components/monitoring";
import { Badge } from "@/components/ui";
import type { Incident, IncidentStatus, Severity } from "@/lib/types";

export function SeverityBadge({ severity }: { severity: Severity }) {
  return severity === "critical" ? (
    <Badge tone="red"><AlertOctagon className="size-3" /> Critical</Badge>
  ) : (
    <Badge tone="amber"><TriangleAlert className="size-3" /> Warning</Badge>
  );
}

const STATUS: Record<IncidentStatus, { label: string; tone: "red" | "sky" | "green" }> = {
  open: { label: "Open", tone: "red" },
  acknowledged: { label: "Acknowledged", tone: "sky" },
  resolved: { label: "Resolved", tone: "green" },
};

export function IncidentStatusBadge({ status }: { status: IncidentStatus }) {
  return <Badge tone={STATUS[status].tone} dot>{STATUS[status].label}</Badge>;
}

export function duration(from: string, to?: string | null) {
  const s = Math.max(0, Math.round(((to ? new Date(to).getTime() : Date.now()) - new Date(from).getTime()) / 1000));
  if (s < 90) return `${s}s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 172800) return `${(s / 3600).toFixed(1)} h`;
  return `${Math.round(s / 86400)} days`;
}

export function IncidentTable({ incidents, showClient = true }: { incidents: Incident[]; showClient?: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className="min-w-full text-sm">
        <thead>
          <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
            <th className="px-6 py-2">Incident</th>
            <th className="px-4 py-2">Severity</th>
            <th className="px-4 py-2">Status</th>
            <th className="px-4 py-2">Opened</th>
            <th className="px-4 py-2">Duration</th>
            <th className="px-4 py-2 text-right">Seen</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {incidents.map((i) => (
            <tr key={i.id} className="align-top hover:bg-slate-50/60">
              <td className="px-6 py-3">
                <Link href={`/incidents/${i.id}`} className="font-medium text-slate-900 hover:underline">{i.title}</Link>
                <div className="text-xs text-slate-500">
                  {i.rule_label}{showClient && i.client_name ? ` · ${i.client_name}` : ""}{i.site_name ? ` · ${i.site_name}` : ""}
                </div>
              </td>
              <td className="px-4 py-3"><SeverityBadge severity={i.severity} /></td>
              <td className="px-4 py-3">
                <IncidentStatusBadge status={i.status} />
                {i.reopen_count > 0 && <div className="mt-1 text-[11px] text-slate-500">reopened ×{i.reopen_count}</div>}
              </td>
              <td className="px-4 py-3 text-xs text-slate-600">{ago(i.opened_at)}</td>
              <td className="px-4 py-3 text-xs text-slate-600">{duration(i.opened_at, i.resolved_at)}</td>
              <td className="px-4 py-3 text-right text-xs text-slate-600 tabular-nums">×{i.occurrences}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
