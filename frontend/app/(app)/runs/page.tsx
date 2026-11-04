"use client";

import { PlayCircle, Radar } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { RunStatusBadge, duration } from "@/components/runs";
import { Card, EmptyState, LinkButton, PageHeader, Spinner, formatDate } from "@/components/ui";
import { runsApi } from "@/lib/api";
import type { RunSummary } from "@/lib/types";

export default function RunsPage() {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);

  useEffect(() => {
    runsApi.list().then(setRuns).catch(() => setRuns([]));
  }, []);

  return (
    <>
      <PageHeader title="Runs" description="Every preflight, plan and execution, newest first. Plan and execute arrive in Phase 4." />
      {!runs ? (
        <Spinner />
      ) : runs.length === 0 ? (
        <Card>
          <EmptyState icon={PlayCircle} title="No runs yet" description="Open a deployment and run preflight to check its servers." action={<LinkButton href="/deployments">Go to deployments</LinkButton>} />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-slate-100">
            {runs.map((r) => (
              <li key={r.id}>
                <Link href={`/runs/${r.id}`} className="flex flex-wrap items-center gap-4 px-6 py-4 hover:bg-slate-50">
                  <div className="grid size-9 place-items-center rounded-lg bg-brand-50 text-brand-600">
                    <Radar className="size-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="font-medium">
                      <span className="capitalize">{r.kind}</span> · <span className="font-mono">{r.site_name}</span>
                    </div>
                    <div className="text-sm text-slate-500">
                      {r.client_name} · {formatDate(r.created_at)}
                      {r.requested_by_name && <> · {r.requested_by_name}</>}
                      {r.finished_at && <> · {duration(r.started_at, r.finished_at)}</>}
                    </div>
                  </div>
                  {r.summary && (
                    <span className="flex gap-3 text-xs">
                      <span className="text-emerald-600">{r.summary.pass} pass</span>
                      {r.summary.warn > 0 && <span className="text-amber-600">{r.summary.warn} warn</span>}
                      {r.summary.fail > 0 && <span className="text-red-600">{r.summary.fail} fail</span>}
                    </span>
                  )}
                  <RunStatusBadge status={r.status} />
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}
