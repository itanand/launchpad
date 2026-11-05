"use client";

import { Badge, type BadgeTone } from "@/components/ui";
import type { AgentState, MetricPoint } from "@/lib/types";

const STATE: Record<AgentState, { label: string; tone: BadgeTone }> = {
  online: { label: "Online", tone: "green" },
  stale: { label: "Late", tone: "amber" },
  offline: { label: "Offline", tone: "red" },
  never: { label: "Waiting for first report", tone: "slate" },
  revoked: { label: "Revoked", tone: "slate" },
  unregistered: { label: "No agent", tone: "slate" },
};

export function AgentStateBadge({ state }: { state: AgentState }) {
  const s = STATE[state];
  return <Badge tone={s.tone} dot>{s.label}</Badge>;
}

export function pct(v: number | null | undefined) {
  return v === null || v === undefined ? "—" : `${v.toFixed(v < 10 ? 1 : 0)}%`;
}

export function rate(bps: number | null | undefined) {
  if (bps === null || bps === undefined) return "—";
  if (bps >= 1024 * 1024) return `${(bps / 1024 / 1024).toFixed(1)} MB/s`;
  if (bps >= 1024) return `${(bps / 1024).toFixed(1)} KB/s`;
  return `${bps.toFixed(0)} B/s`;
}

export function ago(iso: string | null | undefined) {
  if (!iso) return "never";
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 90) return `${s}s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 172800) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

export function ServiceChips({ services }: { services: MetricPoint["services"] | undefined }) {
  const entries = Object.entries(services ?? {});
  if (!entries.length) return <span className="text-xs text-slate-400">—</span>;
  return (
    <span className="flex flex-wrap gap-1">
      {entries.map(([name, st]) => (
        <Badge key={name} tone={st?.up ? "green" : "red"}>{name}</Badge>
      ))}
    </span>
  );
}
