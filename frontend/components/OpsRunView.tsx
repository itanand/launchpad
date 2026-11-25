"use client";

import { ArrowLeft, ArrowRightLeft, ChevronDown, Clock, Download, RefreshCw, TriangleAlert, User, Wrench } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { CheckIcon, RunStatusBadge, duration, isActive } from "@/components/runs";
import { Alert, Badge, Card, CardHeader, cx, formatDate } from "@/components/ui";
import { runsApi } from "@/lib/api";
import type { Check, Run } from "@/lib/types";

const TITLE: Record<string, string> = {
  migration_check: "Migration compatibility check",
  migration: "Site migration",
  migration_rollback: "Migration rollback",
  day2_plan: "Change plan",
  day2: "Change",
};

type Issue = { code: string; text: string };

function IssueList({ title, tone, items }: { title: string; tone: "error" | "warning" | "info"; items: Issue[] }) {
  if (!items.length) return null;
  return (
    <Alert tone={tone} title={title} className="mb-4">
      <ul className="list-disc space-y-0.5 pl-5">{items.map((i, n) => <li key={`${i.code}-${n}`}>{i.text}</li>)}</ul>
    </Alert>
  );
}

/** Steps, live masked logs and checks of a migration or day-2 run. Polls while the run is active. */
export function OpsRunView({ initial, children }: { initial: Run; children?: (run: Run) => React.ReactNode }) {
  const [run, setRun] = useState<Run>(initial);
  const [openStep, setOpenStep] = useState<number | null>(null);

  useEffect(() => {
    if (!isActive(run.status) && run.status !== "approved") return;
    const t = setInterval(() => runsApi.get(run.id).then(setRun).catch(() => undefined), 3000);
    return () => clearInterval(t);
  }, [run.id, run.status]);

  useEffect(() => {
    const running = run.steps.find((s) => s.status === "running" || s.status === "failed");
    if (running) setOpenStep(running.position);
  }, [run.steps]);

  const result = (run.result ?? {}) as Record<string, unknown>;
  const params = (run.params ?? {}) as Record<string, unknown>;
  const checks = (((result.servers as { checks: Check[] }[] | undefined) ?? [])[0]?.checks ?? []) as Check[];
  const migrationId = params.migration_id as string | undefined;
  const isMigration = run.kind.startsWith("migration");

  return (
    <>
      <Link href={migrationId ? `/migrations/${migrationId}` : `/deployments/${run.deployment_id}`}
        className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> {migrationId ? "Migration" : run.site_name}
      </Link>
      <div className="mb-8 flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2 text-sm font-medium text-brand-600">
            {isMigration ? <ArrowRightLeft className="size-4" /> : <Wrench className="size-4" />} {TITLE[run.kind] ?? run.kind}
            {params.final === true && <Badge tone="violet">final</Badge>}
            {typeof params.op === "string" && <Badge>{String(params.op).replace("_", " ")}</Badge>}
          </div>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight">{run.site_name}</h1>
          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-slate-500">
            <RunStatusBadge status={run.status} />
            {run.requested_by_name && <span className="inline-flex items-center gap-1"><User className="size-3.5" /> {run.requested_by_name}</span>}
            {run.approved_by_name && <span>approved by {run.approved_by_name} {run.approved_at && formatDate(run.approved_at)}</span>}
            <span className="inline-flex items-center gap-1"><Clock className="size-3.5" /> {formatDate(run.created_at)}{run.started_at && <> · {duration(run.started_at, run.finished_at)}</>}</span>
          </div>
        </div>
        {!isActive(run.status) && run.steps.some((s) => s.log) && (
          <a href={runsApi.logUrl(run.id)} className="inline-flex h-10 items-center gap-2 rounded-lg px-4 text-sm font-medium text-slate-600 hover:bg-slate-100"><Download className="size-4" /> Log</a>
        )}
      </div>

      {run.status === "failed" && run.error_summary && <Alert tone="error" title="Stopped" className="mb-6">{run.error_summary}</Alert>}
      {run.status === "approved" && <Alert tone="info" title="Approved, waiting to start" className="mb-6">The run starts when a worker picks it up{params.window_start ? `, inside the maintenance window from ${formatDate(String(params.window_start))}` : ""}.</Alert>}

      {run.kind === "migration_check" && run.status === "succeeded" && (
        <>
          <IssueList title="Blockers" tone="error" items={(result.blockers as Issue[]) ?? []} />
          <IssueList title="Warnings" tone="warning" items={(result.warnings as Issue[]) ?? []} />
          <IssueList title="Notes" tone="info" items={(result.notes as Issue[]) ?? []} />
          {!((result.blockers as Issue[]) ?? []).length && migrationId && (
            <Alert tone="success" title="Compatible" className="mb-6">
              Approve this check on the <Link className="underline" href={`/migrations/${migrationId}`}>migration page</Link> to run the migration.
            </Alert>
          )}
        </>
      )}

      {children?.(run)}

      {checks.length > 0 && (
        <Card className="mb-6 overflow-hidden">
          <CardHeader title={isMigration ? "Post-migration checks" : "Checks"} />
          <ul className="divide-y divide-slate-100">
            {checks.map((c) => (
              <li key={c.id} className="flex items-start gap-3 px-6 py-3">
                <CheckIcon status={c.status} className="mt-0.5" />
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium">{c.label}</div>
                  <div className="text-sm text-slate-500">{c.detail}</div>
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}
      {typeof result.verify_run_id === "string" && (
        <Alert tone="info" className="mb-6">Site, HTTPS and login are checked by the <Link className="underline" href={`/runs/${result.verify_run_id}`}>verification run</Link>.</Alert>
      )}

      <Card className="overflow-hidden">
        <CardHeader title="Steps" description="Secrets are masked before logs are stored." />
        <ul className="divide-y divide-slate-100">
          {run.steps.map((st) => (
            <li key={st.position}>
              <button onClick={() => setOpenStep(openStep === st.position ? null : st.position)} className="flex w-full items-center gap-3 px-6 py-3 text-left">
                <CheckIcon status={st.status === "succeeded" ? "pass" : st.status === "failed" ? "fail" : st.status === "skipped" ? "skip" : "pending"} />
                <span className="flex-1 text-sm font-medium">{st.name}</span>
                {st.status === "running" && <RefreshCw className="size-4 animate-spin text-brand-500" />}
                {st.error_message && <TriangleAlert className="size-4 text-red-500" />}
                <ChevronDown className={cx("size-4 text-slate-400 transition", openStep === st.position && "rotate-180")} />
              </button>
              {openStep === st.position && (
                <div className="px-6 pb-4">
                  {st.error_message && <Alert tone="error" className="mb-2">{st.error_message}</Alert>}
                  <pre className="max-h-96 overflow-auto rounded-lg bg-slate-950 p-4 font-mono text-xs leading-relaxed text-slate-300">{st.log || "(no output)"}</pre>
                </div>
              )}
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}
