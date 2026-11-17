"use client";

import { Cloud, KeyRound, Pencil, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { AccountForm, ChangesSummary, StackStatusBadge } from "@/components/Infra";
import { Alert, Badge, Button, Card, CardHeader, EmptyState, LinkButton, PageHeader, Select, Spinner, formatDate } from "@/components/ui";
import { ApiError, clientsApi, iacApi } from "@/lib/api";
import type { Client, CloudAccount, IacMeta, InfraStackSummary } from "@/lib/types";

function InfrastructurePage() {
  const params = useSearchParams();
  const router = useRouter();
  const [meta, setMeta] = useState<IacMeta | null>(null);
  const [clients, setClients] = useState<Client[]>([]);
  const [client, setClient] = useState(params.get("client") ?? "");
  const [accounts, setAccounts] = useState<CloudAccount[] | null>(null);
  const [stacks, setStacks] = useState<InfraStackSummary[] | null>(null);
  const [editing, setEditing] = useState<CloudAccount | "new" | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    iacApi.meta().then(setMeta).catch(() => setError("Couldn't load the infrastructure settings"));
    clientsApi.list().then(setClients).catch(() => setClients([]));
  }, []);
  const load = useCallback(() => {
    iacApi.stacks(client || undefined).then(setStacks).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load stacks"));
    if (client) iacApi.accounts(client).then(setAccounts).catch(() => setAccounts([]));
    else setAccounts(null);
  }, [client]);
  useEffect(() => {
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, [load]);

  function pick(id: string) {
    setClient(id);
    setEditing(null);
    router.replace(id ? `/infrastructure?client=${id}` : "/infrastructure");
  }

  async function removeAccount(a: CloudAccount) {
    if (!confirm(`Remove the cloud account ${a.name}? Its stored credential is deleted. Nothing in the cloud changes.`)) return;
    try {
      await iacApi.deleteAccount(a.id);
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't remove it");
    }
  }

  return (
    <>
      <PageHeader
        title="Infrastructure"
        description="Build a client's servers with Terraform in their own AWS, Azure or Google Cloud account: plan, approve, apply. Then install Frappe on them."
        actions={client && accounts?.length ? <LinkButton href={`/infrastructure/new?client=${client}`}><Plus className="size-4" /> New stack</LinkButton> : undefined}
      />
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Select value={client} onChange={(e) => pick(e.target.value)} className="w-auto min-w-56" aria-label="Client">
          <option value="">All clients</option>
          {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </Select>
        {!client && <span className="text-xs text-slate-500">Pick a client to manage its cloud accounts and create stacks.</span>}
      </div>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}

      {client && meta && (
        <Card className="mb-6 overflow-hidden">
          <CardHeader
            title={<span className="inline-flex items-center gap-2"><KeyRound className="size-4 text-slate-500" /> Cloud accounts</span>}
            description="Terraform state stays in the client's own bucket; the credential is encrypted here and only ever passed to Terraform as environment variables."
            action={editing === null && <Button size="sm" variant="secondary" onClick={() => setEditing("new")}><Plus className="size-4" /> Add account</Button>}
          />
          {editing !== null && (
            <div className="border-b border-slate-100 p-6">
              <AccountForm meta={meta} clientId={client} account={editing === "new" ? undefined : editing}
                onSaved={() => { setEditing(null); load(); }} onCancel={() => setEditing(null)} />
            </div>
          )}
          {!accounts ? <Spinner /> : accounts.length === 0 ? (
            editing === null && <p className="px-6 py-5 text-sm text-slate-500">No cloud accounts yet. Add one with a credential scoped to building this client&apos;s servers.</p>
          ) : (
            <ul className="divide-y divide-slate-100 text-sm">
              {accounts.map((a) => (
                <li key={a.id} className="flex flex-wrap items-center gap-3 px-6 py-3">
                  <Badge tone="brand">{a.label}</Badge>
                  <span className="font-medium">{a.name}</span>
                  <span className="text-xs text-slate-500">{a.default_region} · state in {a.state.bucket ?? a.state.storage_account}</span>
                  {!a.secret_set && <Badge tone="red">no credential</Badge>}
                  <span className="ml-auto flex gap-1">
                    <Button size="sm" variant="ghost" onClick={() => setEditing(a)} title="Edit or rotate the credential"><Pencil className="size-4" /></Button>
                    <Button size="sm" variant="ghost" onClick={() => removeAccount(a)} title="Remove"><Trash2 className="size-4" /></Button>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      )}

      {!stacks ? <Spinner /> : stacks.length === 0 ? (
        <Card><EmptyState icon={Cloud} title="No infrastructure stacks" description="A stack is the servers for one Frappe tier in one cloud account. Start from a sizing intake, or create one here." /></Card>
      ) : (
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead>
                <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                  <th className="px-6 py-2">Stack</th><th className="px-4 py-2">Cloud</th><th className="px-4 py-2">Tier</th>
                  <th className="px-4 py-2">Status</th><th className="px-4 py-2">Pending plan</th><th className="px-4 py-2">Deployment</th><th className="px-4 py-2">Updated</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {stacks.map((s) => (
                  <tr key={s.id} className="align-top hover:bg-slate-50/60">
                    <td className="px-6 py-3">
                      <Link href={`/infrastructure/${s.id}`} className="font-mono font-medium hover:underline">{s.name}</Link>
                      <div className="text-xs text-slate-500">{s.client_name} · {s.servers} server{s.servers === 1 ? "" : "s"} · {s.environment}</div>
                    </td>
                    <td className="px-4 py-3 text-xs"><div className="font-medium text-slate-700">{s.provider_label}</div><div className="text-slate-500">{s.region}</div></td>
                    <td className="px-4 py-3">Tier {s.tier}</td>
                    <td className="px-4 py-3"><StackStatusBadge status={s.status} />{s.active_run && <div className="mt-1 text-[11px] text-slate-500">{s.active_run.kind} {s.active_run.status}</div>}</td>
                    <td className="px-4 py-3">{s.approvable ? <ChangesSummary changes={{ summary: s.approvable.summary }} /> : <span className="text-xs text-slate-400">—</span>}</td>
                    <td className="px-4 py-3">{s.deployment_id ? <Link href={`/deployments/${s.deployment_id}`} className="font-mono text-xs hover:underline">{s.deployment_site}</Link> : <span className="text-xs text-slate-400">—</span>}</td>
                    <td className="px-4 py-3 text-xs text-slate-500">{formatDate(s.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
      {meta && <p className="mt-6 text-xs text-slate-500">Terraform {meta.terraform_version} · {meta.providers.map((p) => `${p.label} provider ${p.provider_version}`).join(" · ")}</p>}
    </>
  );
}

export default function Page() {
  return <Suspense fallback={<Spinner />}><InfrastructurePage /></Suspense>;
}
