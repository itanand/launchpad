"use client";

import { ArrowRight, Loader2, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { EnvBadge, TierBadge } from "@/components/brand";
import { ScoreBadge } from "@/components/Security";
import { ShieldTabs } from "@/components/Shield";
import { Alert, Badge, Button, Card, EmptyState, LinkButton, PageHeader, Spinner, formatDate } from "@/components/ui";
import { ApiError, securityApi } from "@/lib/api";
import type { SecurityOverviewRow } from "@/lib/types";

export default function ShieldServersPage() {
  const router = useRouter();
  const [rows, setRows] = useState<SecurityOverviewRow[] | null>(null);
  const [starting, setStarting] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    securityApi.overview().then(setRows).catch(() => setRows([]));
  }, []);

  async function scan(id: string) {
    setStarting(id);
    setError(null);
    try {
      const run = await securityApi.startScan(id);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start the scan");
      setStarting(null);
    }
  }

  const scanned = (rows ?? []).filter((r) => r.last_scan);
  const critical = scanned.reduce((n, r) => n + (r.last_scan?.failed_by_severity?.critical ?? 0), 0);
  const avg = scanned.length ? Math.round(scanned.reduce((n, r) => n + (r.last_scan?.score ?? 0), 0) / scanned.length) : null;

  return (
    <>
      <PageHeader
        title="Shield"
        description="Read-only scans of servers and sites: SSH, firewall, open ports, updates, accounts, Frappe settings, known vulnerabilities and HTTPS. Fixes and patches open from each deployment. Worst first."
      />
      <ShieldTabs />
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}
      {!rows ? (
        <Spinner />
      ) : rows.length === 0 ? (
        <Card>
          <EmptyState icon={ShieldCheck} title="Nothing to scan yet" description="Add a deployment or register an existing setup first."
            action={<LinkButton href="/deployments">Go to deployments</LinkButton>} />
        </Card>
      ) : (
        <>
          <div className="mb-6 grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat n={rows.length} label="Deployments" />
            <Stat n={scanned.length} label="Scanned" />
            <Stat n={avg ?? "–"} label="Average score" />
            <Stat n={critical} label="Critical findings" tone={critical ? "text-red-600" : "text-emerald-600"} />
          </div>
          <Card className="overflow-hidden">
            <ul className="divide-y divide-slate-100">
              {rows.map((r) => (
                <li key={r.deployment_id} className="flex flex-wrap items-center gap-4 px-6 py-4">
                  <ScoreBadge score={r.last_scan?.score} grade={r.last_scan?.grade} size="sm" />
                  <div className="min-w-0 flex-1">
                    <Link href={`/deployments/${r.deployment_id}`} className="font-mono font-medium hover:text-brand-600">{r.site_name}</Link>
                    <div className="mt-0.5 flex flex-wrap items-center gap-2 text-sm text-slate-500">
                      <span>{r.client_name}</span>
                      <TierBadge tier={r.tier} />
                      {r.production && <EnvBadge env="production" />}
                      {r.kind === "existing" && <Badge tone="violet">Existing setup</Badge>}
                      <span>{r.servers} server{r.servers === 1 ? "" : "s"}</span>
                      {r.live?.security_updates > 0 && <Badge tone="amber">{r.live.security_updates} security updates waiting</Badge>}
                      {r.live?.reboot_required > 0 && <Badge tone="amber">reboot pending</Badge>}
                      {r.live?.cert_days_left !== null && r.live?.cert_days_left !== undefined && r.live.cert_days_left <= 14 && (
                        <Badge tone="red">certificate: {Math.round(r.live.cert_days_left)} days</Badge>
                      )}
                    </div>
                  </div>
                  {r.last_scan ? (
                    <Link href={`/runs/${r.last_scan.run_id}`} className="flex items-center gap-3 text-sm hover:text-brand-600">
                      <span className="flex gap-2 text-xs">
                        {r.last_scan.failed_by_severity?.critical > 0 && <Badge tone="red">{r.last_scan.failed_by_severity.critical} critical</Badge>}
                        {r.last_scan.failed_by_severity?.high > 0 && <Badge tone="amber">{r.last_scan.failed_by_severity.high} high</Badge>}
                        <span className="text-red-600">{r.last_scan.fail} fail</span>
                        <span className="text-amber-600">{r.last_scan.warn} warn</span>
                      </span>
                      {r.last_scan.finished_at && <span className="text-slate-500">{formatDate(r.last_scan.finished_at)}</span>}
                      <ArrowRight className="size-4 text-slate-300" />
                    </Link>
                  ) : (
                    <span className="text-sm text-slate-400">Never scanned</span>
                  )}
                  <Button variant="secondary" onClick={() => scan(r.deployment_id)} loading={starting === r.deployment_id} disabled={r.running}>
                    {r.running ? <><Loader2 className="size-4 animate-spin" /> Scanning</> : <><ShieldCheck className="size-4" /> Scan</>}
                  </Button>
                </li>
              ))}
            </ul>
          </Card>
        </>
      )}
    </>
  );
}

function Stat({ n, label, tone = "text-slate-900" }: { n: number | string; label: string; tone?: string }) {
  return (
    <Card className="px-5 py-4">
      <div className={`text-2xl font-semibold tabular-nums ${tone}`}>{n}</div>
      <div className="text-xs font-medium text-slate-500">{label}</div>
    </Card>
  );
}
