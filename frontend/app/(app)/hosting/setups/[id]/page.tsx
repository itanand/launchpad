"use client";

import { ArrowLeft, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useCallback, useEffect, useState } from "react";

import { AppForm, AppHealth, PrepareCard, Usage, blankApp } from "@/components/Hosting";
import { SshKeyPanel } from "@/components/SshKeyPanel";
import { Alert, Badge, Button, Card, CardHeader, EmptyState, PageHeader, Spinner } from "@/components/ui";
import { ApiError, hostingApi } from "@/lib/api";
import type { HostedAppSummary, HostingSetup } from "@/lib/types";

export default function HostingSetupPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const [setup, setSetup] = useState<HostingSetup | null>(null);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => hostingApi.setup(id).then(setSetup).catch((e) => setError(e instanceof ApiError ? e.message : "Not found")), [id]);
  useEffect(() => { load(); }, [load]);

  if (error) return <Alert tone="error">{error}</Alert>;
  if (!setup) return <Spinner />;
  const apps = (Array.isArray(setup.apps) ? setup.apps : []) as HostedAppSummary[];
  const main = apps.filter((a) => !a.parent_app_id);

  async function remove() {
    if (!setup || !confirm(`Forget the hosting setup ${setup.name}? Nothing on the servers is changed.`)) return;
    try {
      await hostingApi.deleteSetup(setup.id);
      router.push("/hosting");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not delete");
    }
  }

  return (
    <>
      <Link href="/hosting" className="mb-4 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800"><ArrowLeft className="size-4" /> App hosting</Link>
      <PageHeader
        title={<span className="flex flex-wrap items-center gap-2">{setup.name} {setup.production && <Badge tone="red">production</Badge>}</span>}
        description={`${setup.client_name} · ${setup.project_name} / ${setup.stage_name}${setup.production ? " · deploys need an admin's approval" : ""}`}
        actions={<Button variant="danger" onClick={remove} disabled={main.length > 0}><Trash2 className="size-4" /> Delete</Button>}
      />
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Card className="overflow-hidden">
            <CardHeader title="Apps" description={setup.ready ? "Each app runs in its own container; Caddy routes its domains and handles HTTPS." : "Prepare the server first."}
              action={setup.ready && !adding && <Button size="sm" onClick={() => setAdding(true)}><Plus className="size-4" /> New app</Button>} />
            {adding && (
              <div className="border-b border-slate-100 px-6 py-5">
                <AppForm setup={setup} initial={blankApp(setup.servers[0]?.id)} onCancel={() => setAdding(false)}
                  onSaved={(a) => router.push(`/hosting/apps/${a.id}`)} />
              </div>
            )}
            {main.length === 0 && !adding ? (
              <EmptyState icon={Plus} title="No apps yet" description={setup.ready ? "Add an app: pick the platform, the repo and the domain." : "Run preflight, then plan and approve Prepare."} />
            ) : (
              <ul className="divide-y divide-slate-100">
                {apps.map((a) => (
                  <li key={a.id}>
                    <Link href={`/hosting/apps/${a.id}`} className="flex flex-wrap items-center gap-3 px-6 py-3 hover:bg-slate-50">
                      <span className="font-mono text-sm font-medium">{a.name}</span>
                      {a.preview_key && <Badge tone="sky">preview</Badge>}
                      <Badge tone="slate">{a.platform}</Badge>
                      <AppHealth status={a.status} state={a.state} />
                      <span className="text-sm text-slate-500">{a.domains.join(", ")}</span>
                      <span className="ml-auto"><Usage state={a.state} /></span>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </Card>
          <Card className="overflow-hidden">
            <CardHeader title="Servers" description="Role: hosting only. Firewall allows SSH, 80 and 443." />
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs uppercase text-slate-500">
                <tr><th className="px-6 py-2">Host</th><th className="px-2 py-2">Address</th><th className="px-2 py-2">Size</th><th className="px-2 py-2">Cost / month</th></tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {setup.servers.map((s) => (
                  <tr key={s.id}>
                    <td className="px-6 py-2 font-mono">{s.hostname}</td>
                    <td className="px-2 py-2">{s.ssh_user}@{s.public_ip ?? s.private_ip}:{s.ssh_port}</td>
                    <td className="px-2 py-2">{s.vcpu ?? "?"} vCPU / {s.ram_gb ?? "?"} GB</td>
                    <td className="px-2 py-2">{s.monthly_cost_usd ? `$${s.monthly_cost_usd}` : "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        </div>
        <div className="space-y-6">
          <PrepareCard setup={setup} onChange={load} />
          <SshKeyPanel clientId={setup.client_id} />
        </div>
      </div>
    </>
  );
}
