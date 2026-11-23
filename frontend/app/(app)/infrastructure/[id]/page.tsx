"use client";

import { ArrowLeft, ArrowRight, Bomb, Download, GitBranch, Pencil, Rocket, Save, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useCallback, useEffect, useState } from "react";

import { ChangesSummary, RunStatusBadge, StackForm, StackStatusBadge } from "@/components/Infra";
import { useUser } from "@/components/UserProvider";
import { Alert, Badge, Button, Card, CardHeader, LinkButton, Spinner, formatDate } from "@/components/ui";
import { ApiError, iacApi } from "@/lib/api";
import type { CloudAccount, IacMeta, InfraStack, StackSpecIn } from "@/lib/types";

export default function StackPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const user = useUser();
  const router = useRouter();
  const [st, setSt] = useState<InfraStack | null>(null);
  const [meta, setMeta] = useState<IacMeta | null>(null);
  const [accounts, setAccounts] = useState<CloudAccount[]>([]);
  const [edit, setEdit] = useState<StackSpecIn | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    iacApi.stack(id).then(setSt).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the stack"));
  }, [id]);
  useEffect(() => {
    load();
    iacApi.meta().then(setMeta);
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load]);
  const clientId = st?.client_id;
  useEffect(() => {
    if (clientId) iacApi.accounts(clientId).then(setAccounts);
  }, [clientId]);

  async function act(key: string, fn: () => Promise<void>, confirmText?: string) {
    if (confirmText && !confirm(confirmText)) return;
    setBusy(key);
    setError(null);
    try {
      await fn();
    } catch (e) {
      const err = e instanceof ApiError ? e : null;
      setError(err?.errors.length ? err.errors.map((x) => x.message).join("; ") : err?.message ?? "That didn't work");
    } finally {
      setBusy(null);
    }
  }

  if (!st) return error ? <Alert tone="error">{error}</Alert> : <Spinner />;
  const admin = user.role === "admin";
  const built = st.status !== "draft" && st.status !== "destroyed";
  const running = !!st.active_run;
  const servers = st.outputs.servers ?? {};
  const ap = st.approvable;

  return (
    <>
      <Link href={`/infrastructure?client=${st.client_id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Infrastructure
      </Link>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-sm text-slate-500">{st.client_name} · {st.provider_label} · {st.cloud_account_name} · {st.region}</div>
          <h1 className="mt-1 flex items-center gap-3 font-mono text-2xl font-semibold">{st.name} <StackStatusBadge status={st.status} /></h1>
          <div className="mt-1 text-sm text-slate-500">Tier {st.tier} · {st.servers} server{st.servers === 1 ? "" : "s"} · {st.environment}{st.applied_at && ` · built ${formatDate(st.applied_at)}`}</div>
        </div>
        <div className="flex flex-wrap gap-2">
          <a href={iacApi.zipUrl(st.id)} className="inline-flex h-10 items-center gap-2 rounded-lg bg-white px-4 text-sm font-medium text-slate-700 shadow-sm ring-1 ring-slate-200 hover:bg-slate-50"
            title="The complete Terraform project, without credentials: the client can run it or keep it in their Git">
            <Download className="size-4" /> Terraform project
          </a>
          <Button variant="secondary" disabled={running} loading={busy === "plan"}
            onClick={() => act("plan", async () => { const r = await iacApi.plan(st.id); router.push(`/infrastructure/runs/${r.id}`); })}>
            <GitBranch className="size-4" /> {built ? "Plan changes" : "Plan"}
          </Button>
        </div>
      </div>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}

      {running && (
        <Alert tone="info" className="mb-6" title={`terraform ${st.active_run!.kind}${st.active_run!.mode === "destroy" ? " (destroy)" : ""} is ${st.active_run!.status}`}>
          <Link href={`/infrastructure/runs/${st.active_run!.id}`} className="font-medium underline">Watch the live log</Link>
        </Alert>
      )}

      {ap && !running && (
        <Card className="mb-6 border-brand-200 p-5 ring-1 ring-slate-200">
          <div className="flex flex-wrap items-center gap-4">
            <ShieldCheck className="size-5 text-brand-600" />
            <div className="min-w-0 flex-1">
              <div className="font-medium text-slate-900">A plan is waiting for approval</div>
              <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-slate-600">
                <ChangesSummary changes={{ summary: ap.summary }} />
                {ap.needs_admin && <span className="text-amber-700">{ap.needs_admin}: admin approval needed.</span>}
                {ap.stale && <span className="text-red-600">The stack changed since this plan: run a new plan.</span>}
              </div>
            </div>
            <LinkButton href={`/infrastructure/runs/${ap.run_id}`}>Review &amp; approve <ArrowRight className="size-4" /></LinkButton>
          </div>
        </Card>
      )}

      {st.status === "applied" && (
        <Card className="mb-6 p-5">
          {st.deployment_id ? (
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <Rocket className="size-4 text-emerald-600" /> Frappe deployment:
              <Link href={`/deployments/${st.deployment_id}`} className="font-mono font-medium hover:underline">{st.deployment_site}</Link>
              <span className="text-slate-500">Later applies update its server IPs.</span>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-4">
              <div className="min-w-0 flex-1 text-sm text-slate-600">
                The servers are built. Create the Frappe deployment on them: the wizard is pre-filled with the tier, the servers and their IPs. Then preflight, plan and approve the install as usual.
              </div>
              <LinkButton href={`/deployments/new?stack=${st.id}`}><Rocket className="size-4" /> Create the deployment</LinkButton>
            </div>
          )}
        </Card>
      )}

      <div className="mb-6 grid gap-6 lg:grid-cols-[1fr_20rem]">
        <Card className="overflow-hidden">
          <CardHeader title="Servers" description={Object.keys(servers).length ? "As built (Terraform outputs)" : "Planned; IPs appear after the apply"} />
          <table className="min-w-full text-sm">
            <thead><tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
              <th className="px-6 py-2">Hostname</th><th className="px-4 py-2">Roles</th><th className="px-4 py-2">Type</th><th className="px-4 py-2">Disk</th><th className="px-4 py-2">Public IP</th><th className="px-4 py-2">Private IP</th>
            </tr></thead>
            <tbody className="divide-y divide-slate-100">
              {st.spec.servers.map((s) => (
                <tr key={s.hostname}>
                  <td className="px-6 py-2 font-mono">{s.hostname}</td>
                  <td className="px-4 py-2 text-xs">{s.roles.join(" · ")}</td>
                  <td className="px-4 py-2 font-mono text-xs">{s.instance_type}<div className="font-sans text-slate-400">{s.vcpu} vCPU · {s.ram_gb} GB</div></td>
                  <td className="px-4 py-2 text-xs">{s.disk_gb} GB</td>
                  <td className="px-4 py-2 font-mono text-xs">{servers[s.hostname]?.public_ip ?? "—"}</td>
                  <td className="px-4 py-2 font-mono text-xs">{servers[s.hostname]?.private_ip ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
        <Card className="p-6 text-sm">
          <h3 className="font-semibold">Network and access</h3>
          <dl className="mt-3 space-y-2">
            <div><dt className="text-xs text-slate-500">Private network</dt><dd className="font-mono">{st.spec.network_cidr}</dd></div>
            <div><dt className="text-xs text-slate-500">SSH allowed from</dt><dd className="font-mono text-xs">{[...st.spec.ssh_cidrs, ...st.always_ssh_cidrs].join(", ") || "—"}</dd></div>
            <div><dt className="text-xs text-slate-500">Public</dt><dd>80/443 on web servers only</dd></div>
            <div><dt className="text-xs text-slate-500">DNS</dt><dd>{st.spec.dns ? <span className="font-mono text-xs">{st.spec.site_name} in {st.spec.dns.zone}</span> : "not managed"}</dd></div>
            <div><dt className="text-xs text-slate-500">State</dt><dd className="font-mono text-[11px] break-all text-slate-600">{st.state_key}</dd></div>
          </dl>
        </Card>
      </div>

      <Card className="mb-6 overflow-hidden">
        <CardHeader title="Stack definition" description={edit ? "Saving changes nothing in the cloud; plan to see the effect" : undefined}
          action={!edit ? (
            <Button size="sm" variant="ghost" disabled={running} onClick={() => setEdit(st.spec)}><Pencil className="size-4" /> Edit</Button>
          ) : (
            <div className="flex gap-2">
              <Button size="sm" loading={busy === "save"} onClick={() => act("save", async () => { setSt(await iacApi.update(st.id, edit)); setEdit(null); })}><Save className="size-4" /> Save</Button>
              <Button size="sm" variant="ghost" onClick={() => setEdit(null)}>Cancel</Button>
            </div>
          )} />
        {edit && meta ? (
          <div className="p-6"><StackForm clientId={st.client_id} accounts={accounts} meta={meta} spec={edit} setSpec={setEdit} stackId={st.id} built={built} /></div>
        ) : (
          <p className="px-6 py-4 text-sm text-slate-500">Edit the servers, instance types, firewall addresses or DNS. Renaming a server or changing its type can replace it: the plan shows that, and replacing needs an admin.</p>
        )}
      </Card>

      <Card className="mb-6 overflow-hidden">
        <CardHeader title="Runs" description="Every plan and apply, newest first" />
        {st.runs.length ? (
          <table className="min-w-full text-sm">
            <tbody className="divide-y divide-slate-100">
              {st.runs.map((r) => (
                <tr key={r.id}>
                  <td className="px-6 py-2"><Link href={`/infrastructure/runs/${r.id}`} className="font-medium hover:underline">{r.kind === "plan" ? "Plan" : "Apply"}{r.mode === "destroy" && " (destroy)"}</Link></td>
                  <td className="px-4 py-2"><RunStatusBadge status={r.status} /></td>
                  <td className="px-4 py-2"><ChangesSummary changes={r.changes} /></td>
                  <td className="px-4 py-2 text-xs text-slate-500">{r.approved_by ? `approved by ${r.approved_by}` : r.requested_by}</td>
                  <td className="px-4 py-2 text-xs text-slate-500">{formatDate(r.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p className="px-6 py-4 text-sm text-slate-500">No runs yet. Plan to see what Terraform would create.</p>}
      </Card>

      <Card className="border-red-100 p-6">
        <h3 className="font-semibold text-red-700">Danger zone</h3>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          {built && (
            <Button variant="danger" disabled={!admin || running} loading={busy === "destroy"} title={admin ? "" : "Only an admin can destroy infrastructure"}
              onClick={() => act("destroy", async () => { const r = await iacApi.plan(st.id, "destroy"); router.push(`/infrastructure/runs/${r.id}`); },
                `Plan destroying every resource of ${st.name}? Nothing is deleted until an admin approves the plan.`)}>
              <Bomb className="size-4" /> Plan destroy
            </Button>
          )}
          {!built || st.status === "destroyed" ? (
            <Button variant="danger" loading={busy === "delete"} disabled={running}
              onClick={() => act("delete", async () => { await iacApi.remove(st.id); router.push(`/infrastructure?client=${st.client_id}`); }, `Remove the stack ${st.name} from Launchpad?`)}>
              <Trash2 className="size-4" /> Remove stack
            </Button>
          ) : null}
          <span className="text-xs text-slate-500">{built ? "A built stack can be removed from Launchpad only after its resources are destroyed." : "Nothing exists in the cloud for this stack."}</span>
        </div>
        {!admin && built && <p className="mt-2 text-xs text-slate-500"><Badge tone="slate">admin</Badge> Destroying needs an admin.</p>}
      </Card>
    </>
  );
}
