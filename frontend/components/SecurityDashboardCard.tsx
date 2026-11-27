"use client";

import { ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { ScoreBadge } from "@/components/Security";
import { Badge, Card, CardHeader } from "@/components/ui";
import { securityApi } from "@/lib/api";
import type { SecurityOverviewRow } from "@/lib/types";

/** Dashboard: the five weakest sites by security score, with live updates waiting and certificate days. */
export function SecurityDashboardCard() {
  const [rows, setRows] = useState<SecurityOverviewRow[] | null>(null);
  useEffect(() => {
    securityApi.overview().then(setRows).catch(() => setRows([]));
  }, []);
  if (!rows || rows.length === 0) return null;
  const worst = rows.slice(0, 5);
  const updates = rows.reduce((n, r) => n + (r.live?.security_updates ?? 0), 0);
  const critical = rows.reduce((n, r) => n + (r.last_scan?.failed_by_severity?.critical ?? 0), 0);
  return (
    <Card className="mt-6 overflow-hidden">
      <CardHeader
        title="Security"
        description={`${critical} critical finding(s) in the last scans · ${updates} security update(s) waiting`}
        action={<Link href="/shield/servers" className="text-sm font-medium text-brand-600 hover:text-brand-700">View all</Link>}
      />
      <ul className="divide-y divide-slate-100">
        {worst.map((r) => (
          <li key={r.deployment_id}>
            <Link href={r.last_scan ? `/runs/${r.last_scan.run_id}` : `/deployments/${r.deployment_id}`} className="flex items-center gap-3 px-6 py-3 hover:bg-slate-50">
              <ScoreBadge score={r.last_scan?.score} grade={r.last_scan?.grade} size="sm" />
              <div className="min-w-0 flex-1">
                <div className="truncate font-mono text-sm font-medium">{r.site_name}</div>
                <div className="text-xs text-slate-500">{r.client_name}</div>
              </div>
              {r.live?.security_updates > 0 && <Badge tone="amber">{r.live.security_updates} updates</Badge>}
              {r.live?.cert_days_left !== null && r.live?.cert_days_left !== undefined && r.live.cert_days_left <= 14 && (
                <Badge tone="red">cert {Math.round(r.live.cert_days_left)} d</Badge>
              )}
              {!r.last_scan && <span className="inline-flex items-center gap-1 text-xs text-slate-400"><ShieldCheck className="size-3.5" /> not scanned</span>}
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}
