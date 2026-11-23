"use client";

import { ArrowLeft, ArrowRight, Eye, FolderGit2, GitBranch, Globe, HeartPulse, Plug, Server as ServerIcon, ShieldCheck, Sparkles, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { EnvBadge } from "@/components/brand";
import { PreflightCard } from "@/components/PreflightCard";
import { SecurityCard } from "@/components/Security";
import { RunStatusBadge, duration, isActive } from "@/components/runs";
import { Alert, Badge, Button, Card, CardHeader, Field, Input, Kbd, Select, formatDate } from "@/components/ui";
import type { BadgeTone } from "@/components/ui";
import { ApiError, deploymentsApi, projectsApi, runsApi } from "@/lib/api";
import type { Deployment, DeploymentStatus, Project, RunSummary } from "@/lib/types";

const EXISTING_STATUS: Record<DeploymentStatus, { label: string; tone: BadgeTone }> = {
  draft: { label: "Not scanned", tone: "slate" },
  validated: { label: "Not scanned", tone: "slate" },
  preflight_passed: { label: "Scanned", tone: "brand" },
  planned: { label: "Agent plan ready", tone: "brand" },
  approved: { label: "Agent install approved", tone: "brand" },
  running: { label: "Installing agent", tone: "amber" },
  succeeded: { label: "Monitored", tone: "green" },
  failed: { label: "Agent install failed", tone: "red" },
};

export function ExistingStatusBadge({ status }: { status: DeploymentStatus }) {
  const s = EXISTING_STATUS[status];
  return (
    <Badge tone={s.tone} dot>
      {s.label}
    </Badge>
  );
}

export function MonitorOnlyBadge() {
  return (
    <Badge tone="slate">
      <Eye className="size-3" /> Monitor only
    </Badge>
  );
}

/** Pick the project and stage a deployment or existing setup belongs to. */
export function StageAssign({ dep, onChange }: { dep: Deployment; onChange: (d: Deployment) => void }) {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [projectId, setProjectId] = useState(dep.project_id ?? "");
  const [stageId, setStageId] = useState(dep.stage_id ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    projectsApi.list(dep.client_id).then(setProjects).catch(() => setProjects([]));
  }, [dep.client_id]);

  const project = projects?.find((p) => p.id === projectId);
  const dirty = projectId !== (dep.project_id ?? "") || stageId !== (dep.stage_id ?? "");

  async function save() {
    setSaving(true);
    setError(null);
    try {
      onChange(await deploymentsApi.assign(dep.id, { project_id: projectId || null, stage_id: stageId || null }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card className="p-6">
      <h3 className="flex items-center gap-2 font-semibold">
        <FolderGit2 className="size-4 text-slate-400" /> Project &amp; stage
      </h3>
      {projects && projects.length === 0 ? (
        <p className="mt-2 text-sm text-slate-500">
          This client has no projects yet.{" "}
          <Link href={`/clients/${dep.client_id}`} className="font-medium text-brand-700 hover:underline">
            Create one
          </Link>
          .
        </p>
      ) : (
        <div className="mt-3 space-y-3">
          <Select value={projectId} onChange={(e) => { setProjectId(e.target.value); setStageId(""); }}>
            <option value="">No project</option>
            {projects?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </Select>
          {project && (
            <Select value={stageId} onChange={(e) => setStageId(e.target.value)}>
              <option value="">No stage</option>
              {project.stages.map((s) => <option key={s.id} value={s.id}>{s.name}{s.is_production ? " (production)" : ""}</option>)}
            </Select>
          )}
          {error && <Alert tone="error">{error}</Alert>}
          {dirty && (
            <Button size="sm" onClick={save} loading={saving} className="w-full">
              Save
            </Button>
          )}
          <p className="text-xs text-slate-500">Production stages need an admin to approve runs.</p>
        </div>
      )}
    </Card>
  );
}

function AgentCard({ dep }: { dep: Deployment }) {
  const router = useRouter();
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    runsApi.forDeployment(dep.id).then(setRuns).catch(() => setRuns([]));
  }, [dep.id, dep.status]);

  const plan = runs?.find((r) => r.kind === "plan");
  const exec = runs?.find((r) => r.kind === "execute");
  const busyRun = runs?.find((r) => r.kind !== "preflight" && isActive(r.status));
  const awaitingApproval = plan && plan.status === "succeeded" && !runs?.some((r) => r.plan_run_id === plan.id);
  const scanned = ["preflight_passed", "planned", "succeeded", "failed"].includes(dep.status);

  async function startPlan() {
    setBusy(true);
    setError(null);
    try {
      const run = await runsApi.startPlan(dep.id);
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
          <Plug className="size-5" />
        </div>
        <div className="min-w-0 flex-1">
          <h3 className="font-semibold">Monitoring agent</h3>
          <p className="mt-0.5 text-sm text-slate-500">
            Adds only the read-only Launchpad agent. Bench, sites, MariaDB, Redis, nginx, supervisor, packages and the firewall stay
            as they are. The plan shows every change first, and nothing happens until someone approves it.
          </p>
        </div>
      </div>
      {(plan || exec) && (
        <div className="space-y-2 px-6 pb-4">
          {[plan && ["Plan", plan], exec && ["Install", exec]].filter(Boolean).map((row) => {
            const [label, run] = row as [string, RunSummary];
            return (
              <Link key={run.id} href={`/runs/${run.id}`} className="flex items-center gap-3 rounded-xl bg-slate-50 px-4 py-3 text-sm ring-1 ring-slate-200 transition hover:ring-brand-300">
                <span className="w-14 text-xs font-medium tracking-wide text-slate-500 uppercase">{label}</span>
                <RunStatusBadge status={run.status} />
                <span className="truncate text-slate-600">
                  {formatDate(run.created_at)}
                  {run.finished_at && <> · {duration(run.started_at, run.finished_at)}</>}
                </span>
                <ArrowRight className="ml-auto size-4 shrink-0 text-slate-300" />
              </Link>
            );
          })}
        </div>
      )}
      <div className="space-y-3 border-t border-slate-100 bg-slate-50/50 px-6 py-4">
        {error && <Alert tone="error">{error}</Alert>}
        {!scanned && <Alert tone="info">Run the scan first. It confirms SSH, sudo and where the bench is.</Alert>}
        {awaitingApproval && (
          <Link
            href={`/runs/${plan!.id}`}
            className="flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-2.5 text-sm font-medium text-white shadow-sm hover:bg-emerald-700"
          >
            Review plan &amp; approve <ArrowRight className="size-4" />
          </Link>
        )}
        <Button variant={awaitingApproval ? "secondary" : "primary"} onClick={startPlan} loading={busy} disabled={!scanned || !!busyRun} className="w-full">
          <GitBranch className="size-4" /> {exec?.status === "succeeded" ? "Plan an agent update" : plan ? "Create a new plan" : "Plan the agent install"}
        </Button>
        {dep.status === "succeeded" && (
          <Link href="/monitoring" className="flex items-center justify-center gap-1.5 text-sm font-medium text-brand-700 hover:underline">
            <HeartPulse className="size-4" /> Open monitoring
          </Link>
        )}
      </div>
    </Card>
  );
}

function BenchSettings({ dep, onChange }: { dep: Deployment; onChange: (d: Deployment) => void }) {
  const [user, setUser] = useState(dep.bench_user ?? "");
  const [path, setPath] = useState(dep.bench_path ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dirty = user !== (dep.bench_user ?? "") || path !== (dep.bench_path ?? "");

  async function save() {
    setSaving(true);
    setError(null);
    try {
      onChange(await deploymentsApi.assign(dep.id, { bench_user: user || null, bench_path: path || null }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card className="p-6">
      <h3 className="font-semibold">Bench to monitor</h3>
      <p className="mt-1 text-sm text-slate-500">Leave blank and the scan picks the bench when the server has only one.</p>
      <div className="mt-4 space-y-3">
        <Field label="Bench user">
          <Input value={user} onChange={(e) => setUser(e.target.value)} placeholder="frappe" className="font-mono" />
        </Field>
        <Field label="Bench path">
          <Input value={path} onChange={(e) => setPath(e.target.value)} placeholder="/home/frappe/frappe-bench" className="font-mono" />
        </Field>
        {error && <Alert tone="error">{error}</Alert>}
        {dirty && (
          <Button size="sm" onClick={save} loading={saving} className="w-full">
            Save (run the scan again afterwards)
          </Button>
        )}
      </div>
    </Card>
  );
}

function DiscoveryPanel({ dep }: { dep: Deployment }) {
  const servers = Object.entries(dep.discovery?.servers ?? {});
  if (!servers.length) {
    return (
      <Card>
        <CardHeader title="What's on the servers" description="Run the scan to see the benches, sites, versions and ports." />
      </Card>
    );
  }
  return (
    <Card>
      <CardHeader title="What's on the servers" description={dep.discovery?.scanned_at ? `Last scan ${formatDate(dep.discovery.scanned_at)}` : undefined} />
      <div className="divide-y divide-slate-100">
        {servers.map(([host, s]) => (
          <div key={host} className="space-y-4 px-6 py-5">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="font-mono font-medium">{host}</span>
              {s.os && <Badge>{s.os}</Badge>}
              {s.python3 && <Badge>Python {s.python3}</Badge>}
              {Object.entries(s.services).filter(([, up]) => up).map(([name]) => <Badge key={name} tone="green">{name}</Badge>)}
            </div>
            {s.benches.length === 0 ? (
              <p className="text-sm text-slate-500">No Frappe bench found.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="min-w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                      <th className="py-2 pr-4">Bench</th>
                      <th className="py-2 pr-4">Frappe</th>
                      <th className="py-2 pr-4">Sites</th>
                      <th className="py-2 pr-4">Apps</th>
                      <th className="py-2 pr-4">Ports</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 align-top">
                    {s.benches.map((b) => (
                      <tr key={b.path}>
                        <td className="py-2 pr-4">
                          <div className="font-mono">{b.path}</div>
                          <div className="text-xs text-slate-500">user {b.user || "?"} · Python {b.python || "?"}</div>
                          {s.monitored_bench === b.path && <Badge tone="brand" className="mt-1">Monitored</Badge>}
                        </td>
                        <td className="py-2 pr-4 font-mono">{b.frappe_version || "?"}</td>
                        <td className="py-2 pr-4 font-mono text-xs">{b.sites.join(", ") || "none"}</td>
                        <td className="py-2 pr-4 text-xs">{b.apps.map((a) => `${a.app} ${a.version}`.trim()).join(", ")}</td>
                        <td className="py-2 pr-4 font-mono text-xs">
                          {Object.entries(b.ports).map(([k, v]) => <div key={k}>{k.replace("_port", "").replace("redis_", "redis ")} {v}</div>)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {s.new_bench && (
              <div className="rounded-xl bg-brand-50/60 p-4 text-sm ring-1 ring-brand-100">
                <div className="flex items-center gap-2 font-medium text-brand-900">
                  <Sparkles className="size-4" /> Free for another setup on this server
                </div>
                <p className="mt-1 text-brand-900/80">
                  Bench <Kbd>{s.new_bench.path}</Kbd> with ports{" "}
                  {Object.entries(s.new_bench.ports).map(([k, v]) => `${k.replace("_port", "").replace("redis_", "redis ")} ${v}`).join(", ")}.
                  Nothing clashes with what&apos;s running now. Installing a second bench alongside a running one is the next step to build.
                </p>
              </div>
            )}
          </div>
        ))}
      </div>
    </Card>
  );
}

export function ExistingSetupView({ dep, reload, onDelete, deleting }: { dep: Deployment; reload: () => void; onDelete: () => void; deleting: boolean }) {
  const [current, setCurrent] = useState(dep);
  useEffect(() => setCurrent(dep), [dep]);

  return (
    <>
      <Link href="/existing" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Existing setups
      </Link>

      <Card className="mb-6 overflow-hidden">
        <div className="relative overflow-hidden bg-slate-950 p-6 text-white sm:p-8">
          <div className="bg-grid absolute inset-0 opacity-40 [mask-image:linear-gradient(to_left,black,transparent)]" />
          <div className="relative flex flex-wrap items-start justify-between gap-6">
            <div>
              <div className="text-sm text-slate-400">
                <Link href={`/clients/${current.client_id}`} className="hover:text-white">{current.client_name}</Link>
                {current.project_name && <> · {current.project_name}</>}
                {current.stage_name && <> · {current.stage_name}</>}
              </div>
              <h1 className="mt-1 flex items-center gap-2 font-mono text-2xl font-semibold">
                <Globe className="size-6 text-brand-300" /> {current.site_name}
              </h1>
              <div className="mt-1 text-sm text-slate-400">{current.name}</div>
              <div className="mt-4 flex flex-wrap gap-2">
                <MonitorOnlyBadge />
                <ExistingStatusBadge status={current.status} />
                {current.frappe_version !== "unknown" && <Badge tone="slate">Frappe {current.frappe_version}</Badge>}
                {current.is_production && <EnvBadge env="production" />}
              </div>
            </div>
            <Button variant="danger" size="sm" onClick={onDelete} loading={deleting}>
              <Trash2 className="size-4" /> Remove
            </Button>
          </div>
        </div>
        <div className="flex items-start gap-3 bg-emerald-50/60 px-6 py-4 text-sm text-emerald-900">
          <ShieldCheck className="mt-0.5 size-4 shrink-0" />
          <span>
            Launchpad didn&apos;t build this setup, so it never runs install steps here. The only things it does on these servers are a
            read-only scan and, after approval, installing the monitoring agent. It holds no database or Administrator passwords for it.
          </span>
        </div>
      </Card>

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Card>
            <CardHeader title="Servers" description={`${current.servers.length} in this setup`} />
            <ul className="divide-y divide-slate-100">
              {current.servers.map((s) => (
                <li key={s.id} className="flex flex-wrap items-center gap-4 px-6 py-4">
                  <div className="grid size-10 place-items-center rounded-xl bg-slate-900 text-white">
                    <ServerIcon className="size-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="font-mono font-medium">{s.hostname}</div>
                    <div className="font-mono text-xs text-slate-500">
                      {s.ssh_user}@{s.public_ip ?? s.private_ip ?? s.hostname}:{s.ssh_port}
                      {s.os_name && <> · {s.os_name} {s.os_version}</>}
                    </div>
                  </div>
                  <div className="flex gap-1.5">{s.roles.map((r) => <Badge key={r} tone="brand">{r}</Badge>)}</div>
                  <EnvBadge env={s.environment} />
                </li>
              ))}
            </ul>
          </Card>
          <DiscoveryPanel dep={current} />
        </div>
        <div className="space-y-6">
          <PreflightCard deploymentId={current.id} onStatusChange={reload} scan />
          <SecurityCard deploymentId={current.id} />
          <AgentCard dep={current} />
          <BenchSettings dep={current} onChange={setCurrent} />
          <StageAssign dep={current} onChange={setCurrent} />
        </div>
      </div>
    </>
  );
}
