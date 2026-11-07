"use client";

import { ArrowLeft, Eye, Plus, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { Alert, Button, Card, CardHeader, Field, Input, PageHeader, Select, Spinner } from "@/components/ui";
import { ApiError, clientsApi, existingApi, projectsApi } from "@/lib/api";
import type { Client, ExistingServerInput, Project, ServerRole } from "@/lib/types";

const ROLES: ServerRole[] = ["web", "app", "db"];
const blankServer = (): ExistingServerInput => ({ hostname: "", public_ip: "", private_ip: "", ssh_port: 22, ssh_user: "ubuntu", roles: ["web", "app", "db"] });

function NewExistingSetup() {
  const router = useRouter();
  const params = useSearchParams();
  const [clients, setClients] = useState<Client[] | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [clientId, setClientId] = useState(params.get("client") ?? "");
  const [projectId, setProjectId] = useState(params.get("project") ?? "");
  const [stageId, setStageId] = useState(params.get("stage") ?? "");
  const [name, setName] = useState("");
  const [site, setSite] = useState("");
  const [benchUser, setBenchUser] = useState("");
  const [benchPath, setBenchPath] = useState("");
  const [frequency, setFrequency] = useState("daily");
  const [servers, setServers] = useState<ExistingServerInput[]>([blankServer()]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [issues, setIssues] = useState<string[]>([]);

  useEffect(() => {
    clientsApi.list().then(setClients).catch(() => setClients([]));
  }, []);
  useEffect(() => {
    if (!clientId) return setProjects([]);
    projectsApi.list(clientId).then(setProjects).catch(() => setProjects([]));
  }, [clientId]);

  const project = projects.find((p) => p.id === projectId);
  const setServer = (i: number, patch: Partial<ExistingServerInput>) => setServers((all) => all.map((s, j) => (j === i ? { ...s, ...patch } : s)));

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setIssues([]);
    try {
      const dep = await existingApi.create({
        client_id: clientId, project_id: projectId, stage_id: stageId, name, site_name: site,
        bench_user: benchUser || null, bench_path: benchPath || null, backup_frequency: frequency,
        servers: servers.map((s) => ({ ...s, public_ip: s.public_ip || null, private_ip: s.private_ip || null })),
      });
      router.push(`/deployments/${dep.id}`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save");
      if (err instanceof ApiError && err.status === 422) setIssues([err.message]);
      setSaving(false);
    }
  }

  if (!clients) return <Spinner />;

  return (
    <>
      <Link href="/existing" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Existing setups
      </Link>
      <PageHeader title="Add an existing setup" description="A client site that's already running. Launchpad will monitor it and change nothing else." />

      <Alert tone="success" className="mb-6" title="Safe for running sites">
        <span className="flex gap-2">
          <ShieldCheck className="mt-0.5 size-4 shrink-0" />
          Saving only records the servers. Next you run a read-only scan, then approve a plan that installs just the monitoring
          agent. Launchpad never runs install steps here and never asks for the database or Administrator passwords.
        </span>
      </Alert>

      <form onSubmit={submit} className="space-y-6">
        <Card className="p-6">
          <div className="grid gap-4 sm:grid-cols-3">
            <Field label="Client">
              <Select value={clientId} onChange={(e) => { setClientId(e.target.value); setProjectId(""); setStageId(""); }} required>
                <option value="">Pick a client</option>
                {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </Select>
            </Field>
            <Field label="Project" hint={clientId && projects.length === 0 ? <>No projects yet. <Link className="underline" href={`/clients/${clientId}`}>Create one</Link></> : undefined}>
              <Select value={projectId} onChange={(e) => { setProjectId(e.target.value); setStageId(""); }} required disabled={!clientId}>
                <option value="">Pick a project</option>
                {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </Select>
            </Field>
            <Field label="Stage">
              <Select value={stageId} onChange={(e) => setStageId(e.target.value)} required disabled={!project}>
                <option value="">Pick a stage</option>
                {project?.stages.map((s) => <option key={s.id} value={s.id}>{s.name}{s.is_production ? " (production)" : ""}</option>)}
              </Select>
            </Field>
            <Field label="Name">
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Acme live ERP" required minLength={2} />
            </Field>
            <Field label="Main site" hint="All sites on the bench are monitored">
              <Input value={site} onChange={(e) => setSite(e.target.value)} placeholder="erp.acme.com" className="font-mono" required />
            </Field>
            <Field label="Backups run" hint="Used to judge whether backups are late">
              <Select value={frequency} onChange={(e) => setFrequency(e.target.value)}>
                <option value="twice_daily">Twice a day</option>
                <option value="daily">Daily</option>
                <option value="weekly">Weekly</option>
              </Select>
            </Field>
            <Field label="Bench user" hint="Blank: found by the scan">
              <Input value={benchUser} onChange={(e) => setBenchUser(e.target.value)} placeholder="frappe" className="font-mono" />
            </Field>
            <Field label="Bench path" hint="Blank: found by the scan (if there's only one)" className="sm:col-span-2">
              <Input value={benchPath} onChange={(e) => setBenchPath(e.target.value)} placeholder="/home/frappe/frappe-bench" className="font-mono" />
            </Field>
          </div>
        </Card>

        <Card>
          <CardHeader
            title="Servers"
            description="Add the client's Launchpad SSH key (client page) to each server's authorized_keys for this user. It needs passwordless sudo to install the agent."
            action={
              <Button type="button" size="sm" variant="secondary" onClick={() => setServers((s) => [...s, { ...blankServer(), roles: ["app"] }])}>
                <Plus className="size-4" /> Add server
              </Button>
            }
          />
          <div className="divide-y divide-slate-100">
            {servers.map((s, i) => (
              <div key={i} className="grid gap-3 px-6 py-4 sm:grid-cols-6">
                <Field label="Hostname" className="sm:col-span-2">
                  <Input value={s.hostname} onChange={(e) => setServer(i, { hostname: e.target.value })} placeholder="acme-erp" className="font-mono" required />
                </Field>
                <Field label="Public IP">
                  <Input value={s.public_ip} onChange={(e) => setServer(i, { public_ip: e.target.value })} className="font-mono" />
                </Field>
                <Field label="Private IP">
                  <Input value={s.private_ip} onChange={(e) => setServer(i, { private_ip: e.target.value })} className="font-mono" />
                </Field>
                <Field label="SSH user">
                  <Input value={s.ssh_user} onChange={(e) => setServer(i, { ssh_user: e.target.value })} className="font-mono" required />
                </Field>
                <Field label="SSH port">
                  <Input type="number" value={s.ssh_port} onChange={(e) => setServer(i, { ssh_port: Number(e.target.value) || 22 })} />
                </Field>
                <div className="flex flex-wrap items-center gap-4 sm:col-span-6">
                  <span className="text-sm font-medium text-slate-700">Runs</span>
                  {ROLES.map((r) => (
                    <label key={r} className="flex items-center gap-1.5 text-sm">
                      <input
                        type="checkbox"
                        checked={s.roles.includes(r)}
                        onChange={(e) => setServer(i, { roles: e.target.checked ? ROLES.filter((x) => x === r || s.roles.includes(x)) : s.roles.filter((x) => x !== r) })}
                      />
                      {r === "web" ? "nginx (web)" : r === "app" ? "bench (app)" : "MariaDB (db)"}
                    </label>
                  ))}
                  {servers.length > 1 && (
                    <Button type="button" size="sm" variant="ghost" className="ml-auto" onClick={() => setServers((all) => all.filter((_, j) => j !== i))}>
                      <Trash2 className="size-4" /> Remove
                    </Button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </Card>

        {error && <Alert tone="error">{issues.length ? issues.join("; ") : error}</Alert>}
        <div className="flex justify-end">
          <Button type="submit" loading={saving}>
            <Eye className="size-4" /> Save existing setup
          </Button>
        </div>
      </form>
    </>
  );
}

export default function NewExistingSetupPage() {
  return (
    <Suspense fallback={<Spinner />}>
      <NewExistingSetup />
    </Suspense>
  );
}
