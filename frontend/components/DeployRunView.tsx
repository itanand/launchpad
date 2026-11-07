"use client";

import {
  ArrowLeft,
  CheckCircle2,
  ChevronDown,
  CircleDashed,
  Clock,
  Download,
  FileText,
  GitBranch,
  Lightbulb,
  Loader2,
  MinusCircle,
  Rocket,
  RotateCw,
  Wrench,
  ShieldCheck,
  User,
  XCircle,
} from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { RunStatusBadge, duration, isActive } from "@/components/runs";
import { Alert, Badge, Button, Card, CardHeader, LinkButton, Select, cx, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, deploymentsApi, runsApi } from "@/lib/api";
import type { DeployCounts, Deployment, InstalledInfo, PlanTask, Run, RunFailure, RunStep } from "@/lib/types";

const STEP_ICON = {
  pending: <CircleDashed className="size-5 text-slate-300" />,
  running: <Loader2 className="size-5 animate-spin text-brand-600" />,
  succeeded: <CheckCircle2 className="size-5 text-emerald-600" />,
  failed: <XCircle className="size-5 text-red-600" />,
  skipped: <MinusCircle className="size-5 text-slate-300" />,
};

// Must match backend app/services/deploy.py STEPS.
const STEP_KEYS = ["prepare", "common", "mariadb", "redis", "bench", "shared_files", "supervisor", "frappe_site", "nginx_ssl", "backups", "monitoring", "report"];

function FailureCard({ run, failure, canResume }: { run: Run; failure: RunFailure | undefined; canResume: boolean }) {
  const router = useRouter();
  const failedAt = failure?.step ?? run.steps.find((s) => s.status === "failed")?.position ?? 1;
  const [from, setFrom] = useState(failedAt);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Step 2 onwards: everything Launchpad sets up, including its automatic repairs. Step 1 always runs.
  const repairFrom = Math.min(failedAt, 2);

  async function resume(start: number = from) {
    const step = run.steps.find((s) => s.position === start);
    if (!confirm(`Resume the install on ${run.site_name} from step ${start} (${step?.name})? This is recorded as an approval with your name and the time.`)) return;
    setBusy(true);
    setError(null);
    try {
      const next = await runsApi.resume(run.id, start);
      router.push(`/runs/${next.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not resume");
      setBusy(false);
    }
  }

  return (
    <Card className="mb-6 overflow-hidden ring-2 ring-red-500/20">
      <div className="flex items-start gap-4 border-b border-red-100 bg-red-50/60 p-6">
        <XCircle className="mt-0.5 size-6 shrink-0 text-red-600" />
        <div className="min-w-0 flex-1">
          <h3 className="font-semibold text-red-900">
            {run.kind === "plan" ? "The plan failed" : "The install stopped"}
            {failure?.step_name && <> at step {failure.step}: {failure.step_name}</>}
          </h3>
          <p className="mt-1 text-sm whitespace-pre-wrap text-red-800">{run.error_summary}</p>
        </div>
      </div>
      {failure?.hint && (
        <div className="flex gap-3 border-b border-slate-100 bg-amber-50/50 px-6 py-4 text-sm text-amber-900">
          <Lightbulb className="mt-0.5 size-4 shrink-0 text-amber-600" />
          <div>
            <div className="font-medium">Suggested fix</div>
            <div className="mt-0.5">{failure.hint}</div>
          </div>
        </div>
      )}
      {failure?.excerpt && (
        <div className="px-6 pt-4">
          <div className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">Log excerpt (masked)</div>
          <pre className="max-h-72 overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap text-slate-300">{failure.excerpt}</pre>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-3 p-6">
        {run.kind === "execute" ? (
          canResume ? (
            <>
              <Button onClick={() => resume(repairFrom)} loading={busy} title="Re-runs the install from step 2. Finished steps change nothing, and Launchpad repairs what it can.">
                <Wrench className="size-4" /> Repair and continue
              </Button>
              <span className="text-sm text-slate-600">or resume from</span>
              <Select value={from} onChange={(e) => setFrom(Number(e.target.value))} className="w-auto">
                {run.steps.filter((s) => s.position <= failedAt).map((s) => (
                  <option key={s.position} value={s.position}>
                    {s.position}. {s.name}{s.position === failedAt ? " (failed)" : ""}
                  </option>
                ))}
              </Select>
              <Button variant="secondary" onClick={() => resume()} loading={busy}>
                <RotateCw className="size-4" /> Resume install
              </Button>
              <span className="text-xs text-slate-500">Earlier steps are skipped. Every step is idempotent, so starting earlier is also safe.</span>
            </>
          ) : (
            <span className="text-sm text-slate-500">Production servers: only an admin can resume this install.</span>
          )
        ) : (
          <span className="text-sm text-slate-600">Fix the cause, then create a new plan from the deployment page.</span>
        )}
        {error && <Alert tone="error" className="w-full">{error}</Alert>}
      </div>
    </Card>
  );
}

function InstalledSoftware({ installed }: { installed: InstalledInfo }) {
  const hosts = Object.entries(installed);
  if (!hosts.length) return null;
  return (
    <Card className="mt-6 overflow-hidden">
      <CardHeader title="Installed software" description="Read from the server at the end of this run" />
      <div className="grid gap-6 p-6 lg:grid-cols-2">
        {hosts.map(([host, info]) => (
          <div key={host} className="space-y-4">
            <div className="font-mono text-sm font-medium text-slate-700">{host}</div>
            <table className="w-full text-sm">
              <tbody className="divide-y divide-slate-100">
                {Object.entries(info.software).map(([name, version]) => (
                  <tr key={name}>
                    <td className="py-1.5 pr-4 text-slate-500">{name}</td>
                    <td className="py-1.5 font-mono text-slate-900">{version}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {info.apps.length > 0 && (
              <div>
                <div className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">Frappe apps</div>
                <div className="flex flex-wrap gap-2">
                  {info.apps.map((a) => (
                    <Badge key={a.app} tone="brand">
                      {a.app} <span className="font-mono opacity-70">{a.version}</span>
                    </Badge>
                  ))}
                </div>
              </div>
            )}
          </div>
        ))}
      </div>
    </Card>
  );
}

function TaskList({ tasks, steps }: { tasks: PlanTask[]; steps: RunStep[] }) {
  const [open, setOpen] = useState<number | null>(null);
  const grouped = STEP_KEYS.map((key, i) => ({ step: steps[i], tasks: tasks.filter((t) => t.step === key) })).filter((g) => g.tasks.length);
  if (!grouped.length) return <p className="px-6 py-8 text-center text-sm text-slate-500">No changes. The server already matches the desired state.</p>;
  let n = 0;
  return (
    <div className="divide-y divide-slate-100">
      {grouped.map((g) => (
        <div key={g.step?.position ?? g.tasks[0].step} className="px-6 py-4">
          <div className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">{g.step?.name}</div>
          <ul className="space-y-1">
            {g.tasks.map((t) => {
              const id = n++;
              const tone = t.status === "changed" ? "amber" : t.status === "skipped" ? "slate" : "red";
              const label = t.status === "skipped" ? "decided at install" : t.status === "changed" ? "will change" : t.status;
              return (
                <li key={id}>
                  <button
                    type="button"
                    disabled={!t.diff && !t.message}
                    onClick={() => setOpen(open === id ? null : id)}
                    className="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left text-sm hover:bg-slate-50 disabled:hover:bg-transparent"
                  >
                    <Badge tone={tone}>{label}</Badge>
                    <span className="flex-1 text-slate-700">{t.task}</span>
                    {(t.diff || t.message) && <ChevronDown className={cx("size-4 text-slate-400 transition", open === id && "rotate-180")} />}
                  </button>
                  {open === id && (t.diff || t.message) && (
                    <pre className="mt-1 mb-2 max-h-72 overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-xs leading-relaxed text-slate-300">
                      {t.message || t.diff}
                    </pre>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </div>
  );
}

export function DeployRunView({ initial }: { initial: Run }) {
  const user = useUser();
  const router = useRouter();
  const [run, setRun] = useState<Run>(initial);
  const [dep, setDep] = useState<Deployment | null>(null);
  const [logs, setLogs] = useState<Record<number, string>>(() => Object.fromEntries(initial.steps.map((s) => [s.position, s.log])));
  const [selected, setSelected] = useState<number | null>(null);
  const [approving, setApproving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [follow, setFollow] = useState(true);
  const logRef = useRef<HTMLPreElement>(null);
  const isPlan = run.kind === "plan";
  const active = isActive(run.status) || run.status === "approved";

  const refresh = useCallback(async () => {
    const r = await runsApi.get(run.id);
    setRun(r);
    setLogs(Object.fromEntries(r.steps.map((s) => [s.position, s.log])));
  }, [run.id]);

  useEffect(() => {
    deploymentsApi.get(run.deployment_id).then(setDep).catch(() => undefined);
  }, [run.deployment_id]);

  // Live updates over Server-Sent Events, with polling as a fallback.
  useEffect(() => {
    if (!active) return;
    let poll: ReturnType<typeof setInterval> | undefined;
    const es = new EventSource(runsApi.streamUrl(run.id));
    es.addEventListener("log", (e) => {
      const { position, text } = JSON.parse((e as MessageEvent).data);
      setLogs((l) => ({ ...l, [position]: (l[position] ?? "") + text }));
    });
    es.addEventListener("state", (e) => {
      const st = JSON.parse((e as MessageEvent).data);
      setRun((r) => ({
        ...r,
        status: st.status,
        error_summary: st.error_summary,
        steps: r.steps.map((s) => {
          const u = st.steps.find((x: { position: number }) => x.position === s.position);
          return u ? { ...s, status: u.status, error_message: u.error_message } : s;
        }),
      }));
    });
    es.addEventListener("end", () => {
      es.close();
      refresh();
    });
    es.onerror = () => {
      es.close();
      poll = setInterval(async () => {
        const r = await runsApi.get(run.id);
        setRun(r);
        setLogs(Object.fromEntries(r.steps.map((s) => [s.position, s.log])));
        if (!isActive(r.status) && r.status !== "approved") clearInterval(poll);
      }, 3000);
    };
    return () => {
      es.close();
      if (poll) clearInterval(poll);
    };
  }, [active, run.id, refresh]);

  const current = run.steps.find((s) => s.status === "running") ?? run.steps.find((s) => s.status === "failed");
  const shown = selected ?? current?.position ?? run.steps.filter((s) => s.status !== "pending").at(-1)?.position ?? 1;
  const shownLog = logs[shown] ?? "";

  useEffect(() => {
    if (follow && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [shownLog, follow]);

  const counts = (run.result && "tasks" in run.result ? run.result.summary : null) as DeployCounts | null;
  const tasks = run.result && "tasks" in run.result ? run.result.tasks : [];
  const done = run.steps.filter((s) => s.status === "succeeded").length;
  const pct = Math.round((done / run.steps.length) * 100);
  const production = dep?.is_production ?? false;
  const canApprove = isPlan && run.status === "succeeded" && (!production || user.role === "admin");
  const failure = run.result && "failure" in run.result ? run.result.failure : undefined;

  async function approve() {
    if (!confirm(`Approve this plan and install on ${run.site_name}? Your name and the time are recorded.`)) return;
    setApproving(true);
    setError(null);
    try {
      const ex = await runsApi.approve(run.id);
      router.push(`/runs/${ex.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not approve");
      setApproving(false);
    }
  }

  return (
    <>
      <Link href={`/deployments/${run.deployment_id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> {run.site_name}
      </Link>

      <div className="mb-6 flex flex-wrap items-start justify-between gap-4 animate-fade-in">
        <div>
          <div className={cx("flex items-center gap-2 text-sm font-medium", isPlan ? "text-violet-600" : "text-emerald-600")}>
            {isPlan ? <GitBranch className="size-4" /> : <Rocket className="size-4" />}
            {isPlan ? "Plan (dry run: ansible --check --diff)" : "Install"}
          </div>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight">{run.site_name}</h1>
          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-slate-500">
            <RunStatusBadge status={run.status} />
            <span>{run.client_name}</span>
            {run.requested_by_name && (
              <span className="inline-flex items-center gap-1">
                <User className="size-3.5" /> {run.requested_by_name}
              </span>
            )}
            <span className="inline-flex items-center gap-1">
              <Clock className="size-3.5" /> {formatDate(run.created_at)}
              {run.started_at && <> · {duration(run.started_at, run.finished_at)}</>}
            </span>
            {run.resumed_from_run_id && (
              <Link href={`/runs/${run.resumed_from_run_id}`} className="inline-flex items-center gap-1 text-brand-600 hover:underline">
                <RotateCw className="size-3.5" /> resumed from step {run.start_at_step}
              </Link>
            )}
          </div>
        </div>
        {!isPlan && run.approved_by_name && (
          <div className="flex items-center gap-2 rounded-xl bg-emerald-50 px-4 py-2.5 text-sm text-emerald-800 ring-1 ring-emerald-200">
            <ShieldCheck className="size-4" />
            Approved by <strong>{run.approved_by_name}</strong>
            {run.approved_at && <> · {formatDate(run.approved_at)}</>}
            {run.plan_run_id && (
              <Link href={`/runs/${run.plan_run_id}`} className="ml-1 underline">
                plan
              </Link>
            )}
          </div>
        )}
      </div>

      {/* Outcome banners */}
      {!active && run.status === "succeeded" && !isPlan && (
        <Alert tone="success" title={counts?.noop ? "Already up to date. Nothing changed (idempotent re-run)." : "Installed successfully"} className="mb-6">
          <div>Verification started automatically: HTTPS, login, workers, scheduler, socket.io, database, Redis and backups.</div>
          <div className="mt-3 flex flex-wrap gap-2">
            <LinkButton href={`/deployments/${run.deployment_id}`} size="sm" variant="secondary">See verification</LinkButton>
            <LinkButton href={`/reports/${run.deployment_id}`} size="sm" variant="secondary">
              <FileText className="size-4" /> Handover report
            </LinkButton>
          </div>
        </Alert>
      )}
      {!active && run.status === "failed" && <FailureCard run={run} failure={failure} canResume={!production || user.role === "admin"} />}

      {/* Approval gate */}
      {isPlan && run.status === "succeeded" && (
        <Card className="mb-6 overflow-hidden ring-2 ring-emerald-500/30">
          <div className="flex flex-wrap items-center gap-4 p-6">
            <div className="grid size-11 place-items-center rounded-xl bg-emerald-600 text-white">
              <ShieldCheck className="size-5" />
            </div>
            <div className="min-w-0 flex-1">
              <h3 className="font-semibold">Approval gate</h3>
              <p className="text-sm text-slate-500">
                {counts ? `${counts.changed} change${counts.changed === 1 ? "" : "s"} predicted, ${counts.skipped} decided at install time. ` : ""}
                Approving records your name and the time, then starts the install.
              </p>
              {production && user.role !== "admin" && <p className="mt-1 text-sm font-medium text-red-600">Production servers: only an admin can approve.</p>}
            </div>
            <Button onClick={approve} loading={approving} disabled={!canApprove} className="bg-emerald-600 shadow-emerald-600/30 hover:bg-emerald-700">
              <ShieldCheck className="size-4" /> Approve &amp; install
            </Button>
          </div>
          {error && <Alert tone="error" className="mx-6 mb-6">{error}</Alert>}
        </Card>
      )}

      <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
        {/* Steps */}
        <Card className="h-fit overflow-hidden">
          <div className="border-b border-slate-100 px-5 py-4">
            <div className="flex items-center justify-between text-sm">
              <span className="font-semibold">Steps</span>
              <span className="text-slate-500">{pct}%</span>
            </div>
            <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-100">
              <div className={cx("h-full rounded-full transition-all duration-500", run.status === "failed" ? "bg-red-500" : "bg-gradient-to-r from-brand-500 to-emerald-500")} style={{ width: `${pct}%` }} />
            </div>
          </div>
          <ol className="p-2">
            {run.steps.map((s) => (
              <li key={s.position}>
                <button
                  onClick={() => setSelected(s.position)}
                  className={cx("flex w-full items-start gap-3 rounded-lg px-3 py-2.5 text-left text-sm transition", shown === s.position ? "bg-brand-50" : "hover:bg-slate-50")}
                >
                  <span className="mt-0.5 shrink-0">{STEP_ICON[s.status]}</span>
                  <span className="min-w-0">
                    <span className={cx("block font-medium", s.status === "pending" ? "text-slate-400" : "text-slate-800")}>{s.name}</span>
                    {s.status === "failed" && s.error_message && <span className="mt-0.5 line-clamp-2 block text-xs text-red-600">{s.error_message}</span>}
                  </span>
                </button>
              </li>
            ))}
          </ol>
        </Card>

        {/* Log */}
        <Card className="overflow-hidden">
          <div className="flex items-center justify-between border-b border-slate-800 bg-slate-900 px-5 py-3">
            <div className="text-sm font-medium text-slate-200">
              {run.steps.find((s) => s.position === shown)?.name}
              {active && <span className="ml-2 inline-flex items-center gap-1 text-xs text-emerald-400"><span className="size-1.5 animate-pulse rounded-full bg-emerald-400" /> live</span>}
            </div>
            <div className="flex items-center gap-4">
              <label className="flex items-center gap-2 text-xs text-slate-400">
                <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} className="accent-brand-500" /> follow
              </label>
              {!active && (
                <a href={runsApi.logUrl(run.id)} className="inline-flex items-center gap-1 text-xs text-slate-400 hover:text-white">
                  <Download className="size-3.5" /> full log
                </a>
              )}
            </div>
          </div>
          <pre ref={logRef} className="h-[30rem] overflow-auto bg-slate-950 p-5 font-mono text-xs leading-relaxed whitespace-pre-wrap text-slate-300">
            {shownLog || (active ? "Waiting for output…" : "No output for this step.")}
          </pre>
          <div className="border-t border-slate-800 bg-slate-950 px-5 py-2 text-[11px] text-slate-500">Secrets are masked before logs are stored or streamed.</div>
        </Card>
      </div>

      {!active && run.result && "installed" in run.result && run.result.installed && <InstalledSoftware installed={run.result.installed} />}

      {isPlan && !active && run.result && "tasks" in run.result && (
        <Card className="mt-6 overflow-hidden">
          <CardHeader
            title="What will change"
            description={counts ? `${counts.changed} predicted changes · ${counts.ok} already in place · ${counts.skipped} decided at install time (they depend on earlier steps)` : undefined}
          />
          <TaskList tasks={tasks} steps={run.steps} />
        </Card>
      )}
    </>
  );
}
