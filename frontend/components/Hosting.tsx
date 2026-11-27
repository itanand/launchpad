"use client";

import { Eye, EyeOff, Plus, Server as ServerIcon, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { RunStatusBadge } from "@/components/runs";
import { Alert, Badge, Button, Card, CardHeader, Field, Input, Select, Textarea, Toggle, formatDate } from "@/components/ui";
import { ApiError, clientsApi, hostingApi, iacApi, projectsApi, runsApi } from "@/lib/api";
import type { AppInput, AppState, Client, HostedApp, HostingMeta, HostingPlatform, HostingSetup, InfraStackSummary, Project, RunSummary } from "@/lib/types";

const msg = (e: unknown, fallback = "Something went wrong") => (e instanceof ApiError ? e.message : fallback);

// ---------------------------------------------------------------- health

export function AppHealth({ status, state }: { status: string; state: AppState | null }) {
  if (status === "new") return <Badge tone="slate">not deployed</Badge>;
  if (status === "deploying") return <Badge tone="amber">deploying</Badge>;
  if (status === "stopped") return <Badge tone="slate" dot>stopped</Badge>;
  if (status === "failed") return <Badge tone="red" dot>failed</Badge>;
  if (status === "removed") return <Badge tone="slate">removed</Badge>;
  if (!state) return <Badge tone="green" dot>live</Badge>;
  const stale = Date.now() - new Date(state.collected_at).getTime() > 20 * 60 * 1000;
  if (stale) return <Badge tone="slate" dot>live · no recent data</Badge>;
  if (!state.running) return <Badge tone="red" dot>down · not running</Badge>;
  if (state.healthy === false) return <Badge tone="red" dot>down · {state.http_status ?? "no answer"}</Badge>;
  return <Badge tone="green" dot>healthy</Badge>;
}

export function Usage({ state, memoryMb }: { state: AppState | null; memoryMb?: number }) {
  if (!state || !state.running) return null;
  return (
    <span className="text-xs tabular-nums text-slate-500">
      CPU {state.cpu_pct?.toFixed(1) ?? "?"}% · RAM {state.mem_mb?.toFixed(0) ?? "?"}{memoryMb ? ` / ${memoryMb}` : ""} MB
      {state.restarts ? ` · ${state.restarts} restarts` : ""}
    </span>
  );
}

// ---------------------------------------------------------------- new hosting setup

type ServerRow = { hostname: string; public_ip: string; private_ip: string; ssh_user: string; ssh_port: number; vcpu: string; ram_gb: string; disk_gb: string; monthly_cost_usd: string };
const emptyServer = (): ServerRow => ({ hostname: "", public_ip: "", private_ip: "", ssh_user: "ubuntu", ssh_port: 22, vcpu: "", ram_gb: "", disk_gb: "", monthly_cost_usd: "" });

export function SetupForm({ onDone }: { onDone?: () => void }) {
  const router = useRouter();
  const [clients, setClients] = useState<Client[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [clientId, setClientId] = useState("");
  const [projectId, setProjectId] = useState("");
  const [stageId, setStageId] = useState("");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [servers, setServers] = useState<ServerRow[]>([emptyServer()]);
  const [stacks, setStacks] = useState<InfraStackSummary[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { clientsApi.list().then(setClients).catch(() => setClients([])); }, []);
  useEffect(() => {
    setProjects([]); setProjectId(""); setStageId(""); setStacks([]);
    if (clientId) {
      projectsApi.list(clientId).then(setProjects).catch(() => setProjects([]));
      iacApi.stacks(clientId).then((s) => setStacks(s.filter((x) => x.status === "applied"))).catch(() => setStacks([]));
    }
  }, [clientId]);

  async function fromStack(stackId: string) {
    if (!stackId) return;
    setError(null);
    try {
      const pre = await iacApi.deploymentPrefill(stackId);
      const rows = ((pre.data.servers ?? []) as Record<string, unknown>[]).map((s) => ({
        ...emptyServer(), hostname: String(s.hostname ?? ""), public_ip: String(s.public_ip ?? ""), private_ip: String(s.private_ip ?? ""),
        ssh_user: String(s.ssh_user ?? "ubuntu"), vcpu: String(s.vcpu ?? ""), ram_gb: String(s.ram_gb ?? ""), disk_gb: String(s.disk_gb ?? ""),
      }));
      if (rows.length) setServers(rows);
    } catch (e) {
      setError(msg(e));
    }
  }
  const project = projects.find((p) => p.id === projectId);

  const num = (v: string) => (v.trim() ? Number(v) : null);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      const setup = await hostingApi.createSetup({
        client_id: clientId, project_id: projectId, stage_id: stageId, name, acme_email: email || null,
        servers: servers.map((s) => ({
          hostname: s.hostname, public_ip: s.public_ip || null, private_ip: s.private_ip || null, ssh_user: s.ssh_user,
          ssh_port: s.ssh_port, roles: ["hosting"], vcpu: num(s.vcpu), ram_gb: num(s.ram_gb), disk_gb: num(s.disk_gb),
          monthly_cost_usd: num(s.monthly_cost_usd),
        })),
      });
      onDone?.();
      router.push(`/hosting/setups/${setup.id}`);
    } catch (err) {
      setError(msg(err)); setBusy(false);
    }
  }
  const set = (i: number, k: keyof ServerRow, v: string | number) => setServers(servers.map((s, j) => (j === i ? { ...s, [k]: v } : s)));

  return (
    <Card>
      <CardHeader title="New hosting setup" description="Hosting servers run web apps only: never a Frappe bench. Nothing runs on them until you approve Prepare." />
      <form onSubmit={submit} className="space-y-5 px-6 py-5">
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Client">
            <Select value={clientId} onChange={(e) => setClientId(e.target.value)} required>
              <option value="">Pick a client</option>
              {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </Select>
          </Field>
          <Field label="Project" hint={clientId && !projects.length ? "Create a project on the client page first." : undefined}>
            <Select value={projectId} onChange={(e) => { setProjectId(e.target.value); setStageId(""); }} required disabled={!projects.length}>
              <option value="">Pick a project</option>
              {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </Select>
          </Field>
          <Field label="Stage" hint="Production stages: deploys need an admin's approval.">
            <Select value={stageId} onChange={(e) => setStageId(e.target.value)} required disabled={!project}>
              <option value="">Pick a stage</option>
              {project?.stages.map((s) => <option key={s.id} value={s.id}>{s.name}{s.is_production ? " (production)" : ""}</option>)}
            </Select>
          </Field>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="acme-web-staging" required minLength={2} /></Field>
          <Field label="Let's Encrypt e-mail" hint="Certificate expiry notices go here."><Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="ops@client.com" /></Field>
        </div>
        <div>
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <span className="text-sm font-medium text-slate-700">Servers (Ubuntu 22.04 or 24.04, the client&apos;s SSH key in authorized_keys)</span>
            {stacks.length > 0 && (
              <Select className="w-auto" defaultValue="" onChange={(e) => fromStack(e.target.value)} title="Use servers built by a Terraform stack (Infrastructure). A Tier 1 stack's server already allows 80/443.">
                <option value="">Fill from a Terraform stack…</option>
                {stacks.map((s) => <option key={s.id} value={s.id}>{s.name} (Tier {s.tier}, {s.provider})</option>)}
              </Select>
            )}
          </div>
          <div className="space-y-3">
            {servers.map((s, i) => (
              <div key={i} className="grid gap-2 rounded-xl bg-slate-50 p-3 sm:grid-cols-9">
                <Input className="sm:col-span-2" placeholder="hostname" value={s.hostname} onChange={(e) => set(i, "hostname", e.target.value)} required />
                <Input className="sm:col-span-2" placeholder="public IP" value={s.public_ip} onChange={(e) => set(i, "public_ip", e.target.value)} />
                <Input placeholder="SSH user" value={s.ssh_user} onChange={(e) => set(i, "ssh_user", e.target.value)} />
                <Input placeholder="vCPU" value={s.vcpu} onChange={(e) => set(i, "vcpu", e.target.value)} />
                <Input placeholder="RAM GB" value={s.ram_gb} onChange={(e) => set(i, "ram_gb", e.target.value)} />
                <Input placeholder="$/month" value={s.monthly_cost_usd} onChange={(e) => set(i, "monthly_cost_usd", e.target.value)} />
                <Button type="button" variant="ghost" onClick={() => setServers(servers.filter((_, j) => j !== i))} disabled={servers.length === 1}><Trash2 className="size-4" /></Button>
              </div>
            ))}
          </div>
          <Button type="button" variant="ghost" size="sm" className="mt-2" onClick={() => setServers([...servers, emptyServer()])}><Plus className="size-4" /> Another server</Button>
        </div>
        {error && <Alert tone="error">{error}</Alert>}
        <div className="flex justify-end gap-2">
          {onDone && <Button type="button" variant="secondary" onClick={onDone}>Cancel</Button>}
          <Button type="submit" loading={busy}><ServerIcon className="size-4" /> Create setup</Button>
        </div>
      </form>
    </Card>
  );
}

// ---------------------------------------------------------------- prepare (plan -> approve -> execute)

export function PrepareCard({ setup, onChange }: { setup: HostingSetup; onChange?: () => void }) {
  const router = useRouter();
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { runsApi.forDeployment(setup.id).then(setRuns).catch(() => setRuns([])); }, [setup.id]);
  const prep = (runs ?? []).filter((r) => ["preflight", "plan", "execute"].includes(r.kind)).slice(0, 5);
  const preflightOk = ["preflight_passed", "planned", "succeeded", "failed"].includes(setup.status);

  async function go(kind: "preflight" | "plan") {
    setBusy(true); setError(null);
    try {
      const run = kind === "preflight" ? await runsApi.startPreflight(setup.id) : await runsApi.startPlan(setup.id);
      onChange?.();
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(msg(e)); setBusy(false);
    }
  }
  return (
    <Card>
      <CardHeader title={setup.ready ? "Prepared" : "Prepare the servers"}
        description="Installs Docker, Caddy (automatic HTTPS), the firewall (SSH, 80, 443 only), image clean-up, add-on backups and the Launchpad agent. Preflight -> plan (dry run) -> approval -> run. Running it again is safe." />
      <div className="space-y-3 px-6 py-4">
        {prep.length > 0 && (
          <ul className="space-y-1 text-sm">
            {prep.map((r) => (
              <li key={r.id}>
                <Link href={`/runs/${r.id}`} className="flex items-center gap-2 hover:text-brand-600">
                  <RunStatusBadge status={r.status} />
                  <span>{({ preflight: "Preflight", plan: "Plan", execute: "Prepare" } as Record<string, string>)[r.kind]}</span>
                  <span className="ml-auto text-xs text-slate-400">{formatDate(r.created_at)}</span>
                </Link>
              </li>
            ))}
          </ul>
        )}
        {error && <Alert tone="error">{error}</Alert>}
        <div className="grid grid-cols-2 gap-2">
          <Button variant="secondary" onClick={() => go("preflight")} loading={busy}>Run preflight</Button>
          <Button onClick={() => go("plan")} loading={busy} disabled={!preflightOk}>{setup.ready ? "Plan again" : "Plan prepare"}</Button>
        </div>
        {!preflightOk && <p className="text-xs text-slate-500">Run preflight first: SSH, Ubuntu version, sudo, ports 80/443 free.</p>}
      </div>
    </Card>
  );
}

// ---------------------------------------------------------------- app form

export const blankApp = (serverId = ""): AppInput => ({
  server_id: serverId, name: "", repo_url: "", branch: "main", platform: "nextjs", root_dir: "", install_command: null,
  build_command: null, start_command: null, output_dir: null, runtime_version: null, container_port: null, domains: [],
  cpu_limit: 1, memory_mb: 512, health_path: "/", auto_deploy: false, previews_enabled: false, preview_domain: null,
  code_checks: true, dast_enabled: false,
});

export function appToInput(a: HostedApp): AppInput {
  return {
    name: a.name, repo_url: a.repo_url, branch: a.branch, platform: a.platform, root_dir: a.root_dir,
    install_command: a.install_command, build_command: a.build_command, start_command: a.start_command,
    output_dir: a.output_dir, runtime_version: a.runtime_version, container_port: a.container_port, domains: a.domains,
    cpu_limit: a.cpu_limit, memory_mb: a.memory_mb, health_path: a.health_path, auto_deploy: a.auto_deploy,
    previews_enabled: a.previews_enabled, preview_domain: a.preview_domain,
    code_checks: a.code_checks, dast_enabled: a.dast_enabled,
  };
}

export function AppForm({ setup, initial, appId, onSaved, onCancel }: {
  setup?: HostingSetup; initial: AppInput; appId?: string; onSaved: (a: HostedApp) => void; onCancel?: () => void;
}) {
  const [meta, setMeta] = useState<HostingMeta | null>(null);
  const [f, setF] = useState<AppInput>(initial);
  const [domains, setDomains] = useState(initial.domains.join(", "));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { hostingApi.meta().then(setMeta).catch(() => setMeta(null)); }, []);
  const preset = meta?.platforms.find((p) => p.key === f.platform);
  const set = <K extends keyof AppInput>(k: K, v: AppInput[K]) => setF({ ...f, [k]: v });
  const text = (v: string) => (v.trim() ? v : null);
  const versions = preset?.runtime === "node" ? meta?.node_versions : preset?.runtime === "python" ? meta?.python_versions : null;
  const defaultVersion = preset?.runtime === "node" ? meta?.node_default : meta?.python_default;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError(null);
    const body = { ...f, domains: domains.split(/[\s,]+/).filter(Boolean) };
    try {
      onSaved(appId ? await hostingApi.updateApp(appId, body) : await hostingApi.createApp(setup!.id, body));
    } catch (err) {
      setError(msg(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="space-y-5">
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Name" hint="Lowercase, digits, hyphens. Fixed after the first deploy.">
          <Input value={f.name} onChange={(e) => set("name", e.target.value)} placeholder="shop" required />
        </Field>
        <Field label="Platform" hint={preset?.help}>
          <Select value={f.platform} onChange={(e) => setF({ ...f, platform: e.target.value as HostingPlatform, runtime_version: null, container_port: null })}>
            {meta?.platforms.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
          </Select>
        </Field>
        {setup && !appId ? (
          <Field label="Server">
            <Select value={f.server_id} onChange={(e) => set("server_id", e.target.value)} required>
              {setup.servers.map((s) => <option key={s.id} value={s.id}>{s.hostname}</option>)}
            </Select>
          </Field>
        ) : versions ? (
          <Field label={preset?.runtime === "node" ? "Node.js version" : "Python version"}>
            <Select value={f.runtime_version ?? ""} onChange={(e) => set("runtime_version", e.target.value || null)}>
              <option value="">Default ({defaultVersion})</option>
              {versions.map((v) => <option key={v} value={v}>{v}</option>)}
            </Select>
          </Field>
        ) : <div />}
      </div>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Git repository" className="sm:col-span-2" hint="https://… for public repos; git@host:org/repo.git for private ones (add the client's deploy key to the repo).">
          <Input value={f.repo_url} onChange={(e) => set("repo_url", e.target.value)} placeholder="https://github.com/acme/shop.git" required />
        </Field>
        <Field label="Branch"><Input value={f.branch} onChange={(e) => set("branch", e.target.value)} required /></Field>
      </div>
      <Field label="Domains" hint="Comma-separated. Point an A record for each at the server; Caddy gets the certificates.">
        <Input value={domains} onChange={(e) => setDomains(e.target.value)} placeholder="shop.acme.com, www.shop.acme.com" required />
      </Field>
      {setup && !appId && versions && (
        <Field label={preset?.runtime === "node" ? "Node.js version" : "Python version"}>
          <Select value={f.runtime_version ?? ""} onChange={(e) => set("runtime_version", e.target.value || null)}>
            <option value="">Default ({defaultVersion})</option>
            {versions.map((v) => <option key={v} value={v}>{v}</option>)}
          </Select>
        </Field>
      )}
      {f.platform !== "dockerfile" && (
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Install command" hint={preset?.install ? "Blank = detect npm / yarn / pnpm or pip from the lock file." : undefined}>
            <Input value={f.install_command ?? ""} onChange={(e) => set("install_command", text(e.target.value))} placeholder={preset?.install ? "auto" : "none"} />
          </Field>
          <Field label="Build command">
            <Input value={f.build_command ?? ""} onChange={(e) => set("build_command", text(e.target.value))} placeholder={preset?.build ?? "none"} />
          </Field>
          {(f.platform === "nextjs" || f.platform === "node" || f.platform === "python") && (
            <Field label="Start command" hint={`Runs in the container; listen on $PORT (${f.container_port ?? preset?.port}).`}>
              <Input value={f.start_command ?? ""} onChange={(e) => set("start_command", text(e.target.value))} placeholder={preset?.start ?? 'uvicorn main:app --host 0.0.0.0 --port "$PORT"'} required={preset?.needs_start} />
            </Field>
          )}
          {(f.platform === "static" || f.platform === "react") && (
            <Field label="Output folder" hint="Where the built (or plain) files are, inside the root directory.">
              <Input value={f.output_dir ?? ""} onChange={(e) => set("output_dir", text(e.target.value))} placeholder={preset?.output || "."} />
            </Field>
          )}
        </div>
      )}
      <div className="grid gap-4 sm:grid-cols-5">
        <Field label="Root directory" hint="For monorepos."><Input value={f.root_dir} onChange={(e) => set("root_dir", e.target.value)} placeholder="(repo root)" /></Field>
        <Field label="Internal port"><Input type="number" value={f.container_port ?? ""} onChange={(e) => set("container_port", e.target.value ? Number(e.target.value) : null)} placeholder={String(preset?.port ?? "")} /></Field>
        <Field label="Health check path"><Input value={f.health_path} onChange={(e) => set("health_path", e.target.value)} /></Field>
        <Field label="CPU limit"><Input type="number" step="0.1" min="0.1" value={f.cpu_limit} onChange={(e) => set("cpu_limit", Number(e.target.value))} /></Field>
        <Field label="Memory (MB)"><Input type="number" min="64" value={f.memory_mb} onChange={(e) => set("memory_mb", Number(e.target.value))} /></Field>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <Toggle checked={f.auto_deploy} onChange={(v) => set("auto_deploy", v)} label="Deploy on push" description="With the webhook set up: a push to the branch deploys (production still waits for an admin)." />
        <Toggle checked={f.previews_enabled} onChange={(v) => set("previews_enabled", v)} label="Preview deployments" description="Pull/merge requests get their own URL. Non-production stages only." />
        <Toggle checked={f.code_checks} onChange={(v) => set("code_checks", v)} label="Code checks on every deploy" description="Secrets, code, dependencies, Dockerfile and the image (with an SBOM), on the server before and after the build. Never blocks a deploy." />
        <Toggle checked={f.dast_enabled} onChange={(v) => set("dast_enabled", v)} label="Passive DAST after deploys" description="OWASP ZAP baseline of the app's URL after each deploy (reads responses only). Production: only when an admin starts it." />
      </div>
      {f.previews_enabled && (
        <Field label="Preview domain" hint="Point a wildcard DNS record (*.preview.acme.com) at the server.">
          <Input value={f.preview_domain ?? ""} onChange={(e) => set("preview_domain", text(e.target.value))} placeholder="preview.acme.com" required />
        </Field>
      )}
      {error && <Alert tone="error">{error}</Alert>}
      <div className="flex justify-end gap-2">
        {onCancel && <Button type="button" variant="secondary" onClick={onCancel}>Cancel</Button>}
        <Button type="submit" loading={busy}>{appId ? "Save settings" : "Create app"}</Button>
      </div>
    </form>
  );
}

// ---------------------------------------------------------------- environment variables

type EnvRow = { key: string; value: string; build_time: boolean; stored: boolean };

export function EnvEditor({ app, onSaved }: { app: HostedApp; onSaved: () => void }) {
  const [rows, setRows] = useState<EnvRow[]>(app.env.map((e) => ({ key: e.key, value: "", build_time: e.build_time, stored: true })));
  const [dotenv, setDotenv] = useState("");
  const [paste, setPaste] = useState(false);
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  async function save() {
    setBusy(true); setError(null); setSaved(false);
    try {
      const out = await hostingApi.setEnv(app.id, rows.filter((r) => r.key.trim()).map((r) => ({
        key: r.key.trim(), value: r.stored && !r.value ? null : r.value, build_time: r.build_time,
      })), dotenv);
      setRows(out.env.map((e) => ({ key: e.key, value: "", build_time: e.build_time, stored: true })));
      setDotenv(""); setPaste(false); setSaved(true);
      onSaved();
    } catch (e) {
      setError(msg(e));
    } finally {
      setBusy(false);
    }
  }
  const set = (i: number, patch: Partial<EnvRow>) => setRows(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));

  return (
    <div className="space-y-3">
      {app.env_inherited && <Alert tone="info">This preview uses its parent app&apos;s variables until you save its own.</Alert>}
      <p className="text-sm text-slate-500">
        Values are encrypted and never shown again after saving (leave a stored value blank to keep it). Masked in all logs.
        <b> Build-time</b> variables are baked into the build (NEXT_PUBLIC_*, VITE_*): never put secrets there. Changes apply at the next deploy.
      </p>
      <div className="space-y-2">
        {rows.map((r, i) => (
          <div key={i} className="flex flex-wrap items-center gap-2">
            <Input className="w-56 font-mono" value={r.key} onChange={(e) => set(i, { key: e.target.value })} placeholder="NAME" disabled={r.stored} />
            <Input className="min-w-48 flex-1 font-mono" type={show ? "text" : "password"} value={r.value}
              onChange={(e) => set(i, { value: e.target.value })} placeholder={r.stored ? "•••••• (stored, unchanged)" : "value"} autoComplete="off" />
            <label className="flex items-center gap-1.5 text-xs text-slate-600">
              <input type="checkbox" checked={r.build_time} onChange={(e) => set(i, { build_time: e.target.checked })} /> build-time
            </label>
            <Button variant="ghost" size="sm" onClick={() => setRows(rows.filter((_, j) => j !== i))}><Trash2 className="size-4" /></Button>
          </div>
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button variant="ghost" size="sm" onClick={() => setRows([...rows, { key: "", value: "", build_time: false, stored: false }])}><Plus className="size-4" /> Variable</Button>
        <Button variant="ghost" size="sm" onClick={() => setPaste(!paste)}>Paste .env</Button>
        <Button variant="ghost" size="sm" onClick={() => setShow(!show)}>{show ? <EyeOff className="size-4" /> : <Eye className="size-4" />} {show ? "Hide" : "Show"} typed values</Button>
      </div>
      {paste && <Textarea rows={6} className="font-mono text-xs" value={dotenv} onChange={(e) => setDotenv(e.target.value)} placeholder={"API_URL=https://api.example.com\nNEXT_PUBLIC_SITE=https://shop.example.com"} />}
      {error && <Alert tone="error">{error}</Alert>}
      {saved && <Alert tone="success">Saved. Deploy to use the new values.</Alert>}
      <Button onClick={save} loading={busy}>Save variables</Button>
    </div>
  );
}
