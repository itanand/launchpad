"use client";

import { ArrowRight, Building2, CheckCircle2, Plus, Radar, Rocket, Server } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { StatusBadge, TierBadge } from "@/components/brand";
import { Card, CardHeader, EmptyState, LinkButton, PageHeader, Spinner, cx } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { clientsApi, deploymentsApi } from "@/lib/api";
import type { Client, DeploymentSummary } from "@/lib/types";

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

function Stat({ icon: Icon, label, value, tone }: { icon: React.ComponentType<{ className?: string }>; label: string; value: number; tone: string }) {
  return (
    <Card className="p-5">
      <div className="flex items-center gap-4">
        <div className={cx("grid size-11 place-items-center rounded-xl", tone)}>
          <Icon className="size-5" />
        </div>
        <div>
          <div className="text-2xl font-semibold tabular-nums">{value}</div>
          <div className="text-sm text-slate-500">{label}</div>
        </div>
      </div>
    </Card>
  );
}

export default function DashboardPage() {
  const user = useUser();
  const [clients, setClients] = useState<Client[] | null>(null);
  const [deps, setDeps] = useState<DeploymentSummary[] | null>(null);

  useEffect(() => {
    clientsApi.list().then(setClients).catch(() => setClients([]));
    deploymentsApi.list().then(setDeps).catch(() => setDeps([]));
  }, []);

  if (!clients || !deps) return <Spinner />;

  const servers = deps.reduce((n, d) => n + d.server_count, 0);
  const ready = deps.filter((d) => ["preflight_passed", "planned", "approved", "succeeded"].includes(d.status)).length;

  return (
    <>
      <PageHeader
        eyebrow={greeting()}
        title={`Welcome, ${user.full_name.split(" ")[0]}`}
        description="Here's what's happening across your client deployments."
        actions={
          <LinkButton href="/deployments/new">
            <Plus className="size-4" /> New deployment
          </LinkButton>
        }
      />

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat icon={Building2} label="Clients" value={clients.length} tone="bg-sky-50 text-sky-600" />
        <Stat icon={Rocket} label="Deployments" value={deps.length} tone="bg-brand-50 text-brand-600" />
        <Stat icon={Server} label="Servers" value={servers} tone="bg-violet-50 text-violet-600" />
        <Stat icon={CheckCircle2} label="Preflight passed or later" value={ready} tone="bg-emerald-50 text-emerald-600" />
      </div>

      <div className="mt-8 grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader
            title="Recent deployments"
            action={
              <Link href="/deployments" className="text-sm font-medium text-brand-600 hover:text-brand-700">
                View all
              </Link>
            }
          />
          {deps.length === 0 ? (
            <EmptyState
              icon={Rocket}
              title="No deployments yet"
              description="Create a client, then describe its servers. Launchpad validates everything before anything runs."
              action={<LinkButton href="/deployments/new">Create the first deployment</LinkButton>}
            />
          ) : (
            <ul className="divide-y divide-slate-100">
              {deps.slice(0, 6).map((d) => (
                <li key={d.id}>
                  <Link href={`/deployments/${d.id}`} className="flex items-center gap-4 px-6 py-3.5 transition hover:bg-slate-50">
                    <div className="min-w-0 flex-1">
                      <div className="truncate font-medium text-slate-900">{d.site_name}</div>
                      <div className="truncate text-sm text-slate-500">
                        {d.client_name} · {d.frappe_version}
                      </div>
                    </div>
                    <TierBadge tier={d.tier} />
                    <StatusBadge status={d.status} />
                    <ArrowRight className="size-4 text-slate-300" />
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card className="overflow-hidden">
          <div className="bg-gradient-to-br from-brand-600 to-violet-700 p-6 text-white">
            <Radar className="size-6 text-brand-200" />
            <h3 className="mt-3 font-semibold">Getting a new client live</h3>
            <p className="mt-1 text-sm text-brand-100">The path every deployment follows.</p>
          </div>
          <ol className="space-y-3 p-6 text-sm">
            {[
              ["Create the client", "/clients"],
              ["Add their SSH key to the servers", "/clients"],
              ["Describe the deployment", "/deployments/new"],
              ["Run preflight", "/deployments"],
            ].map(([label, href], i) => (
              <li key={label}>
                <Link href={href} className="group flex items-center gap-3">
                  <span className="grid size-6 place-items-center rounded-full bg-slate-100 text-xs font-semibold text-slate-600 group-hover:bg-brand-600 group-hover:text-white">
                    {i + 1}
                  </span>
                  <span className="text-slate-700 group-hover:text-slate-900">{label}</span>
                </Link>
              </li>
            ))}
          </ol>
        </Card>
      </div>
    </>
  );
}
