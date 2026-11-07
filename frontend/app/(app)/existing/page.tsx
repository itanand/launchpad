"use client";

import { ArrowRight, Eye, Plus, Search } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import { EnvBadge } from "@/components/brand";
import { ExistingStatusBadge } from "@/components/ExistingSetup";
import { Card, EmptyState, Input, LinkButton, PageHeader, Select, Spinner } from "@/components/ui";
import { deploymentsApi } from "@/lib/api";
import type { DeploymentSummary } from "@/lib/types";

export default function ExistingSetupsPage() {
  const [deps, setDeps] = useState<DeploymentSummary[] | null>(null);
  const [q, setQ] = useState("");
  const [client, setClient] = useState("");

  useEffect(() => {
    deploymentsApi.list(undefined, "existing").then(setDeps).catch(() => setDeps([]));
  }, []);

  const clients = useMemo(() => [...new Map((deps ?? []).map((d) => [d.client_id, d.client_name])).entries()], [deps]);
  const groups = useMemo(() => {
    const rows = (deps ?? []).filter(
      (d) => (!client || d.client_id === client) && `${d.site_name} ${d.client_name} ${d.name} ${d.project_name ?? ""}`.toLowerCase().includes(q.toLowerCase()),
    );
    const out = new Map<string, { client: string; project: string; rows: DeploymentSummary[] }>();
    for (const d of rows) {
      const key = `${d.client_id}:${d.project_id ?? ""}`;
      if (!out.has(key)) out.set(key, { client: d.client_name, project: d.project_name ?? "No project", rows: [] });
      out.get(key)!.rows.push(d);
    }
    return [...out.values()].sort((a, b) => `${a.client}${a.project}`.localeCompare(`${b.client}${b.project}`));
  }, [deps, q, client]);

  return (
    <>
      <PageHeader
        title="Existing setups"
        description="Client sites that are already running. Launchpad only monitors them: it never runs install steps on their servers."
        actions={
          <LinkButton href="/existing/new">
            <Plus className="size-4" /> Add existing setup
          </LinkButton>
        }
      />
      {!deps ? (
        <Spinner />
      ) : deps.length === 0 ? (
        <Card>
          <EmptyState
            icon={Eye}
            title="No existing setups yet"
            description="Add a client's running servers to watch their health, workers, scheduler and backups without changing anything."
            action={<LinkButton href="/existing/new">Add existing setup</LinkButton>}
          />
        </Card>
      ) : (
        <>
          <div className="mb-4 flex flex-wrap gap-3">
            <div className="relative w-full max-w-xs">
              <Search className="pointer-events-none absolute top-2.5 left-3 size-4 text-slate-400" />
              <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search site, client or project" className="pl-9" />
            </div>
            <Select value={client} onChange={(e) => setClient(e.target.value)} className="w-auto min-w-56">
              <option value="">All clients</option>
              {clients.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </Select>
          </div>
          <div className="space-y-6">
            {groups.map((g) => (
              <Card key={`${g.client}-${g.project}`} className="overflow-hidden">
                <div className="border-b border-slate-100 px-6 py-3 text-sm">
                  <span className="font-semibold">{g.client}</span>
                  <span className="text-slate-400"> / </span>
                  <span className="text-slate-600">{g.project}</span>
                </div>
                <ul className="divide-y divide-slate-100">
                  {g.rows.map((d) => (
                    <li key={d.id}>
                      <Link href={`/deployments/${d.id}`} className="flex items-center gap-4 px-6 py-4 hover:bg-slate-50">
                        <div className="min-w-0 flex-1">
                          <div className="truncate font-mono font-medium">{d.site_name}</div>
                          <div className="text-sm text-slate-500">
                            {d.name} · {d.server_count} server{d.server_count === 1 ? "" : "s"}
                            {d.frappe_version !== "unknown" && <> · Frappe {d.frappe_version}</>}
                          </div>
                        </div>
                        {d.stage_name && <span className="text-sm text-slate-600">{d.stage_name}</span>}
                        {d.is_production && <EnvBadge env="production" />}
                        <ExistingStatusBadge status={d.status} />
                        <ArrowRight className="size-4 text-slate-300" />
                      </Link>
                    </li>
                  ))}
                </ul>
              </Card>
            ))}
          </div>
        </>
      )}
    </>
  );
}
