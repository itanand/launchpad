"use client";

import { ArrowLeft, CalendarClock, ChevronDown, Clock, Download, Package, RefreshCw, ShieldCheck, TriangleAlert, User, Wrench } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { CheckIcon, RunStatusBadge, duration, isActive } from "@/components/runs";
import { Alert, Badge, Button, Card, CardHeader, cx, formatDate } from "@/components/ui";
import { ApiError, runsApi, securityApi } from "@/lib/api";
import type { DeploymentSecurity, HardenTag, Run } from "@/lib/types";

const KIND_TITLE: Record<string, string> = {
  harden_plan: "Hardening plan",
  harden: "Hardening",
  patch_plan: "Patch plan",
  patch: "Patch run",
};

// --------------------------------------------------------------------------- pickers

export function HardenPicker({ deploymentId, tags, suggested, preselect, onClose }: {
  deploymentId: string; tags: HardenTag[]; suggested: string[]; preselect?: string[]; onClose?: () => void;
}) {
  const router = useRouter();
  const [picked, setPicked] = useState<Set<string>>(new Set(preselect ?? suggested));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function plan() {
    setBusy(true);
    setError(null);
    try {
      const run = await securityApi.hardenPlan(deploymentId, [...picked]);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create the plan");
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <p className="text-sm text-slate-500">
        Pick the fixes. Launchpad first shows what each would change (nothing changes yet); you approve that plan to apply it.
        Fixes suggested by the last scan are ticked.
      </p>
      <ul className="divide-y divide-slate-100 rounded-xl ring-1 ring-slate-200">
        {tags.map((t) => (
          <li key={t.tag}>
            <label className="flex cursor-pointer items-start gap-3 px-4 py-2.5 hover:bg-slate-50">
              <input type="checkbox" className="mt-1" checked={picked.has(t.tag)}
                onChange={(e) => setPicked((s) => { const n = new Set(s); if (e.target.checked) n.add(t.tag); else n.delete(t.tag); return n; })} />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2 text-sm font-medium text-slate-800">
                  {t.label} {suggested.includes(t.tag) && <Badge tone="amber">from scan</Badge>}
                </div>
                {t.notice && <div className="text-xs text-amber-700">{t.notice}</div>}
              </div>
            </label>
          </li>
        ))}
      </ul>
      {error && <Alert tone="error">{error}</Alert>}
      <div className="flex justify-end gap-2">
        {onClose && <Button variant="secondary" onClick={onClose}>Cancel</Button>}
        <Button onClick={plan} loading={busy} disabled={!picked.size}><Wrench className="size-4" /> Plan {picked.size} fix{picked.size === 1 ? "" : "es"}</Button>
      </div>
    </div>
  );
}

export function PatchPlanForm({ deploymentId, production, onClose }: { deploymentId: string; production: boolean; onClose?: () => void }) {
  const router = useRouter();
  const [scope, setScope] = useState<"security" | "all">("security");
  const [allowReboot, setAllowReboot] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function plan() {
    setBusy(true);
    setError(null);
    try {
      const run = await securityApi.patchPlan(deploymentId, scope, allowReboot);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create the plan");
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <p className="text-sm text-slate-500">
        The plan refreshes the package lists and lists what each server would update. Nothing is installed until the plan is approved
        {production ? " by an admin, with a downtime window" : ""}.
      </p>
      <div className="flex flex-wrap gap-4 text-sm">
        <label className="flex items-center gap-2"><input type="radio" checked={scope === "security"} onChange={() => setScope("security")} /> Security updates only</label>
        <label className="flex items-center gap-2"><input type="radio" checked={scope === "all"} onChange={() => setScope("all")} /> All updates</label>
        <label className="flex items-center gap-2"><input type="checkbox" checked={allowReboot} onChange={(e) => setAllowReboot(e.target.checked)} /> Reboot if needed (in the window)</label>
      </div>
      {error && <Alert tone="error">{error}</Alert>}
      <div className="flex justify-end gap-2">
        {onClose && <Button variant="secondary" onClick={onClose}>Cancel</Button>}
        <Button onClick={plan} loading={busy}><Package className="size-4" /> Plan patches</Button>
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- live panel

function Sparkline({ values }: { values: (number | null)[] }) {
  const pts = values.map((v, i) => ({ v, i })).filter((p): p is { v: number; i: number } => p.v !== null);
  if (pts.length < 2) return null;
  const w = 120, h = 28, n = values.length - 1;
  const d = pts.map((p, k) => `${k ? "L" : "M"}${(p.i / n) * w},${h - (p.v / 100) * h}`).join(" ");
  return (
    <svg width={w} height={h} className="overflow-visible" aria-label="Score history">
      <path d={d} fill="none" stroke="currentColor" strokeWidth={1.5} className="text-brand-500" />
    </svg>
  );
}

export function SecurityLive({ sec }: { sec: DeploymentSecurity }) {
  const reporting = sec.servers.filter((s) => s.state);
  const scores = sec.history.map((h) => h.score);
  return (
    <div className="space-y-3 text-sm">
      {sec.history.length > 1 && (
        <div className="flex items-center gap-3 text-slate-500">
          <span>Score history</span> <Sparkline values={scores} />
          <span className="tabular-nums">{scores.filter((s) => s !== null).join(" → ")}</span>
        </div>
      )}
      {sec.certificate && (
        <div className={cx("flex items-center gap-2", sec.certificate.days_left !== null && sec.certificate.days_left > 14 ? "text-slate-600" : "text-amber-700")}>
          <ShieldCheck className="size-4" />
          {sec.certificate.days_left !== null ? `Certificate valid for ${Math.round(sec.certificate.days_left)} more days` : `Certificate check failed: ${sec.certificate.error}`}
          <span className="text-xs text-slate-400">(checked {formatDate(sec.certificate.checked_at)})</span>
        </div>
      )}
      {reporting.length === 0 ? (
        <div className="text-slate-500">No live security data yet. The monitoring agent (1.3+) reports it hourly once installed.</div>
      ) : (
        <ul className="space-y-1.5">
          {sec.servers.map((s) => s.state && (
            <li key={s.server_id} className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-slate-700">{s.hostname}</span>
              {s.state.stale && <Badge tone="slate">stale</Badge>}
              <Badge tone={s.state.security_updates ? "amber" : "green"}>{s.state.security_updates} security update{s.state.security_updates === 1 ? "" : "s"}</Badge>
              {s.state.reboot_required && <Badge tone="amber">reboot pending</Badge>}
              {s.state.failed_logins_1h !== null && s.state.failed_logins_1h > 0 && <Badge tone="slate">{s.state.failed_logins_1h} failed logins/h</Badge>}
              {s.state.findings.filter((f) => f.status === "fail").length > 0 && <Badge tone="red">{s.state.findings.filter((f) => f.status === "fail").length} failing</Badge>}
              <span className="text-xs text-slate-400">{formatDate(s.state.collected_at)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// --------------------------------------------------------------------------- run view

function toLocalInput(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function ApproveBox({ run, production }: { run: Run; production: boolean }) {
  const router = useRouter();
  const isPatch = run.kind === "patch_plan";
  const expected = Number((run.result as { summary?: { expected_minutes?: number } } | null)?.summary?.expected_minutes ?? 30);
  const [useWindow, setUseWindow] = useState(production && isPatch);
  const [start, setStart] = useState(toLocalInput(new Date(Date.now() + 60 * 60 * 1000)));
  const [minutes, setMinutes] = useState(Math.max(30, Math.ceil(expected / 15) * 15));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function approve() {
    setBusy(true);
    setError(null);
    try {
      const next = await securityApi.approve(run.id, useWindow ? { window_start: new Date(start).toISOString(), window_minutes: minutes } : undefined);
      router.push(`/runs/${next.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not approve");
      setBusy(false);
    }
  }

  return (
    <Card className="mb-6 overflow-hidden ring-2 ring-violet-200">
      <CardHeader title="Approval" description={
        production
          ? "Production: only an admin can approve." + (isPatch ? " Patches run only inside the downtime window you set here (D27)." : "")
          : "Recorded with your name and the time. Nothing changes before this."} />
      <div className="space-y-3 px-6 pb-6">
        {isPatch && (
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={useWindow} disabled={production} onChange={(e) => setUseWindow(e.target.checked)} />
            Schedule in a downtime window{production ? " (required on production)" : ""}
          </label>
        )}
        {useWindow && (
          <div className="flex flex-wrap items-end gap-3 text-sm">
            <label className="grid gap-1"><span className="text-slate-500">Window starts (your time)</span>
              <input type="datetime-local" className="rounded-lg border-slate-300 text-sm" value={start} onChange={(e) => setStart(e.target.value)} /></label>
            <label className="grid gap-1"><span className="text-slate-500">Length (minutes)</span>
              <input type="number" min={15} max={480} step={15} className="w-28 rounded-lg border-slate-300 text-sm" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} /></label>
            <span className="pb-2 text-xs text-slate-500">Expected: about {expected} min</span>
          </div>
        )}
        {error && <Alert tone="error">{error}</Alert>}
        <Button onClick={approve} loading={busy}><CalendarClock className="size-4" /> {useWindow ? "Approve for this window" : "Approve and apply now"}</Button>
      </div>
    </Card>
  );
}

export function SecurityOpRunView({ run, production }: { run: Run; production: boolean }) {
  const [openStep, setOpenStep] = useState<number | null>(null);
  const active = isActive(run.status);
  const isPlan = run.kind === "harden_plan" || run.kind === "patch_plan";
  const result = (run.result ?? {}) as Record<string, unknown>;
  const params = (run.params ?? {}) as Record<string, unknown>;
  const changes = (result.changes as { host: string; task: string; diff: string }[] | undefined) ?? [];
  const servers = (result.servers as { hostname: string; packages?: { name: string; version: string; from: string; security: boolean }[]; reboot_expected?: boolean; reboot_pending?: boolean; error?: string; rebooted?: boolean; updated?: string[] }[] | undefined) ?? [];
  const notices = (result.notices as string[] | undefined) ?? [];
  const summary = (result.summary ?? {}) as Record<string, number | boolean>;
  const windowStart = params.window_start as string | undefined;

  return (
    <>
      <Link href={`/deployments/${run.deployment_id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> {run.site_name}
      </Link>
      <div className="mb-8 flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-2 text-sm font-medium text-brand-600">
            <ShieldCheck className="size-4" /> {KIND_TITLE[run.kind]}
            <span className="font-normal text-slate-500">· {isPlan ? "nothing changes until it's approved" : "approved change"}</span>
          </div>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight">{run.site_name}</h1>
          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-slate-500">
            <RunStatusBadge status={run.status} />
            {run.status === "approved" && windowStart && <Badge tone="violet">Waiting for the window: {formatDate(windowStart)}</Badge>}
            {run.requested_by_name && <span className="inline-flex items-center gap-1"><User className="size-3.5" /> {run.requested_by_name}</span>}
            {run.approved_by_name && <span>approved by {run.approved_by_name} {run.approved_at && formatDate(run.approved_at)}</span>}
            <span className="inline-flex items-center gap-1"><Clock className="size-3.5" /> {formatDate(run.created_at)}{run.started_at && <> · {duration(run.started_at, run.finished_at)}</>}</span>
          </div>
          {Array.isArray(params.tags) && <div className="mt-2 flex flex-wrap gap-1.5">{(params.tags as string[]).map((t) => <Badge key={t}>{t}</Badge>)}</div>}
          {windowStart && <div className="mt-2 text-sm text-slate-600">Downtime window: {formatDate(windowStart)}, {String(params.window_minutes)} min</div>}
        </div>
        {!active && run.steps.some((s) => s.log) && (
          <a href={runsApi.logUrl(run.id)} className="inline-flex h-10 items-center gap-2 rounded-lg px-4 text-sm font-medium text-slate-600 hover:bg-slate-100"><Download className="size-4" /> Log</a>
        )}
      </div>

      {run.status === "failed" && run.error_summary && <Alert tone="error" title="Stopped" className="mb-6">{run.error_summary}</Alert>}
      {notices.length > 0 && isPlan && (
        <Alert tone="warning" title="What people will notice" className="mb-6"><ul className="list-disc pl-5">{notices.map((n) => <li key={n}>{n}</li>)}</ul></Alert>
      )}
      {isPlan && run.status === "succeeded" && (Number(summary.tasks ?? summary.packages ?? 0) > 0) && <ApproveBox run={run} production={production} />}
      {isPlan && run.status === "succeeded" && Number(summary.tasks ?? summary.packages ?? 0) === 0 && (
        <Alert tone="success" title="Nothing to change" className="mb-6">{run.kind === "patch_plan" ? "No updates in this scope." : "These fixes are already in place."}</Alert>
      )}
      {!isPlan && run.status === "succeeded" && (
        <Alert tone="success" title="Done" className="mb-6">
          {typeof result.rescan_run_id === "string" && <>A security scan was queued to confirm the fixes: <Link className="underline" href={`/runs/${result.rescan_run_id}`}>open it</Link>.</>}
          {typeof result.verify_run_id === "string" && <>Post-install verification queued: <Link className="underline" href={`/runs/${result.verify_run_id}`}>open it</Link>.</>}
        </Alert>
      )}

      {changes.length > 0 && (
        <Card className="mb-6 overflow-hidden">
          <CardHeader title={isPlan ? `What would change (${changes.length})` : `What changed (${changes.length})`} />
          <ul className="divide-y divide-slate-100">
            {changes.map((c, i) => (
              <li key={i} className="px-6 py-3">
                <div className="text-sm"><span className="font-mono text-slate-500">{c.host}</span> · {c.task}</div>
                {c.diff && <pre className="mt-2 max-h-60 overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-300">{c.diff}</pre>}
              </li>
            ))}
          </ul>
        </Card>
      )}

      {servers.length > 0 && (
        <Card className="mb-6 overflow-hidden">
          <CardHeader title={isPlan ? "Updates per server" : "Result per server"}
            description={isPlan ? `${summary.packages ?? 0} packages (${summary.security ?? 0} security) on ${summary.servers_to_update ?? 0} server(s); about ${summary.expected_minutes ?? "?"} min${summary.reboot ? ", reboot expected" : ""}. Servers are patched one at a time.` : undefined} />
          <ul className="divide-y divide-slate-100">
            {servers.map((s) => (
              <li key={s.hostname} className="px-6 py-3">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="font-mono font-medium">{s.hostname}</span>
                  {s.reboot_expected && <Badge tone="amber">reboot expected</Badge>}
                  {s.reboot_pending && <Badge tone="amber">reboot already pending</Badge>}
                  {s.rebooted && <Badge tone="violet">rebooted</Badge>}
                  {s.error && <Badge tone="red">{s.error}</Badge>}
                </div>
                {s.packages && s.packages.length > 0 && (
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {s.packages.map((p) => (
                      <span key={p.name} title={`${p.from} → ${p.version}`} className={cx("rounded px-1.5 py-0.5 font-mono text-xs ring-1", p.security ? "bg-amber-50 text-amber-800 ring-amber-200" : "bg-slate-50 text-slate-600 ring-slate-200")}>{p.name}</span>
                    ))}
                  </div>
                )}
                {s.updated && <div className="mt-1 text-xs text-slate-500">Updated: {s.updated.join(", ") || "nothing"}</div>}
              </li>
            ))}
          </ul>
        </Card>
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
