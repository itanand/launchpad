"use client";

import { ArrowRightLeft, CalendarClock, Layers, Lock, Plus, RefreshCw, ShieldAlert, ShieldCheck, Wrench } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { OpsRunView } from "@/components/OpsRunView";
import { RunStatusBadge } from "@/components/runs";
import { Alert, Badge, Button, Card, CardHeader, Field, Input, Select, Toggle, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, dashboardApi, day2Api } from "@/lib/api";
import type { CertificateRow, Day2Op, Day2Overview, Deployment, Run } from "@/lib/types";

// --------------------------------------------------------------------------- deployment card

function OpForm({ dep, ov, op, onDone }: { dep: Deployment; ov: Day2Overview; op: Day2Op; onDone: () => void }) {
  const router = useRouter();
  const [site, setSite] = useState(ov.sites[0]);
  const [app, setApp] = useState("");
  const [repo, setRepo] = useState("");
  const [branch, setBranch] = useState("");
  const [fromBench, setFromBench] = useState(false);
  const [newSite, setNewSite] = useState("");
  const [apps, setApps] = useState<string[]>(ov.apps.filter((a) => a === "erpnext"));
  const [ssl, setSsl] = useState(dep.ssl_enabled);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const custom = app && !ov.known_apps.includes(app);

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const body: Record<string, unknown> = { op, site };
      if (op === "app_install") Object.assign(body, { app, repo: repo || null, branch: branch || null });
      if (op === "app_update") Object.assign(body, { app });
      if (op === "app_remove") Object.assign(body, { app, remove_from_bench: fromBench });
      if (op === "site_add") Object.assign(body, { site_name: newSite, apps, ssl, site: null });
      const run = await day2Api.plan(dep.id, body);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create the plan");
      setBusy(false);
      onDone();
    }
  }

  return (
    <div className="space-y-3 rounded-xl bg-slate-50 p-4 ring-1 ring-slate-200">
      {op !== "site_add" && ov.sites.length > 1 && (
        <Field label="Site"><Select value={site} onChange={(e) => setSite(e.target.value)}>{ov.sites.map((s) => <option key={s}>{s}</option>)}</Select></Field>
      )}
      {(op === "app_install" || op === "app_update" || op === "app_remove") && (
        <Field label="App" hint={op === "app_install" ? "Python package name, e.g. hrms or acme_custom" : undefined}>
          {op === "app_install" ? (
            <Input value={app} onChange={(e) => setApp(e.target.value.trim().toLowerCase())} placeholder="hrms" />
          ) : (
            <Select value={app} onChange={(e) => setApp(e.target.value)}>
              <option value="">Pick an app…</option>
              {ov.apps.map((a) => <option key={a}>{a}</option>)}
            </Select>
          )}
        </Field>
      )}
      {op === "app_install" && (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Repository" hint={custom ? "Required for a custom app" : "Blank: the official Frappe repository"}>
            <Input value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="https://github.com/org/app" />
          </Field>
          <Field label="Branch" hint={`Blank: ${ov.version_branch}`}><Input value={branch} onChange={(e) => setBranch(e.target.value)} /></Field>
        </div>
      )}
      {op === "app_remove" && (
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={fromBench} onChange={(e) => setFromBench(e.target.checked)} /> Also remove it from the bench (only if no other site uses it)</label>
      )}
      {op === "site_add" && (
        <>
          <Field label="New site (domain)" hint="Point its DNS to this server first if SSL is on."><Input value={newSite} onChange={(e) => setNewSite(e.target.value.trim().toLowerCase())} placeholder="hr.acme.com" /></Field>
          <Field label="Apps on the new site">
            <div className="flex flex-wrap gap-3 text-sm">
              {ov.apps.map((a) => (
                <label key={a} className="flex items-center gap-1.5">
                  <input type="checkbox" checked={apps.includes(a)} onChange={(e) => setApps((s) => e.target.checked ? [...s, a] : s.filter((x) => x !== a))} /> {a}
                </label>
              ))}
            </div>
          </Field>
          <Toggle checked={ssl} onChange={setSsl} label="Let's Encrypt certificate" />
        </>
      )}
      {op === "update" && <p className="text-sm text-slate-600">Pulls the latest commits of every app on its current branch ({ov.version_branch}), migrates every site and rebuilds. The plan lists the commits first.</p>}
      {error && <Alert tone="error">{error}</Alert>}
      <Button onClick={submit} loading={busy} disabled={(op.startsWith("app_") && !app) || (op === "site_add" && !newSite)}>
        <Wrench className="size-4" /> Plan the change
      </Button>
    </div>
  );
}

function SecondBenchForm({ dep, onDone }: { dep: Deployment; onDone: () => void }) {
  const router = useRouter();
  const [site, setSite] = useState("");
  const [version, setVersion] = useState(dep.frappe_version);
  const [benchDir, setBenchDir] = useState("");
  const [erpnext, setErpnext] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const out = await day2Api.secondBench(dep.id, { site_name: site, frappe_version: version, bench_dir: benchDir || null,
        apps: erpnext ? [{ name: "erpnext" }] : [] });
      router.push(`/deployments/${out.deployment.id}?created=1`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create it");
      setBusy(false);
      onDone();
    }
  }
  return (
    <div className="space-y-3 rounded-xl bg-slate-50 p-4 ring-1 ring-slate-200">
      <p className="text-sm text-slate-600">A new deployment for another bench on this server: its own directory and ports, sharing nginx, Redis and MariaDB.
        It then goes through preflight, plan and approval like any install.</p>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Site"><Input value={site} onChange={(e) => setSite(e.target.value.trim().toLowerCase())} placeholder="erp16.acme.com" /></Field>
        <Field label="Frappe version">
          <Select value={version} onChange={(e) => setVersion(e.target.value)}>
            <option value="version-15">v15</option>
            <option value="version-16">v16</option>
          </Select>
        </Field>
        <Field label="Bench directory" hint="Blank: frappe-bench-v15 / -v16"><Input value={benchDir} onChange={(e) => setBenchDir(e.target.value)} /></Field>
      </div>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={erpnext} onChange={(e) => setErpnext(e.target.checked)} /> ERPNext</label>
      {error && <Alert tone="error">{error}</Alert>}
      <Button onClick={submit} loading={busy} disabled={!site}><Plus className="size-4" /> Create the second bench</Button>
    </div>
  );
}

export function Day2Card({ dep }: { dep: Deployment }) {
  const [ov, setOv] = useState<Day2Overview | null>(null);
  const [open, setOpen] = useState<Day2Op | "bench" | null>(null);
  const load = () => day2Api.overview(dep.id).then(setOv).catch(() => setOv(null));
  useEffect(() => { load(); }, [dep.id]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!ov || dep.status !== "succeeded") return null;
  return (
    <Card className="overflow-hidden">
      <CardHeader title="Changes after go-live" description="Plan, approve, then apply: a backup first and an automatic rollback if anything fails." />
      <div className="space-y-3 px-6 pb-6">
        {ov.production && (
          <div className="flex items-start gap-2 text-sm text-slate-600">
            <CalendarClock className="mt-0.5 size-4" />
            <div>{ov.window_applies ? <>Production: changes start inside the client&apos;s maintenance window ({ov.windows.join("; ")}), unless an admin overrides.</>
              : <>Production: an admin approves. No maintenance windows set for this client.</>}</div>
          </div>
        )}
        {dep.host_deployment_id && (
          <div className="flex items-center gap-2 text-sm text-slate-600"><Layers className="size-4" /> Second bench on the server of <Link className="underline" href={`/deployments/${dep.host_deployment_id}`}>its host</Link> ({dep.bench_path})</div>
        )}
        {dep.extra_sites.length > 0 && (
          <div className="text-sm"><span className="text-slate-500">Other sites on this bench: </span>
            {dep.extra_sites.map((s) => <Badge key={s.site_name} className="mr-1">{s.site_name}{s.ssl && <Lock className="size-3" />}</Badge>)}</div>
        )}
        <div className="flex flex-wrap gap-2">
          {ov.ops.map((o) => (
            <Button key={o.op} size="sm" variant={open === o.op ? "primary" : "secondary"} onClick={() => setOpen(open === o.op ? null : o.op)}>{o.label}</Button>
          ))}
          {!dep.host_deployment_id && dep.tier === 1 && (
            <Button size="sm" variant={open === "bench" ? "primary" : "secondary"} onClick={() => setOpen(open === "bench" ? null : "bench")}>Second bench on this server</Button>
          )}
          <Link href={`/migrations/new?source=${dep.id}`} className="inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-sm font-medium text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50">
            <ArrowRightLeft className="size-4" /> Major upgrade (migrate to a newer bench)
          </Link>
        </div>
        {open === "bench" ? <SecondBenchForm dep={dep} onDone={load} /> : open && <OpForm key={open} dep={dep} ov={ov} op={open} onDone={load} />}
        {ov.runs.length > 0 && (
          <ul className="divide-y divide-slate-100 rounded-xl ring-1 ring-slate-200">
            {ov.runs.slice(0, 6).map((r) => (
              <li key={r.id}>
                <Link href={`/runs/${r.id}`} className="flex flex-wrap items-center gap-2 px-4 py-2.5 text-sm hover:bg-slate-50">
                  <span className="flex-1">{r.kind === "day2_plan" ? "Plan: " : ""}{r.label}</span>
                  {r.waits_for_window && r.window_start && <Badge tone="violet">waits for {formatDate(r.window_start)}</Badge>}
                  {r.summary?.rolled_back && <Badge tone="amber">rolled back</Badge>}
                  <span className="text-xs text-slate-500">{formatDate(r.created_at)}</span>
                  <RunStatusBadge status={r.status} />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  );
}

// --------------------------------------------------------------------------- run view (plan with approval)

function PlanDetails({ run }: { run: Run }) {
  const router = useRouter();
  const user = useUser();
  const [ov, setOv] = useState<Day2Overview | null>(null);
  const [override, setOverride] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { day2Api.overview(run.deployment_id).then(setOv).catch(() => undefined); }, [run.deployment_id]);
  const r = (run.result ?? {}) as { changes?: { what: string; commits?: string[] }[]; blockers?: string[]; notices?: string[]; summary?: { changes: number } };
  const result = (run.result ?? {}) as { rolled_back?: boolean; rollback_ok?: boolean; backup?: string[] };

  async function approve() {
    setBusy(true);
    setError(null);
    try {
      const next = await day2Api.approve(run.id, override);
      router.push(`/runs/${next.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not approve");
      setBusy(false);
    }
  }

  if (run.kind === "day2") {
    return (
      <>
        {result.rolled_back && (
          <Alert tone={result.rollback_ok ? "warning" : "error"} title={result.rollback_ok ? "Rolled back" : "Rollback incomplete"} className="mb-6">
            {result.rollback_ok ? "The change failed, so Launchpad put the code and the databases back as they were before it." : "The change failed and the automatic rollback didn't finish. Check the site now; the backup taken first is listed below."}
          </Alert>
        )}
        {result.backup && result.backup.length > 0 && (
          <Card className="mb-6 p-4 text-sm"><span className="text-slate-500">Backup taken first: </span><span className="font-mono text-xs">{result.backup.join(", ")}</span></Card>
        )}
      </>
    );
  }
  if (run.status !== "succeeded") return null;
  const canApprove = !(r.blockers ?? []).length && (r.summary?.changes ?? 0) > 0;
  return (
    <>
      {(r.blockers ?? []).length > 0 && <Alert tone="error" title="Blockers" className="mb-4"><ul className="list-disc pl-5">{r.blockers!.map((b) => <li key={b}>{b}</li>)}</ul></Alert>}
      {(r.notices ?? []).length > 0 && <Alert tone="warning" title="What people will notice" className="mb-4"><ul className="list-disc pl-5">{r.notices!.map((b) => <li key={b}>{b}</li>)}</ul></Alert>}
      <Card className="mb-6 overflow-hidden">
        <CardHeader title={`What would change (${r.changes?.length ?? 0})`} />
        {(r.changes ?? []).length === 0 ? <p className="px-6 pb-6 text-sm text-slate-500">Nothing to change.</p> : (
          <ul className="divide-y divide-slate-100">
            {r.changes!.map((c) => (
              <li key={c.what} className="px-6 py-3 text-sm">
                {c.what}
                {c.commits && c.commits.length > 0 && <pre className="mt-2 max-h-48 overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-300">{c.commits.join("\n")}</pre>}
              </li>
            ))}
          </ul>
        )}
      </Card>
      {canApprove && (
        <Card className="mb-6 overflow-hidden ring-2 ring-violet-200">
          <CardHeader title="Approval" description={ov?.production ? "Production: only an admin can approve." : "Recorded with your name and the time. Nothing changes before this."} />
          <div className="space-y-3 px-6 pb-6">
            {ov?.window_applies && (
              <div className="text-sm text-slate-600">
                <div className="flex items-center gap-2"><CalendarClock className="size-4" /> Starts in the next maintenance window: {ov.windows.join("; ")}</div>
                {user?.role === "admin" && (
                  <label className="mt-2 flex items-center gap-2"><input type="checkbox" checked={override} onChange={(e) => setOverride(e.target.checked)} />
                    <ShieldAlert className="size-4 text-amber-600" /> Run now, outside the window (admin override, recorded)</label>
                )}
              </div>
            )}
            {error && <Alert tone="error">{error}</Alert>}
            <Button onClick={approve} loading={busy} disabled={ov?.production && user?.role !== "admin"}>
              <ShieldCheck className="size-4" /> Approve the change
            </Button>
          </div>
        </Card>
      )}
    </>
  );
}

export function Day2RunView({ run }: { run: Run }) {
  return <OpsRunView initial={run}>{(r) => <PlanDetails run={r} />}</OpsRunView>;
}

// --------------------------------------------------------------------------- dashboard: certificates

const RENEWAL_TONE = { ok: "green", due: "amber", expiring: "amber", failing: "red", check_failed: "red" } as const;
const RENEWAL_LABEL = { ok: "renews automatically", due: "renewal due", expiring: "expiring", failing: "renewal failing", check_failed: "check failed" } as const;

export function CertificatesCard() {
  const [rows, setRows] = useState<CertificateRow[] | null>(null);
  useEffect(() => { dashboardApi.certificates().then(setRows).catch(() => setRows([])); }, []);
  if (!rows || rows.length === 0) return null;
  return (
    <Card className="overflow-hidden">
      <CardHeader title="SSL certificates" description="Checked daily from Launchpad. Let's Encrypt renews at 30 days left." />
      <ul className="divide-y divide-slate-100">
        {rows.slice(0, 8).map((c) => (
          <li key={`${c.deployment_id}-${c.site_name}`}>
            <Link href={`/deployments/${c.deployment_id}`} className="flex flex-wrap items-center gap-3 px-6 py-3 hover:bg-slate-50" title={c.detail}>
              <Lock className="size-4 text-slate-400" />
              <span className="min-w-0 flex-1 truncate font-mono text-sm">{c.site_name}</span>
              <span className="text-xs text-slate-500">{c.client_name}</span>
              <span className="w-20 text-right text-sm tabular-nums">{c.days_left !== null ? `${Math.round(c.days_left)} days` : "-"}</span>
              <Badge tone={RENEWAL_TONE[c.renewal]}>{RENEWAL_LABEL[c.renewal]}</Badge>
            </Link>
          </li>
        ))}
      </ul>
      {rows.length > 8 && <div className="px-6 py-2 text-xs text-slate-500"><RefreshCw className="mr-1 inline size-3" />{rows.length - 8} more</div>}
    </Card>
  );
}
