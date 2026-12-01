"use client";

import { ArrowLeft, Database, Globe, HardDrive, Layers, Lock, Server as ServerIcon, ShieldCheck, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, use, useCallback, useEffect, useState } from "react";

import { EnvBadge, StatusBadge, TierBadge } from "@/components/brand";
import { Day2Card } from "@/components/Day2";
import { ExistingSetupView, StageAssign } from "@/components/ExistingSetup";
import { InstallCard } from "@/components/InstallCard";
import { LaunchPolicyCard } from "@/components/LaunchPolicy";
import { PreflightCard } from "@/components/PreflightCard";
import { SecurityCard } from "@/components/Security";
import { TierDiagram } from "@/components/TierDiagram";
import { Alert, Badge, Button, Card, CardHeader, Kbd, Spinner, formatDate } from "@/components/ui";
import { ApiError, deploymentsApi } from "@/lib/api";
import type { Deployment, ServerRole } from "@/lib/types";

const ROLE_ICON: Record<ServerRole, React.ComponentType<{ className?: string }>> = { web: Lock, app: Layers, db: Database };

function Detail({ id }: { id: string }) {
  const router = useRouter();
  const params = useSearchParams();
  const [dep, setDep] = useState<Deployment | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  const load = useCallback(() => {
    deploymentsApi
      .get(id)
      .then(setDep)
      .catch((e) => setError(e instanceof ApiError ? e.message : "Could not load deployment"));
  }, [id]);
  useEffect(load, [load]);

  async function remove() {
    const what = dep?.kind === "existing"
      ? `Remove ${dep.site_name} from Launchpad? Nothing on its servers changes; revoke the agents first if they're installed.`
      : `Delete the deployment for ${dep?.site_name}? This can't be undone.`;
    if (!dep || !confirm(what)) return;
    setDeleting(true);
    try {
      await deploymentsApi.remove(dep.id);
      router.push(`/clients/${dep.client_id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not delete");
      setDeleting(false);
    }
  }

  if (error) return <Alert tone="error">{error}</Alert>;
  if (!dep) return <Spinner />;
  if (dep.kind === "existing") return <ExistingSetupView dep={dep} reload={load} onDelete={remove} deleting={deleting} />;

  return (
    <>
      <Link href={`/clients/${dep.client_id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> {dep.client_name}
      </Link>

      {params.get("created") && (
        <Alert tone="success" title="Deployment saved" className="mb-6">
          The inventory is valid. Next: add{" "}
          <Link href={`/clients/${dep.client_id}`} className="font-medium underline">
            the client&apos;s SSH key
          </Link>{" "}
          to each server, then run preflight.
        </Alert>
      )}

      <Card className="mb-6 overflow-hidden">
        <div className="relative overflow-hidden bg-slate-950 p-6 text-white sm:p-8">
          <div className="bg-grid absolute inset-0 opacity-40 [mask-image:linear-gradient(to_left,black,transparent)]" />
          <div className="absolute -top-20 -right-20 size-64 rounded-full bg-white/[0.06] blur-3xl" />
          <div className="relative flex flex-wrap items-start justify-between gap-6">
            <div>
              <div className="text-sm text-slate-400">{dep.name}</div>
              <h1 className="mt-1 flex items-center gap-2 font-mono text-2xl font-semibold">
                <Globe className="size-6 text-slate-300" /> {dep.site_name}
              </h1>
              <div className="mt-4 flex flex-wrap gap-2">
                <StatusBadge status={dep.status} />
                <TierBadge tier={dep.tier} />
                <Badge tone="slate">{dep.frappe_version}</Badge>
                {dep.is_production && <EnvBadge env="production" />}
              </div>
            </div>
            <Button variant="danger" size="sm" onClick={remove} loading={deleting}>
              <Trash2 className="size-4" /> Delete
            </Button>
          </div>
        </div>
        <div className="overflow-x-auto p-8">
          <TierDiagram tier={dep.tier} />
        </div>
      </Card>

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
        <Card>
          <CardHeader title="Servers" description={`${dep.servers.length} in this deployment`} />
          <ul className="divide-y divide-slate-100">
            {dep.servers.map((s) => (
              <li key={s.id} className="flex flex-wrap items-center gap-4 px-6 py-4">
                <div className="grid size-10 place-items-center rounded-xl bg-slate-900 text-white">
                  <ServerIcon className="size-4" />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="font-mono font-medium">{s.hostname}</div>
                  <div className="font-mono text-xs text-slate-500">
                    {s.ssh_user}@{s.public_ip ?? s.private_ip}:{s.ssh_port}
                    {s.private_ip && s.public_ip && <> · private {s.private_ip}</>}
                  </div>
                </div>
                <div className="flex gap-1.5">
                  {s.roles.map((r) => {
                    const Icon = ROLE_ICON[r];
                    return (
                      <Badge key={r} tone="brand">
                        <Icon className="size-3" /> {r}
                      </Badge>
                    );
                  })}
                </div>
                <div className="text-right text-xs text-slate-500">
                  <div>
                    {s.vcpu} vCPU · {s.ram_gb} GB RAM
                  </div>
                  <div className="flex items-center justify-end gap-1">
                    <HardDrive className="size-3" /> {s.disk_gb} GB
                  </div>
                </div>
                <EnvBadge env={s.environment} />
              </li>
            ))}
          </ul>
        </Card>
        <Day2Card dep={dep} />
        <LaunchPolicyCard dep={dep} />
        </div>

        <div className="space-y-6">
          <StageAssign dep={dep} onChange={setDep} />
          <PreflightCard deploymentId={dep.id} onStatusChange={load} />
          <InstallCard key={dep.status} deploymentId={dep.id} status={dep.status} tier={dep.tier} />
          <SecurityCard deploymentId={dep.id} />
          <Card className="p-6">
            <h3 className="font-semibold">Configuration</h3>
            <dl className="mt-4 space-y-3 text-sm">
              <div>
                <dt className="text-slate-500">Apps</dt>
                <dd className="mt-1 flex flex-wrap gap-1.5">
                  <Badge>frappe</Badge>
                  {dep.apps.map((a) => (
                    <Badge key={a.name} tone="brand">
                      {a.name}
                      {a.branch && <span className="opacity-60">@{a.branch}</span>}
                    </Badge>
                  ))}
                </dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-slate-500">SSL</dt>
                <dd className="flex items-center gap-1">{dep.ssl_enabled ? <><ShieldCheck className="size-4 text-emerald-600" /> Let&apos;s Encrypt</> : "Off"}</dd>
              </div>
              <div>
                <dt className="text-slate-500">Backups</dt>
                <dd className="mt-1">
                  {dep.backup.enabled ? (
                    <>
                      {dep.backup.frequency.replace("_", " ")}, keep {dep.backup.retention_days} days
                      {dep.backup.s3_bucket && (
                        <div className="mt-1">
                          <Kbd>
                            s3://{dep.backup.s3_bucket}/{dep.backup.s3_prefix ?? ""}
                          </Kbd>
                        </div>
                      )}
                      <div className="mt-1 text-xs text-slate-500">{dep.has_backup_credentials ? "Credentials stored (encrypted)" : "No credentials yet"}</div>
                    </>
                  ) : (
                    "Off"
                  )}
                </dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-slate-500">Created</dt>
                <dd>{formatDate(dep.created_at)}</dd>
              </div>
            </dl>
          </Card>
        </div>
      </div>
    </>
  );
}

export default function DeploymentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return (
    <Suspense fallback={<Spinner />}>
      <Detail id={id} />
    </Suspense>
  );
}
