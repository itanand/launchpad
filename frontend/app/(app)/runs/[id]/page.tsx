"use client";

import { ArrowLeft, BadgeCheck, ChevronDown, Clock, Download, Globe, Radar, RotateCw, Server as ServerIcon, User, Wrench } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useEffect, useState } from "react";

import { DeployRunView } from "@/components/DeployRunView";
import { SecurityRunView } from "@/components/Security";
import { SecurityOpRunLoader } from "@/components/SecurityOpRunLoader";
import { HostingRunView } from "@/components/HostingRunView";
import { Day2RunView } from "@/components/Day2";
import { OpsRunView } from "@/components/OpsRunView";
import { UsageRunView } from "@/components/UsageRunView";
import { CheckIcon, RunStatusBadge, duration, isActive } from "@/components/runs";
import { Alert, Badge, Button, Card, CardHeader, Spinner, cx, formatDate } from "@/components/ui";
import { ApiError, runsApi } from "@/lib/api";
import type { Check, Run } from "@/lib/types";

const CHECK_ORDER = [
  // preflight
  "ssh", "os", "sudo", "cpu", "ram", "disk", "ports", "network", "dns",
  // verify
  "services", "processes", "bench_commands", "redis", "database", "scheduler", "backup", "db_bind", "monitoring",
  "https", "certificate", "login", "socketio",
  // restore test
  "rt_backup", "rt_disk", "rt_import", "rt_tables", "rt_data", "rt_public_files", "rt_private_files", "rt_cleanup",
];

function Summary({ run }: { run: Run }) {
  const s = run.result && "servers" in run.result ? run.result.summary : null;
  if (!s) return null;
  const items = [
    { n: s.pass, label: "passed", cls: "text-emerald-600 bg-emerald-50 ring-emerald-200" },
    { n: s.warn, label: "warnings", cls: "text-amber-700 bg-amber-50 ring-amber-200" },
    { n: s.fail, label: "failed", cls: "text-red-600 bg-red-50 ring-red-200" },
    { n: s.skip, label: "skipped", cls: "text-slate-500 bg-slate-50 ring-slate-200" },
  ];
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
      {items.map((i) => (
        <div key={i.label} className={cx("rounded-xl px-4 py-3 ring-1", i.cls)}>
          <div className="text-2xl font-semibold tabular-nums">{i.n}</div>
          <div className="text-xs font-medium opacity-80">{i.label}</div>
        </div>
      ))}
    </div>
  );
}

export default function RunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [repairing, setRepairing] = useState(false);
  const [showLog, setShowLog] = useState(false);
  const [rerunning, setRerunning] = useState(false);
  const [, tick] = useState(0);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const r = await runsApi.get(id);
        if (!alive) return;
        setRun(r);
        if (isActive(r.status)) timer = setTimeout(load, 2000);
      } catch (e) {
        if (alive) setError(e instanceof ApiError ? e.message : "Could not load run");
      }
    };
    load();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [id]);

  // Live elapsed time while running.
  useEffect(() => {
    if (!run || !isActive(run.status)) return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [run]);

  async function rerun() {
    if (!run) return;
    setRerunning(true);
    try {
      const next = run.kind === "verify" ? await runsApi.startVerify(run.deployment_id) : await runsApi.startPreflight(run.deployment_id);
      router.push(`/runs/${next.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start the run");
      setRerunning(false);
    }
  }

  // A full plan: nothing changes until someone approves it, and finished steps stay as they are.
  async function repair() {
    if (!run) return;
    setRepairing(true);
    try {
      const next = await runsApi.startPlan(run.deployment_id);
      router.push(`/runs/${next.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create the plan");
      setRepairing(false);
    }
  }

  if (error) return <Alert tone="error">{error}</Alert>;
  if (!run) return <Spinner />;
  if (run.kind === "usage") return <UsageRunView run={run} />;
  if (run.kind === "security_scan") return <SecurityRunView run={run} />;
  if (run.kind === "app_deploy" || run.kind === "app_action") return <HostingRunView initial={run} />;
  if (["harden_plan", "harden", "patch_plan", "patch"].includes(run.kind)) return <SecurityOpRunLoader run={run} />;
  if (run.kind.startsWith("migration")) return <OpsRunView key={run.id} initial={run} />;
  if (run.kind === "day2_plan" || run.kind === "day2") return <Day2RunView key={run.id} run={run} />;
  if (run.kind !== "preflight" && run.kind !== "verify" && run.kind !== "restore_test") return <DeployRunView key={run.id} initial={run} />;
  const isVerify = run.kind === "verify";
  const isRestore = run.kind === "restore_test";
  const title = isRestore ? "Restore test" : isVerify ? "Verification" : "Preflight";

  const servers = run.result && "servers" in run.result ? run.result.servers : [];
  const checkIds = CHECK_ORDER.filter((cid) => servers.some((s) => s.checks.some((c) => c.id === cid)));
  const label = (cid: string) => servers.flatMap((s) => s.checks).find((c) => c.id === cid)?.label ?? cid;
  const find = (checks: Check[], cid: string) => checks.find((c) => c.id === cid);
  const active = isActive(run.status);
  const log = run.steps.map((s) => s.log).join("\n").trim();

  return (
    <>
      <Link href={`/deployments/${run.deployment_id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> {run.site_name}
      </Link>

      <div className="mb-8 flex flex-wrap items-start justify-between gap-4 animate-fade-in">
        <div>
          <div className="flex items-center gap-2 text-sm font-medium text-brand-600">
            {isVerify ? <BadgeCheck className="size-4" /> : <Radar className="size-4" />} {title}
            {isVerify && <span className="font-normal text-slate-500">· post-install checks, read-only</span>}
            {isRestore && <span className="font-normal text-slate-500">· into a scratch database, the live site isn&apos;t changed</span>}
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
          </div>
        </div>
        {!active && (
          <div className="flex gap-2">
            <a href={runsApi.logUrl(run.id)} className="inline-flex h-10 items-center gap-2 rounded-lg px-4 text-sm font-medium text-slate-600 hover:bg-slate-100">
              <Download className="size-4" /> Log
            </a>
            {isVerify && run.status === "failed" && (
              <Button onClick={repair} loading={repairing} title="Creates a full plan for you to approve. Finished steps change nothing, and Launchpad repairs what it can.">
                <Wrench className="size-4" /> Repair
              </Button>
            )}
            {!isRestore && (
              <Button variant="secondary" onClick={rerun} loading={rerunning}>
                <RotateCw className="size-4" /> Run again
              </Button>
            )}
          </div>
        )}
      </div>

      {active && (
        <Card className="mb-6 overflow-hidden">
          <div className="relative p-10 text-center">
            <div className="mx-auto mb-4 grid size-14 place-items-center rounded-full bg-brand-50">
              <Radar className="size-7 animate-pulse text-brand-600" />
            </div>
            <div className="font-medium">{isRestore ? (run.status === "running" ? "Restoring the backup…" : "Waiting for a worker…") : run.status === "pending" ? "Waiting for a worker…" : isVerify ? "Verifying the install…" : "Checking servers…"}</div>
            <p className="mt-1 text-sm text-slate-500">
              {isRestore
                ? "Reading the backup, importing it into a scratch database, unpacking the files and comparing them. This can take a while on a large site."
                : isVerify
                ? "Checking services and bench processes over SSH, then loading the site, logging in and opening socket.io from Launchpad."
                : "Connecting over SSH and collecting facts. This usually takes under a minute."}
            </p>
          </div>
          <div className="h-1 overflow-hidden bg-slate-100">
            <div className="h-full w-1/3 animate-[pulse_1.5s_ease-in-out_infinite] bg-slate-900" />
          </div>
        </Card>
      )}

      {!active && run.result && "servers" in run.result && (
        <Alert
          tone={run.result.summary.passed ? (run.result.summary.warn ? "warning" : "success") : "error"}
          title={
            run.result.summary.passed
              ? run.result.summary.warn
                ? `${title} passed, with warnings`
                : isRestore
                  ? "The backup restored correctly, and the scratch copy has been removed."
                : isVerify
                  ? "Verified: the site, login, workers, scheduler, socket.io, database, Redis and backups all check out."
                  : "All checks passed. The servers are ready for planning."
              : `${title} failed. Fix the failing checks below and run it again.`
          }
          className="mb-6"
        />
      )}
      {!active && !run.result && run.error_summary && (
        <Alert tone="error" title={`${title} couldn't run`} className="mb-6">
          {run.error_summary}
        </Alert>
      )}

      {servers.length > 0 && (
        <div className="space-y-6">
          <Summary run={run} />

          <Card className="overflow-hidden">
            <CardHeader title="Results by server" description="Pass/fail for each check on each server" />
            <div className="overflow-x-auto">
              <table className="min-w-full text-sm">
                <thead>
                  <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                    <th className="px-6 py-3">Check</th>
                    {servers.map((s) => (
                      <th key={s.hostname} className="px-6 py-3 text-center">
                        <div className="font-mono normal-case tracking-normal text-slate-700">{s.hostname}</div>
                        <div className="mt-0.5 font-normal normal-case tracking-normal">{s.roles.join(" · ")}</div>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {checkIds.map((cid) => (
                    <tr key={cid}>
                      <td className="px-6 py-3 font-medium text-slate-700">{label(cid)}</td>
                      {servers.map((s) => {
                        const c = find(s.checks, cid);
                        return (
                          <td key={s.hostname} className="px-6 py-3 text-center" title={c?.detail}>
                            {c ? <CheckIcon status={c.status} className="mx-auto" /> : <span className="text-slate-300">—</span>}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>

          <div className="grid gap-6 lg:grid-cols-2">
            {servers.map((s) => {
              const failed = s.checks.filter((c) => c.status === "fail").length;
              return (
                <Card key={s.hostname} className="overflow-hidden">
                  <div className="flex items-center gap-3 border-b border-slate-100 px-6 py-4">
                    <div className={cx("grid size-9 place-items-center rounded-lg text-white", failed ? "bg-red-600" : "bg-slate-900")}>
                      {s.roles.includes("site") ? <Globe className="size-4" /> : <ServerIcon className="size-4" />}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="font-mono font-medium">{s.hostname}</div>
                      <div className="font-mono text-xs text-slate-500">{s.address}</div>
                    </div>
                    {failed ? <Badge tone="red">{failed} failed</Badge> : <Badge tone="green">{isRestore ? "Passed" : isVerify ? "Healthy" : "Ready"}</Badge>}
                  </div>
                  <ul className="divide-y divide-slate-50">
                    {CHECK_ORDER.map((cid) => find(s.checks, cid))
                      .filter((c): c is Check => !!c)
                      .map((c) => (
                        <li key={c.id} className={cx("flex gap-3 px-6 py-3", c.status === "fail" && "bg-red-50/40")}>
                          <CheckIcon status={c.status} className="mt-0.5 shrink-0" />
                          <div className="min-w-0">
                            <div className="text-sm font-medium text-slate-800">{c.label}</div>
                            <div className={cx("text-sm", c.status === "fail" ? "text-red-700" : "text-slate-500")}>{c.detail}</div>
                          </div>
                        </li>
                      ))}
                  </ul>
                </Card>
              );
            })}
          </div>
        </div>
      )}

      {log && (
        <Card className="mt-6 overflow-hidden">
          <button onClick={() => setShowLog((v) => !v)} className="flex w-full items-center justify-between px-6 py-4 text-left">
            <div>
              <div className="font-semibold">Ansible log</div>
              <div className="text-sm text-slate-500">Secrets are masked before the log is stored.</div>
            </div>
            <ChevronDown className={cx("size-5 text-slate-400 transition", showLog && "rotate-180")} />
          </button>
          {showLog && <pre className="max-h-[32rem] overflow-auto bg-slate-950 p-5 font-mono text-xs leading-relaxed text-slate-300">{log}</pre>}
        </Card>
      )}
    </>
  );
}
