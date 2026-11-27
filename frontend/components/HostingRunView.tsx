"use client";

import { ArrowLeft, Check, ChevronDown, ChevronRight, Clock, Rocket, ShieldCheck, User, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { CheckIcon, RunStatusBadge, duration } from "@/components/runs";
import { Counts } from "@/components/Shield";
import { Alert, Badge, Button, Card, CardHeader, cx, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, hostingApi, runsApi } from "@/lib/api";
import type { HostedApp, Run } from "@/lib/types";

const ACTION_LABEL: Record<string, string> = {
  deploy: "Deploy", rollback: "Rollback", restart: "Restart", stop: "Stop", start: "Start", logs: "Logs",
  remove: "Remove", addons: "Add-ons", dast: "Passive DAST scan",
};
const CHECK_LABEL: Record<string, string> = { code: "Code checks", image: "Image scan and SBOM", dast: "Passive DAST (ZAP)" };

const live = (s: Run["status"]) => s === "pending" || s === "approved" || s === "running";

/** App deploy / rollback / action run: steps with masked logs, approval for production, the log lines for "logs". */
export function HostingRunView({ initial }: { initial: Run }) {
  const user = useUser();
  const [run, setRun] = useState<Run>(initial);
  const [app, setApp] = useState<HostedApp | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const params = (run.params ?? {}) as { app_id?: string; action?: string; trigger?: string; branch?: string };
  const action = params.action ?? "deploy";

  useEffect(() => {
    if (params.app_id) hostingApi.app(params.app_id).then(setApp).catch(() => setApp(null));
  }, [params.app_id, run.status]);

  useEffect(() => {
    if (!live(run.status)) return;
    const t = setInterval(() => runsApi.get(run.id).then(setRun).catch(() => undefined), 2000);
    return () => clearInterval(t);
  }, [run.id, run.status]);

  useEffect(() => {
    const running = run.steps.find((s) => s.status === "running" || s.status === "failed");
    if (running) setOpen(running.position);
  }, [run.steps]);

  async function decide(approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      setRun(approve ? await hostingApi.approve(run.id) : await hostingApi.cancel(run.id));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  const result = (run.result ?? {}) as unknown as {
    lines?: string[]; release?: string; commit?: string | null; commit_status?: string;
    checks?: Record<string, { id: string; critical: number; high: number; medium: number; low: number; suppressed: number }>;
  };
  const isAdmin = user.role === "admin";

  return (
    <div className="mx-auto max-w-5xl">
      <Link href={app ? `/hosting/apps/${app.id}` : "/hosting"} className="mb-4 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800">
        <ArrowLeft className="size-4" /> {app ? app.name : "App hosting"}
      </Link>
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold tracking-tight">
          {ACTION_LABEL[action] ?? action} {app && <span className="font-mono text-slate-500">{app.name}</span>}
        </h1>
        <RunStatusBadge status={run.status} />
        {params.trigger === "webhook" && <Badge tone="sky">from webhook</Badge>}
        {app?.production && <Badge tone="red">production</Badge>}
      </div>
      <div className="mb-6 flex flex-wrap gap-x-6 gap-y-1 text-sm text-slate-500">
        {params.branch && <span>Branch <span className="font-mono">{params.branch}</span></span>}
        <span className="inline-flex items-center gap-1"><User className="size-3.5" /> {run.requested_by_name ?? (params.trigger === "webhook" ? "webhook" : "-")}</span>
        <span className="inline-flex items-center gap-1"><Clock className="size-3.5" /> {formatDate(run.created_at)}</span>
        {run.started_at && <span>took {duration(run.started_at, run.finished_at)}</span>}
        {app?.domains[0] && <a href={`https://${app.domains[0]}`} target="_blank" rel="noreferrer" className="text-brand-600 hover:underline">{app.domains[0]}</a>}
      </div>

      {run.status === "awaiting_approval" && (
        <Card className="mb-6 border-violet-200">
          <div className="flex flex-wrap items-center gap-4 px-6 py-4">
            <ShieldCheck className="size-6 text-violet-600" />
            <div className="min-w-0 flex-1">
              <div className="font-medium">Waiting for an admin to approve this production deploy</div>
              <div className="text-sm text-slate-500">
                Nothing changes until it&apos;s approved. The new release starts next to the live one and only takes traffic after its health check passes.
              </div>
            </div>
            {isAdmin ? (
              <div className="flex gap-2">
                <Button variant="secondary" onClick={() => decide(false)} loading={busy}><X className="size-4" /> Cancel</Button>
                <Button onClick={() => decide(true)} loading={busy}><Check className="size-4" /> Approve & deploy</Button>
              </div>
            ) : (
              <Button variant="secondary" onClick={() => decide(false)} loading={busy}>Cancel request</Button>
            )}
          </div>
          {error && <Alert tone="error" className="mx-6 mb-4">{error}</Alert>}
        </Card>
      )}

      {run.status === "failed" && run.error_summary && (
        <Alert tone="error" title="Failed" className="mb-6">
          {run.error_summary}
          {run.kind === "app_deploy" && app?.active_slot !== null && app?.active_slot !== undefined && (
            <div className="mt-1">The previous release is still live: traffic only switches after a successful health check.</div>
          )}
        </Alert>
      )}
      {run.status === "succeeded" && run.kind === "app_deploy" && (
        <Alert tone="success" title="Live" className="mb-6">
          Release <span className="font-mono">{result.release}</span>
          {result.commit && <> from commit <span className="font-mono">{result.commit.slice(0, 10)}</span></>} is serving traffic.
        </Alert>
      )}

      {result.checks && Object.keys(result.checks).length > 0 && (
        <Card className="mb-6 overflow-hidden">
          <CardHeader title="Shield checks" description={`Never block a deploy.${result.commit_status ? ` Commit status: ${result.commit_status}.` : ""}`} />
          <ul className="divide-y divide-slate-100">
            {Object.entries(result.checks).map(([kind, c]) => (
              <li key={kind}>
                <Link href={`/shield/code/${c.id}`} className={cx("flex flex-wrap items-center gap-3 px-6 py-3 text-sm hover:bg-slate-50", c.critical > 0 && "bg-red-50/60")}>
                  <span className="w-40 font-medium">{CHECK_LABEL[kind] ?? kind}</span>
                  <Counts s={c} />
                  <ChevronRight className="ml-auto size-4 text-slate-300" />
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card className="overflow-hidden">
        <CardHeader title="Steps" description="Output is masked: variable values, keys and passwords never appear here." />
        <ol className="divide-y divide-slate-100">
          {run.steps.map((s) => (
            <li key={s.position}>
              <button onClick={() => setOpen(open === s.position ? null : s.position)} className="flex w-full items-center gap-3 px-6 py-3 text-left hover:bg-slate-50">
                <CheckIcon status={s.status === "succeeded" ? "pass" : s.status === "failed" ? "fail" : s.status === "skipped" ? "skip" : "pending"}
                  className={cx(s.status === "running" && "animate-pulse")} />
                <span className="flex-1 text-sm font-medium">{s.name}</span>
                {s.error_message && <span className="max-w-md truncate text-xs text-red-600">{s.error_message}</span>}
                <ChevronDown className={cx("size-4 text-slate-400 transition", open === s.position && "rotate-180")} />
              </button>
              {open === s.position && (
                <pre className="max-h-96 overflow-auto bg-slate-950 px-6 py-4 font-mono text-xs leading-relaxed text-slate-200">
                  {s.log || "No output yet."}
                </pre>
              )}
            </li>
          ))}
        </ol>
      </Card>

      {action === "logs" && result.lines && (
        <Card className="mt-6 overflow-hidden">
          <CardHeader title="App log" description={`Last ${result.lines.length} lines of the live container (masked)`} />
          <pre className="max-h-[32rem] overflow-auto bg-slate-950 px-6 py-4 font-mono text-xs leading-relaxed text-slate-200">
            {result.lines.join("\n") || "The container printed nothing."}
          </pre>
        </Card>
      )}
      {app && (
        <div className="mt-6 text-sm">
          <Link href={`/hosting/apps/${app.id}`} className="inline-flex items-center gap-1 font-medium text-brand-600 hover:text-brand-700">
            <Rocket className="size-4" /> Back to {app.name}
          </Link>
        </div>
      )}
    </div>
  );
}
