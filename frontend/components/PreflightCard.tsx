"use client";

import { ArrowRight, Radar } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { RunStatusBadge, duration, isActive } from "@/components/runs";
import { Alert, Button, Card, formatDate } from "@/components/ui";
import { ApiError, runsApi } from "@/lib/api";
import type { RunSummary } from "@/lib/types";

const PREFLIGHT_TEXT = {
  title: "Preflight",
  description: "Read-only checks on every server: SSH, OS, sudo, resources, ports and DNS. Changes nothing.",
  verb: "preflight",
};
// An existing setup's preflight is the read-only scan (backend/app/services/existing.py).
const SCAN_TEXT = {
  title: "Scan (read-only)",
  description: "Connects over SSH and looks for the benches, sites, versions and ports already on the servers. Changes nothing.",
  verb: "scan",
};

export function PreflightCard({ deploymentId, onStatusChange, scan = false }: { deploymentId: string; onStatusChange?: () => void; scan?: boolean }) {
  const text = scan ? SCAN_TEXT : PREFLIGHT_TEXT;
  const router = useRouter();
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    runsApi.forDeployment(deploymentId).then(setRuns).catch(() => setRuns([]));
  }, [deploymentId]);

  const preflights = (runs ?? []).filter((r) => r.kind === "preflight");
  const last = preflights[0];

  // Keep polling while the latest run is in flight.
  useEffect(() => {
    if (!last || !isActive(last.status)) return;
    const t = setInterval(async () => {
      const fresh = await runsApi.forDeployment(deploymentId);
      setRuns(fresh);
      const latest = fresh.find((r) => r.kind === "preflight");
      if (latest && !isActive(latest.status)) onStatusChange?.();
    }, 2500);
    return () => clearInterval(t);
  }, [last, deploymentId, onStatusChange]);

  async function start() {
    setStarting(true);
    setError(null);
    try {
      const run = await runsApi.startPreflight(deploymentId);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : `Could not start the ${text.verb}`);
      setStarting(false);
    }
  }

  return (
    <Card className="overflow-hidden">
      <div className="flex items-start gap-4 p-6">
        <div className="grid size-11 shrink-0 place-items-center rounded-xl bg-gradient-to-br from-brand-500 to-violet-600 text-white shadow-lg shadow-brand-600/20">
          <Radar className="size-5" />
        </div>
        <div className="min-w-0 flex-1">
          <h3 className="font-semibold">{text.title}</h3>
          <p className="mt-0.5 text-sm text-slate-500">{text.description}</p>
        </div>
      </div>
      {last && (
        <Link href={`/runs/${last.id}`} className="mx-6 mb-4 flex items-center gap-3 rounded-xl bg-slate-50 px-4 py-3 text-sm ring-1 ring-slate-200 transition hover:ring-brand-300">
          <RunStatusBadge status={last.status} />
          <span className="text-slate-600">
            {formatDate(last.created_at)}
            {last.finished_at && <> · {duration(last.started_at, last.finished_at)}</>}
          </span>
          {last.summary && (
            <span className="ml-auto flex gap-2 text-xs">
              <span className="text-emerald-600">{last.summary.pass} pass</span>
              {last.summary.warn > 0 && <span className="text-amber-600">{last.summary.warn} warn</span>}
              {last.summary.fail > 0 && <span className="text-red-600">{last.summary.fail} fail</span>}
            </span>
          )}
          <ArrowRight className="size-4 text-slate-300" />
        </Link>
      )}
      <div className="border-t border-slate-100 bg-slate-50/50 px-6 py-4">
        {error && <Alert tone="error" className="mb-3">{error}</Alert>}
        <Button onClick={start} loading={starting} disabled={!!last && isActive(last.status)} className="w-full">
          <Radar className="size-4" /> {last ? `Run ${text.verb} again` : `Run ${text.verb}`}
        </Button>
        {preflights.length > 1 && <p className="mt-2 text-center text-xs text-slate-500">{preflights.length} {text.verb} runs so far</p>}
      </div>
    </Card>
  );
}
