"use client";

import { ArrowLeft, ArrowRight, Eye, Mail, Plus, Rocket, User } from "lucide-react";
import Link from "next/link";
import { use, useEffect, useState } from "react";

import { EnvBadge, StatusBadge, TierBadge } from "@/components/brand";
import { IntegrationsForm } from "@/components/IntegrationsForm";
import { PortalUsersCard } from "@/components/LaunchPolicy";
import { MaintenanceWindowsCard } from "@/components/MaintenanceWindows";
import { ProjectsPanel } from "@/components/ProjectsPanel";
import { SshKeyPanel } from "@/components/SshKeyPanel";
import { Alert, Card, CardHeader, EmptyState, LinkButton, PageHeader, Spinner, formatDate } from "@/components/ui";
import { ApiError, clientsApi, deploymentsApi } from "@/lib/api";
import type { Client, DeploymentSummary } from "@/lib/types";

export default function ClientDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [client, setClient] = useState<Client | null>(null);
  const [deps, setDeps] = useState<DeploymentSummary[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    clientsApi
      .get(id)
      .then(setClient)
      .catch((e) => setError(e instanceof ApiError ? e.message : "Could not load client"));
    deploymentsApi.list(id).then(setDeps).catch(() => undefined);
  }, [id]);

  if (error) return <Alert tone="error">{error}</Alert>;
  if (!client) return <Spinner />;

  return (
    <>
      <Link href="/clients" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Clients
      </Link>
      <PageHeader
        title={client.name}
        description={
          <span className="flex flex-wrap items-center gap-x-4 gap-y-1">
            <span className="font-mono text-sm">{client.code}</span>
            {client.contact_name && (
              <span className="inline-flex items-center gap-1 text-sm">
                <User className="size-3.5" /> {client.contact_name}
              </span>
            )}
            {client.contact_email && (
              <span className="inline-flex items-center gap-1 text-sm">
                <Mail className="size-3.5" /> {client.contact_email}
              </span>
            )}
          </span>
        }
        actions={
          <div className="flex gap-2">
            <LinkButton variant="secondary" href={`/existing/new?client=${client.id}`}>
              <Eye className="size-4" /> Add existing setup
            </LinkButton>
            <LinkButton href={`/deployments/new?client=${client.id}`}>
              <Plus className="size-4" /> New deployment
            </LinkButton>
          </div>
        }
      />

      <div className="mb-6">
        <SshKeyPanel clientId={client.id} />
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <ProjectsPanel clientId={client.id} deployments={deps} />
          <Card>
            <CardHeader title="Deployments and existing setups" description={`${deps.length} for this client`} />
            {deps.length === 0 ? (
              <EmptyState
                icon={Rocket}
                title="No deployments yet"
                description="Describe the site, pick a tier and add the servers."
                action={<LinkButton href={`/deployments/new?client=${client.id}`}>New deployment</LinkButton>}
              />
            ) : (
              <ul className="divide-y divide-slate-100">
                {deps.map((d) => (
                  <li key={d.id}>
                    <Link href={`/deployments/${d.id}`} className="flex items-center gap-4 px-6 py-4 hover:bg-slate-50">
                      <div className="min-w-0 flex-1">
                        <div className="truncate font-medium">{d.site_name}</div>
                        <div className="text-sm text-slate-500">
                          {d.kind === "existing" ? "Monitor only" : d.name} · {d.frappe_version} · {d.server_count} server{d.server_count === 1 ? "" : "s"}
                          {d.stage_name && <> · {d.project_name} / {d.stage_name}</>}
                        </div>
                      </div>
                      {d.is_production && <EnvBadge env="production" />}
                      <TierBadge tier={d.tier} />
                      <StatusBadge status={d.status} />
                      <ArrowRight className="size-4 text-slate-300" />
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
        <div className="space-y-6">
          <Card className="p-6">
            <h3 className="font-semibold">Details</h3>
            <dl className="mt-4 space-y-3 text-sm">
              <div className="flex justify-between gap-4">
                <dt className="text-slate-500">Added</dt>
                <dd>{formatDate(client.created_at)}</dd>
              </div>
            </dl>
            {client.notes && <p className="mt-4 rounded-lg bg-slate-50 p-3 text-sm whitespace-pre-wrap text-slate-600">{client.notes}</p>}
          </Card>
          <MaintenanceWindowsCard client={client} onChange={setClient} />
          <PortalUsersCard clientId={client.id} />
        </div>
      </div>

      <div className="mt-6">
        <IntegrationsForm clientId={client.id} />
      </div>
    </>
  );
}
