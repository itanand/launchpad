"use client";

import { ArrowRight, BadgeCheck, FileText, GitBranch, Rocket } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { RunStatusBadge, duration, isActive } from "@/components/runs";
import { Alert, Button, Card, LinkButton, formatDate } from "@/components/ui";
import { ApiError, runsApi } from "@/lib/api";
import type { DeploymentStatus, RunSummary } from "@/lib/types";

const PLANNABLE: DeploymentStatus[] = ["preflight_passed", "planned", "succeeded", "failed"];

function RunRow({ run, label }: { run: RunSummary; label: string }) {
  return (
    <Link href={`/runs/${run.id}`} className="flex items-center gap-3 rounded-xl bg-slate-50 px-4 py-3 text-sm ring-1 ring-slate-200 transition hover:ring-brand-300">
      <span className="w-14 text-xs font-medium tracking-wide text-slate-500 uppercase">{label}</span>
      <RunStatusBadge status={run.status} />
      <span className="truncate text-slate-600">
        {formatDate(run.created_at)}
        {run.finished_at && <> · {duration(run.started_at, run.finished_at)}</>}
      </span>
      {run.summary && run.kind === "verify" && (
        <span className="ml-auto shrink-0 text-xs text-slate-500">
          {run.summary.fail ? `${run.summary.fail} failed` : run.summary.warn ? `${run.summary.warn} warnings` : "all checks pass"}
        </span>
      )}
      {run.summary && typeof run.summary.changed === "number" && (
        <span className="ml-auto shrink-0 text-xs text-slate-500">
          {run.summary.noop ? "no changes" : `${run.summary.changed} change${run.summary.changed === 1 ? "" : "s"}`}
        </span>
      )}
      <ArrowRight className="size-4 shrink-0 text-slate-300" />
    </Link>
  );
}

export function InstallCard({ deploymentId, status, tier }: { deploymentId: string; status: DeploymentStatus; tier: number }) {
  const router = useRouter();
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    runsApi.forDeployment(deploymentId).then(setRuns).catch(() => setRuns([]));
  }, [deploymentId]);

  const plan = runs?.find((r) => r.kind === "plan");
  const exec = runs?.find((r) => r.kind === "execute");
  const ver = runs?.find((r) => r.kind === "verify");
  const installed = runs?.some((r) => r.kind === "execute" && r.status === "succeeded");
  const [verifying, setVerifying] = useState(false);
  const busyRun = runs?.find((r) => r.kind !== "preflight" && isActive(r.status));
  const awaitingApproval = plan && plan.status === "succeeded" && !runs?.some((r) => r.plan_run_id === plan.id);
  const canPlan = PLANNABLE.includes(status) && !busyRun && tier === 1;

  async function startVerify() {
    setVerifying(true);
    setError(null);
    try {
      const run = await runsApi.startVerify(deploymentId);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start verification");
      setVerifying(false);
    }
  }

  async function startPlan() {
    setBusy(true);
    setError(null);
    try {
      const run = await runsApi.startPlan(deploymentId);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start the plan");
      setBusy(false);
    }
  }

  return (
    <Card className="overflow-hidden">
      <div className="flex items-start gap-4 p-6">
        <div className="grid size-11 shrink-0 place-items-center rounded-xl bg-gradient-to-br from-emerald-500 to-teal-600 text-white shadow-lg shadow-emerald-600/20">
          <Rocket className="size-5" />
        </div>
        <div className="min-w-0 flex-1">
          <h3 className="font-semibold">Install</h3>
          <p className="mt-0.5 text-sm text-slate-500">
            Plan shows exactly what will change (a dry run). Nothing is installed until someone approves the plan.
          </p>
        </div>
      </div>
      {(plan || exec) && (
        <div className="space-y-2 px-6 pb-4">
          {plan && <RunRow run={plan} label="Plan" />}
          {exec && <RunRow run={exec} label="Install" />}
          {ver && <RunRow run={ver} label="Verify" />}
        </div>
      )}
      <div className="space-y-3 border-t border-slate-100 bg-slate-50/50 px-6 py-4">
        {error && <Alert tone="error">{error}</Alert>}
        {tier !== 1 && <Alert tone="info">Tier {tier} installs arrive in Phase 6.</Alert>}
        {!PLANNABLE.includes(status) && tier === 1 && <Alert tone="info">Run preflight first. A plan needs a passed preflight.</Alert>}
        {awaitingApproval && (
          <Link
            href={`/runs/${plan!.id}`}
            className="flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-2.5 text-sm font-medium text-white shadow-sm hover:bg-emerald-700"
          >
            Review plan &amp; approve <ArrowRight className="size-4" />
          </Link>
        )}
        <Button variant={awaitingApproval ? "secondary" : "primary"} onClick={startPlan} loading={busy} disabled={!canPlan} className="w-full">
          <GitBranch className="size-4" /> {plan ? "Create a new plan" : "Create plan"}
        </Button>
        {installed && (
          <div className="grid grid-cols-2 gap-2">
            <Button variant="secondary" onClick={startVerify} loading={verifying} disabled={!!ver && isActive(ver.status)}>
              <BadgeCheck className="size-4" /> Verify
            </Button>
            <LinkButton href={`/reports/${deploymentId}`} variant="secondary">
              <FileText className="size-4" /> Report
            </LinkButton>
          </div>
        )}
      </div>
    </Card>
  );
}
