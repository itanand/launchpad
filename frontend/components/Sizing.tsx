"use client";

import { Database, Globe, Layers, Server as ServerIcon, Sparkles, TriangleAlert } from "lucide-react";

import { Badge, Card, cx } from "@/components/ui";
import type { Recommendation, SizedServer, Tier } from "@/lib/types";

const ROLE_LABEL: Record<SizedServer["role"], { label: string; icon: React.ComponentType<{ className?: string }> }> = {
  all: { label: "Single server (web + app + db)", icon: ServerIcon },
  web: { label: "Web / proxy", icon: Globe },
  app: { label: "App server", icon: Layers },
  db: { label: "Database", icon: Database },
};

export function ServerLine({ s }: { s: SizedServer }) {
  const R = ROLE_LABEL[s.role];
  return (
    <div className="flex items-center gap-3 text-sm">
      <R.icon className="size-4 shrink-0 text-slate-400" />
      <span className="flex-1 text-slate-700">
        {s.count > 1 && <strong>{s.count} × </strong>}
        {R.label}
      </span>
      <span className="font-mono text-xs text-slate-600 tabular-nums">
        {s.vcpu} vCPU · {s.ram_gb} GB · {s.disk_gb} GB
      </span>
    </div>
  );
}

export function TierCards({
  rec,
  action,
}: {
  rec: Recommendation;
  action?: (tier: Tier) => React.ReactNode;
}) {
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      {([1, 2, 3] as Tier[]).map((t) => {
        const lay = rec.tiers[String(t) as "1" | "2" | "3"];
        const best = rec.recommended_tier === t;
        return (
          <Card key={t} className={cx("flex flex-col overflow-hidden", best && "ring-2 ring-brand-500")}>
            <div className={cx("flex items-center justify-between px-5 py-3", best ? "bg-brand-600 text-white" : "bg-slate-50")}>
              <span className="font-semibold">Tier {t}</span>
              {best ? <Badge tone="brand" className="bg-white">Recommended</Badge> : <span className="text-xs text-slate-500">{lay.server_count} servers</span>}
            </div>
            <div className="flex-1 space-y-2 p-5">
              {lay.servers.map((s, i) => (
                <ServerLine key={i} s={s} />
              ))}
              <div className="mt-3 border-t border-slate-100 pt-3 text-xs text-slate-500">
                Total {lay.totals.vcpu} vCPU · {lay.totals.ram_gb} GB RAM · {lay.totals.disk_gb} GB disk
              </div>
              {lay.notes?.map((n) => (
                <p key={n} className="text-xs text-slate-500">{n}</p>
              ))}
            </div>
            {action && <div className="border-t border-slate-100 bg-slate-50/50 p-4">{action(t)}</div>}
          </Card>
        );
      })}
    </div>
  );
}

export function Reasons({ rec }: { rec: Recommendation }) {
  return (
    <div className="space-y-3">
      <div className="flex gap-3 rounded-xl bg-brand-50 p-4 text-sm text-brand-900 ring-1 ring-brand-200">
        <Sparkles className="mt-0.5 size-4 shrink-0" />
        <div>
          <div className="font-semibold">Tier {rec.recommended_tier}: {rec.reason}</div>
          <ul className="mt-2 list-disc space-y-0.5 pl-4 text-brand-800">
            {rec.reasons.slice(0, -1).map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
          <div className="mt-2 text-xs">Apps: frappe, {rec.apps.join(", ")}</div>
        </div>
      </div>
      {rec.warnings.map((w) => (
        <div key={w} className="flex gap-2 rounded-xl bg-amber-50 px-4 py-3 text-sm text-amber-900 ring-1 ring-amber-200">
          <TriangleAlert className="mt-0.5 size-4 shrink-0" /> {w}
        </div>
      ))}
    </div>
  );
}
