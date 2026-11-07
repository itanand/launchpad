"use client";

import { ArrowRight, Eye, FolderGit2, Plus, Rocket, Trash2 } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { StatusBadge } from "@/components/brand";
import { ExistingStatusBadge, MonitorOnlyBadge } from "@/components/ExistingSetup";
import { useUser } from "@/components/UserProvider";
import { Alert, Badge, Button, Card, CardHeader, EmptyState, Input, LinkButton } from "@/components/ui";
import { ApiError, projectsApi } from "@/lib/api";
import type { DeploymentSummary, Project } from "@/lib/types";

function SetupRow({ d }: { d: DeploymentSummary }) {
  return (
    <Link href={`/deployments/${d.id}`} className="flex items-center gap-3 rounded-lg px-3 py-2 text-sm hover:bg-slate-50">
      {d.kind === "existing" ? <Eye className="size-4 text-slate-400" /> : <Rocket className="size-4 text-slate-400" />}
      <span className="min-w-0 flex-1 truncate font-mono">{d.site_name}</span>
      {d.kind === "existing" ? <MonitorOnlyBadge /> : null}
      {d.kind === "existing" ? <ExistingStatusBadge status={d.status} /> : <StatusBadge status={d.status} />}
      <ArrowRight className="size-4 text-slate-300" />
    </Link>
  );
}

/** Projects inside a client, their stages (Production, UAT, ...) and the setups in each stage. */
export function ProjectsPanel({ clientId, deployments }: { clientId: string; deployments: DeploymentSummary[] }) {
  const user = useUser();
  const isAdmin = user?.role === "admin";
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [name, setName] = useState("");
  const [stageName, setStageName] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    projectsApi.list(clientId).then(setProjects).catch(() => setProjects([]));
  }, [clientId]);
  useEffect(load, [load]);

  async function act(key: string, fn: () => Promise<unknown>, confirmText?: string) {
    if (confirmText && !confirm(confirmText)) return;
    setBusy(key);
    setError(null);
    try {
      await fn();
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't work");
    } finally {
      setBusy(null);
    }
  }

  const unassigned = deployments.filter((d) => !d.project_id);

  return (
    <Card>
      <CardHeader
        title="Projects"
        description="Group this client's work into projects, each with stages such as Production, UAT, Staging and Development."
      />
      <div className="space-y-4 px-6 pb-6">
        {error && <Alert tone="error">{error}</Alert>}
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim()) act("create", () => projectsApi.create(clientId, { name: name.trim() }).then(() => setName("")));
          }}
        >
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="New project, e.g. ERPNext rollout" />
          <Button type="submit" loading={busy === "create"} disabled={name.trim().length < 2}>
            <Plus className="size-4" /> Add project
          </Button>
        </form>

        {projects && projects.length === 0 && (
          <EmptyState icon={FolderGit2} title="No projects yet" description="New projects start with Production, UAT, Staging and Development stages." />
        )}

        {projects?.map((p) => (
          <div key={p.id} className="rounded-xl ring-1 ring-slate-200">
            <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 px-4 py-3">
              <FolderGit2 className="size-4 text-brand-600" />
              <span className="font-semibold">{p.name}</span>
              <span className="text-sm text-slate-500">{p.setup_count} setup{p.setup_count === 1 ? "" : "s"}</span>
              <div className="ml-auto flex gap-2">
                <LinkButton size="sm" variant="secondary" href={`/existing/new?client=${clientId}&project=${p.id}`}>
                  <Eye className="size-4" /> Add existing setup
                </LinkButton>
                {p.setup_count === 0 && (
                  <Button size="sm" variant="ghost" loading={busy === `del-${p.id}`}
                    onClick={() => act(`del-${p.id}`, () => projectsApi.remove(p.id), `Delete the project ${p.name}?`)}>
                    <Trash2 className="size-4" />
                  </Button>
                )}
              </div>
            </div>
            <div className="divide-y divide-slate-100">
              {p.stages.map((s) => {
                const setups = deployments.filter((d) => d.stage_id === s.id);
                return (
                  <div key={s.id} className="px-4 py-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium">{s.name}</span>
                      {s.is_production && <Badge tone="red">production</Badge>}
                      <div className="ml-auto flex items-center gap-1">
                        <Link href={`/existing/new?client=${clientId}&project=${p.id}&stage=${s.id}`} className="text-xs font-medium text-brand-700 hover:underline">
                          + existing setup
                        </Link>
                        {isAdmin && (
                          <Button size="sm" variant="ghost" loading={busy === `prod-${s.id}`}
                            onClick={() => act(`prod-${s.id}`, () => projectsApi.updateStage(s.id, { is_production: !s.is_production }),
                              s.is_production ? `Mark ${s.name} as not production? Engineers could then approve runs on its servers.` : undefined)}>
                            <span className="text-xs">{s.is_production ? "Unmark production" : "Mark production"}</span>
                          </Button>
                        )}
                        {setups.length === 0 && (!s.is_production || isAdmin) && (
                          <Button size="sm" variant="ghost" loading={busy === `rm-${s.id}`}
                            onClick={() => act(`rm-${s.id}`, () => projectsApi.removeStage(s.id), `Remove the ${s.name} stage?`)}>
                            <Trash2 className="size-3.5" />
                          </Button>
                        )}
                      </div>
                    </div>
                    {setups.length > 0 ? (
                      <div className="mt-1">{setups.map((d) => <SetupRow key={d.id} d={d} />)}</div>
                    ) : (
                      <p className="mt-1 text-xs text-slate-400">Nothing in this stage yet</p>
                    )}
                  </div>
                );
              })}
              <form
                className="flex gap-2 px-4 py-3"
                onSubmit={(e) => {
                  e.preventDefault();
                  const n = (stageName[p.id] ?? "").trim();
                  if (n) act(`stage-${p.id}`, () => projectsApi.addStage(p.id, { name: n, is_production: false }).then(() => setStageName((m) => ({ ...m, [p.id]: "" }))));
                }}
              >
                <Input value={stageName[p.id] ?? ""} onChange={(e) => setStageName((m) => ({ ...m, [p.id]: e.target.value }))} placeholder="Add a stage, e.g. Training" />
                <Button type="submit" size="sm" variant="secondary" loading={busy === `stage-${p.id}`} disabled={!(stageName[p.id] ?? "").trim()}>
                  <Plus className="size-4" /> Stage
                </Button>
              </form>
            </div>
          </div>
        ))}

        {unassigned.length > 0 && projects && projects.length > 0 && (
          <div className="rounded-xl bg-slate-50 p-4">
            <div className="text-sm font-medium text-slate-600">Not in a project yet</div>
            <p className="text-xs text-slate-500">Open one and pick its project and stage.</p>
            <div className="mt-2">{unassigned.map((d) => <SetupRow key={d.id} d={d} />)}</div>
          </div>
        )}
      </div>
    </Card>
  );
}
