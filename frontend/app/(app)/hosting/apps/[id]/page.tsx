"use client";

import { ArrowLeft, Database, ExternalLink, FileText, GitBranch, Play, Power, RotateCcw, RotateCw, Rocket, ShieldCheck, Square, Trash2, Webhook } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useCallback, useEffect, useState } from "react";

import { AppForm, AppHealth, EnvEditor, Usage, appToInput } from "@/components/Hosting";
import { Counts, ShieldScore } from "@/components/Shield";
import { CodeBlock, CopyButton, RunStatusBadge } from "@/components/runs";
import { Alert, Badge, Button, Card, CardHeader, Field, Input, PageHeader, Spinner, Toggle, cx, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, hostingApi, shieldApi } from "@/lib/api";
import type { CodeCheckInfo, HostedApp, Run } from "@/lib/types";

type Tab = "deploys" | "checks" | "variables" | "settings" | "addons" | "git";
const msg = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");

export default function HostedAppPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const user = useUser();
  const [app, setApp] = useState<HostedApp | null>(null);
  const [tab, setTab] = useState<Tab>("deploys");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [branch, setBranch] = useState("");
  const [hook, setHook] = useState<{ url: string; secret: string } | null>(null);
  const [removeName, setRemoveName] = useState("");
  const [removeData, setRemoveData] = useState(false);
  const load = useCallback(() => hostingApi.app(id).then(setApp).catch((e) => setError(msg(e))), [id]);
  useEffect(() => { load(); }, [load]);

  if (!app) return error ? <Alert tone="error">{error}</Alert> : <Spinner />;
  const adminOnly = app.production && user.role !== "admin";
  const deployed = app.active_slot !== null;

  async function go(key: string, fn: () => Promise<Run>) {
    setBusy(key); setError(null);
    try {
      const run = await fn();
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(msg(e)); setBusy(null);
    }
  }
  async function makeHook(rotate: boolean) {
    setBusy("hook"); setError(null);
    try { setHook(await hostingApi.webhook(app!.id, rotate)); load(); } catch (e) { setError(msg(e)); } finally { setBusy(null); }
  }
  async function makeKey() {
    setBusy("key");
    try { await hostingApi.deployKey(app!.client_id); load(); } catch (e) { setError(msg(e)); } finally { setBusy(null); }
  }

  const tabs: [Tab, string][] = [["deploys", "Deploys"], ["checks", "Checks"], ["variables", `Variables (${app.env.length})`], ["settings", "Settings"],
    ["addons", "Add-ons"], ["git", "Git & previews"]];

  return (
    <>
      <Link href={app.parent_app_id ? `/hosting/apps/${app.parent_app_id}` : `/hosting/setups/${app.setup_id}`}
        className="mb-4 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800">
        <ArrowLeft className="size-4" /> {app.parent_app_id ? "Parent app" : app.setup_name}
      </Link>
      <PageHeader
        title={<span className="flex flex-wrap items-center gap-2 font-mono">{app.name}
          <AppHealth status={app.status} state={app.state} />
          {app.preview_key && <Badge tone="sky">preview {app.preview_key}</Badge>}
          {app.production && <Badge tone="red">production</Badge>}</span>}
        description={<span className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span>{app.client_name} · {app.setup_name} ({app.stage_name}) · {app.server}</span>
          {app.domains.map((d) => <a key={d} href={`https://${d}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-brand-600 hover:underline">{d} <ExternalLink className="size-3" /></a>)}
        </span>}
        actions={app.status !== "removed" && (
          <div className="flex items-center gap-2">
            <Input className="w-40" value={branch} onChange={(e) => setBranch(e.target.value)} placeholder={app.branch} />
            <Button onClick={() => go("deploy", () => hostingApi.deploy(app.id, branch))} loading={busy === "deploy"}>
              <Rocket className="size-4" /> {app.production ? "Request deploy" : "Deploy"}
            </Button>
          </div>
        )}
      />
      {error && <Alert tone="error" className="mb-4">{error}</Alert>}
      {app.production && <Alert tone="info" className="mb-4">Production stage: deploys and rollbacks wait for an admin&apos;s approval; restart, stop, start, settings and variables are admin-only.</Alert>}
      {app.needs_deploy_key && !app.deploy_public_key && (
        <Alert tone="warning" className="mb-4">Private repo: create the client&apos;s deploy key on the Git tab and add it to the repo (read-only).</Alert>
      )}
      {app.state && <div className="mb-4"><Usage state={app.state} memoryMb={app.memory_mb} /></div>}

      <div className="mb-4 flex flex-wrap gap-1 border-b border-slate-200">
        {tabs.map(([k, label]) => (
          <button key={k} onClick={() => setTab(k)}
            className={cx("-mb-px border-b-2 px-4 py-2 text-sm font-medium", tab === k ? "border-slate-950 text-brand-700" : "border-transparent text-slate-500 hover:text-slate-800")}>
            {label}
          </button>
        ))}
      </div>

      {tab === "deploys" && (
        <div className="grid gap-6 lg:grid-cols-3">
          <Card className="overflow-hidden lg:col-span-2">
            <CardHeader title="Deploy history" description={`The last ${app.keep_images} live releases stay on the server for one-click rollback.`} />
            {app.releases.length === 0 ? <p className="px-6 py-6 text-sm text-slate-500">Not deployed yet.</p> : (
              <ul className="divide-y divide-slate-100">
                {app.releases.map((r) => (
                  <li key={r.id} className="flex flex-wrap items-center gap-3 px-6 py-3 text-sm">
                    <Badge tone={r.status === "live" ? "green" : r.status === "failed" ? "red" : r.status === "awaiting_approval" ? "violet" : "slate"} dot={r.current}>
                      {r.current ? "live" : r.status.replace("_", " ")}
                    </Badge>
                    {r.kind === "rollback" && <Badge tone="amber">rollback</Badge>}
                    <span className="font-mono">{r.commit_sha ? r.commit_sha.slice(0, 10) : r.image_tag}</span>
                    <span className="text-slate-500"><GitBranch className="inline size-3.5" /> {r.branch}</span>
                    <span className="text-slate-500">{r.trigger === "webhook" ? "webhook" : r.requested_by}</span>
                    <span className="ml-auto text-xs text-slate-400">{formatDate(r.created_at)}</span>
                    {r.run_id && <Link href={`/runs/${r.run_id}`} className="text-xs font-medium text-brand-600">log</Link>}
                    {r.can_rollback && (
                      <Button size="sm" variant="secondary" loading={busy === r.id} onClick={() => go(r.id, () => hostingApi.rollback(app.id, r.id))}>
                        <RotateCcw className="size-3.5" /> Roll back
                      </Button>
                    )}
                    {r.error && <div className="basis-full truncate text-xs text-red-600">{r.error}</div>}
                  </li>
                ))}
              </ul>
            )}
          </Card>
          <div className="space-y-6">
            <Card>
              <CardHeader title="Actions" />
              <div className="grid grid-cols-2 gap-2 px-6 py-4">
                <Button variant="secondary" disabled={!deployed} loading={busy === "logs"} onClick={() => go("logs", () => hostingApi.action(app.id, "logs", { lines: 300 }))}><FileText className="size-4" /> Logs</Button>
                <Button variant="secondary" disabled={!deployed || adminOnly} loading={busy === "restart"} onClick={() => go("restart", () => hostingApi.action(app.id, "restart"))}><RotateCw className="size-4" /> Restart</Button>
                {app.status === "stopped" ? (
                  <Button variant="secondary" disabled={adminOnly} loading={busy === "start"} onClick={() => go("start", () => hostingApi.action(app.id, "start"))}><Play className="size-4" /> Start</Button>
                ) : (
                  <Button variant="secondary" disabled={!deployed || adminOnly} loading={busy === "stop"} onClick={() => confirm("Stop the app? Visitors get an error until it's started again.") && go("stop", () => hostingApi.action(app.id, "stop"))}><Square className="size-4" /> Stop</Button>
                )}
              </div>
            </Card>
            <Card>
              <CardHeader title="Recent runs" />
              <ul className="space-y-1 px-6 py-4 text-sm">
                {app.runs.length === 0 && <li className="text-slate-500">None yet.</li>}
                {app.runs.slice(0, 8).map((r) => (
                  <li key={r.id}>
                    <Link href={`/runs/${r.id}`} className="flex items-center gap-2 hover:text-brand-600">
                      <RunStatusBadge status={r.status} /> <span>{r.action}</span>
                      <span className="ml-auto text-xs text-slate-400">{formatDate(r.created_at)}</span>
                    </Link>
                  </li>
                ))}
              </ul>
            </Card>
            {app.status !== "removed" && (
              <Card className="border-red-200">
                <CardHeader title="Remove app" description="Stops the containers and removes images, the route, certificates and files." />
                <div className="space-y-3 px-6 py-4">
                  <Toggle checked={removeData} onChange={setRemoveData} label="Also delete add-on data" description="PostgreSQL/Redis volumes and their backups." />
                  <Input value={removeName} onChange={(e) => setRemoveName(e.target.value)} placeholder={`Type ${app.name} to confirm`} />
                  <Button variant="danger" className="w-full" disabled={removeName !== app.name || adminOnly} loading={busy === "remove"}
                    onClick={() => go("remove", () => hostingApi.action(app.id, "remove", { confirm: removeName, remove_data: removeData }))}>
                    <Trash2 className="size-4" /> Remove {app.name}
                  </Button>
                </div>
              </Card>
            )}
          </div>
        </div>
      )}

      {tab === "checks" && (
        <AppChecks app={app} canDast={deployed && app.domains.length > 0 && (!app.production || user.role === "admin")}
          onDast={() => go("dast", () => hostingApi.dast(app.id))} busy={busy === "dast"} />
      )}

      {tab === "variables" && (
        <Card><CardHeader title="Environment variables" /><div className="px-6 py-5"><EnvEditor app={app} onSaved={load} /></div></Card>
      )}

      {tab === "settings" && (
        <Card>
          <CardHeader title="Settings" description="Changes take effect at the next deploy." />
          <div className="px-6 py-5">
            {adminOnly ? <Alert tone="info">Production: only an admin can change settings.</Alert> : (
              <AppForm initial={appToInput(app)} appId={app.id} onSaved={(a) => setApp(a)} />
            )}
            <div className="mt-6 grid gap-2 text-xs text-slate-500 sm:grid-cols-2">
              <div>Install: <code>{app.resolved.install_command ?? "none"}</code></div>
              <div>Build: <code>{app.resolved.build_command ?? "none"}</code></div>
              <div>Start: <code>{app.resolved.start_command ?? "(image default)"}</code></div>
              <div>Loopback ports: {app.host_port} / {app.host_port + 1} (blue/green)</div>
            </div>
          </div>
        </Card>
      )}

      {tab === "addons" && (
        <Card>
          <CardHeader title="Add-on services" description="A database or cache container for this app, on its private network, with a data volume and daily backups on the server (7 days)." />
          <div className="space-y-4 px-6 py-5">
            {app.addons.map((a) => (
              <div key={a.id} className="flex items-center gap-3 text-sm">
                <Database className="size-4 text-slate-400" /> <span className="font-medium">{a.kind === "postgres" ? "PostgreSQL" : "Redis"}</span>
                <Badge tone={a.status === "running" ? "green" : a.status === "failed" ? "red" : "slate"}>{a.status}</Badge>
                <span className="text-slate-500">The app gets <code>{a.env}</code> (redeploy after adding).</span>
              </div>
            ))}
            {app.parent_app_id ? <p className="text-sm text-slate-500">Previews have no add-ons of their own.</p> : (
              <div className="flex gap-2">
                {(["postgres", "redis"] as const).filter((k) => !app.addons.some((a) => a.kind === k)).map((k) => (
                  <Button key={k} variant="secondary" disabled={adminOnly} loading={busy === k} onClick={() => go(k, () => hostingApi.addAddon(app.id, k))}>
                    <Power className="size-4" /> Add {k === "postgres" ? "PostgreSQL" : "Redis"}
                  </Button>
                ))}
              </div>
            )}
          </div>
        </Card>
      )}

      {tab === "git" && (
        <div className="grid gap-6 lg:grid-cols-2">
          <Card>
            <CardHeader title="Deploy key" description="Read-only access to the client's private repos. One key per client." />
            <div className="space-y-3 px-6 py-5">
              {app.deploy_public_key ? (
                <>
                  <CodeBlock code={app.deploy_public_key} />
                  <p className="text-xs text-slate-500">GitHub: repo Settings, Deploy keys, Add (leave write access off). GitLab: Settings, Repository, Deploy keys.</p>
                </>
              ) : <Button variant="secondary" loading={busy === "key"} onClick={makeKey}>Create the client&apos;s deploy key</Button>}
            </div>
          </Card>
          <Card>
            <CardHeader title="Webhook" description="Push to deploy (turn on Deploy on push in Settings) and pull/merge request previews." />
            <div className="space-y-3 px-6 py-5">
              {hook ? (
                <>
                  <Alert tone="warning">Copy the secret now: it isn&apos;t shown again.</Alert>
                  <Field label="Payload URL"><div className="flex gap-2"><Input readOnly value={hook.url} /><CopyButton text={hook.url} /></div></Field>
                  <Field label="Secret"><div className="flex gap-2"><Input readOnly value={hook.secret} className="font-mono" /><CopyButton text={hook.secret} /></div></Field>
                  <p className="text-xs text-slate-500">GitHub: content type application/json, events Push and Pull requests. GitLab: Secret token = the secret; Push and Merge request events.</p>
                </>
              ) : app.webhook.configured ? (
                <>
                  <Field label="Payload URL"><div className="flex gap-2"><Input readOnly value={app.webhook.url ?? ""} /><CopyButton text={app.webhook.url ?? ""} /></div></Field>
                  <Button variant="secondary" loading={busy === "hook"} onClick={() => makeHook(true)}><Webhook className="size-4" /> Rotate secret</Button>
                </>
              ) : <Button variant="secondary" loading={busy === "hook"} onClick={() => makeHook(false)}><Webhook className="size-4" /> Set up webhook</Button>}
            </div>
          </Card>
          <Card className="lg:col-span-2">
            <CardHeader title="Previews" description={app.previews_enabled ? `Each pull request gets pr-<n>-${app.name}.${app.preview_domain}; closing it removes the preview.` : "Turn on Preview deployments in Settings (non-production stages)."} />
            <div className="space-y-3 px-6 py-5">
              {app.previews.map((p) => (
                <Link key={p.id} href={`/hosting/apps/${p.id}`} className="flex items-center gap-3 text-sm hover:text-brand-600">
                  <Badge tone="sky">{p.preview_key}</Badge> <span className="font-mono">{p.branch}</span>
                  <AppHealth status={p.status} state={p.state} /> <span className="text-slate-500">{p.domains[0]}</span>
                </Link>
              ))}
              {app.previews_enabled && !app.parent_app_id && (
                <div className="flex gap-2">
                  <Input className="max-w-xs" placeholder="branch to preview" id="preview-branch" />
                  <Button variant="secondary" loading={busy === "preview"} onClick={() => {
                    const b = (document.getElementById("preview-branch") as HTMLInputElement | null)?.value ?? "";
                    if (b) go("preview", () => hostingApi.preview(app.id, b));
                  }}>Preview a branch</Button>
                </div>
              )}
            </div>
          </Card>
        </div>
      )}
    </>
  );
}

function AppChecks({ app, canDast, onDast, busy }: { app: HostedApp; canDast: boolean; onDast: () => void; busy: boolean }) {
  const [checks, setChecks] = useState<CodeCheckInfo[] | null>(null);
  useEffect(() => { shieldApi.codeChecks({ app_id: app.id }).then(setChecks).catch(() => setChecks([])); }, [app.id]);
  return (
    <Card className="overflow-hidden">
      <CardHeader title="Shield checks"
        description={app.code_checks
          ? "The latest checks of this app: code before the build, the image after it, and the passive DAST scan. They never block a deploy."
          : "Code checks are off for this app (Settings). Turn them on to check every deploy."}
        action={<Button variant="secondary" size="sm" onClick={onDast} loading={busy} disabled={!canDast}
          title={app.production ? "Production: only an admin can start a DAST scan; starting it is the recorded approval." : "Passive OWASP ZAP baseline of the app's URL"}>
          <ShieldCheck className="size-4" /> Run DAST scan
        </Button>} />
      {!checks ? <Spinner /> : checks.length === 0 ? <div className="px-6 pb-5 text-sm text-slate-500">No checks yet. They run with the next deploy.</div> : (
        <ul className="divide-y divide-slate-100">
          {checks.map((c) => (
            <li key={c.id}>
              <Link href={`/shield/code/${c.id}`} className="flex flex-wrap items-center gap-4 px-6 py-3 hover:bg-slate-50">
                <ShieldScore score={c.status === "error" ? null : c.summary.score} size="sm" />
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium">{c.kind_label}</div>
                  <div className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    {formatDate(c.created_at)}{c.commit_sha && <span className="font-mono">{c.commit_sha.slice(0, 10)}</span>}
                    {c.status === "error" ? <span className="text-red-600">{c.error}</span> : <Counts s={c.summary} />}
                  </div>
                </div>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
