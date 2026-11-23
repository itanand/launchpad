"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { AppHealth, Usage } from "@/components/Hosting";
import { Card, CardHeader } from "@/components/ui";
import { hostingApi } from "@/lib/api";
import type { HostedAppSummary } from "@/lib/types";

/** Monitoring dashboard (Phase 18D): hosted apps, down ones first, with CPU and memory from the hosting servers. */
export function HostedAppsCard() {
  const [apps, setApps] = useState<HostedAppSummary[]>([]);
  useEffect(() => {
    hostingApi.overview().then(setApps).catch(() => setApps([]));
  }, []);
  const live = apps.filter((a) => a.status !== "new");
  if (!live.length) return null;
  const down = (a: HostedAppSummary) => (a.state && (!a.state.running || a.state.healthy === false) && a.status === "live" ? 0 : 1);
  const sorted = [...live].sort((a, b) => down(a) - down(b) || a.name.localeCompare(b.name));
  return (
    <Card className="overflow-hidden">
      <CardHeader title="Hosted apps" description="Container running and health check, every 5 minutes. A down app opens a critical incident."
        action={<Link href="/hosting" className="text-sm font-medium text-brand-600 hover:text-brand-700">App hosting</Link>} />
      <ul className="divide-y divide-slate-100">
        {sorted.map((a) => (
          <li key={a.id}>
            <Link href={`/hosting/apps/${a.id}`} className="flex flex-wrap items-center gap-3 px-6 py-3 hover:bg-slate-50">
              <span className="font-mono text-sm font-medium">{a.name}</span>
              <AppHealth status={a.status} state={a.state} />
              <span className="text-sm text-slate-500">{a.domains[0]}</span>
              <span className="ml-auto text-xs text-slate-400">{a.client_name}</span>
              <Usage state={a.state} />
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}
