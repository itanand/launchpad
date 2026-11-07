"use client";

import { Plus, Rocket, Search } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import { EnvBadge, StatusBadge, TierBadge } from "@/components/brand";
import { Card, EmptyState, Input, LinkButton, PageHeader, Select, Spinner, formatDate } from "@/components/ui";
import { deploymentsApi } from "@/lib/api";
import type { DeploymentSummary } from "@/lib/types";

export default function DeploymentsPage() {
  const [deps, setDeps] = useState<DeploymentSummary[] | null>(null);
  const [q, setQ] = useState("");
  const [tier, setTier] = useState("");

  useEffect(() => {
    deploymentsApi.list(undefined, "install").then(setDeps).catch(() => setDeps([]));
  }, []);

  const rows = useMemo(
    () =>
      (deps ?? []).filter(
        (d) =>
          (!tier || String(d.tier) === tier) &&
          `${d.site_name} ${d.client_name} ${d.name}`.toLowerCase().includes(q.toLowerCase()),
      ),
    [deps, q, tier],
  );

  return (
    <>
      <PageHeader
        title="Deployments"
        description="Every site we're setting up, across all clients."
        actions={
          <LinkButton href="/deployments/new">
            <Plus className="size-4" /> New deployment
          </LinkButton>
        }
      />
      {!deps ? (
        <Spinner />
      ) : deps.length === 0 ? (
        <Card>
          <EmptyState
            icon={Rocket}
            title="No deployments yet"
            description="The wizard walks you through site details, tier selection and servers."
            action={<LinkButton href="/deployments/new">Start the wizard</LinkButton>}
          />
        </Card>
      ) : (
        <>
          <div className="mb-4 flex flex-wrap gap-3">
            <div className="relative w-full max-w-xs">
              <Search className="pointer-events-none absolute top-2.5 left-3 size-4 text-slate-400" />
              <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search site or client" className="pl-9" />
            </div>
            <Select value={tier} onChange={(e) => setTier(e.target.value)} className="w-36">
              <option value="">All tiers</option>
              <option value="1">Tier 1</option>
              <option value="2">Tier 2</option>
              <option value="3">Tier 3</option>
            </Select>
          </div>
          <Card className="overflow-hidden">
            <div className="overflow-x-auto">
              <table className="min-w-full text-sm">
                <thead className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                  <tr>
                    <th className="px-6 py-3">Site</th>
                    <th className="px-6 py-3">Client</th>
                    <th className="px-6 py-3">Version</th>
                    <th className="px-6 py-3">Tier</th>
                    <th className="px-6 py-3">Status</th>
                    <th className="px-6 py-3">Created</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {rows.map((d) => (
                    <tr key={d.id} className="hover:bg-slate-50">
                      <td className="px-6 py-3.5">
                        <Link href={`/deployments/${d.id}`} className="font-medium text-slate-900 hover:text-brand-600">
                          {d.site_name}
                        </Link>
                        <div className="flex items-center gap-2 text-xs text-slate-500">
                          {d.name}
                          {d.is_production && <EnvBadge env="production" />}
                        </div>
                      </td>
                      <td className="px-6 py-3.5">
                        <Link href={`/clients/${d.client_id}`} className="text-slate-700 hover:text-brand-600">
                          {d.client_name}
                        </Link>
                      </td>
                      <td className="px-6 py-3.5 font-mono text-xs">{d.frappe_version}</td>
                      <td className="px-6 py-3.5">
                        <TierBadge tier={d.tier} />
                      </td>
                      <td className="px-6 py-3.5">
                        <StatusBadge status={d.status} />
                      </td>
                      <td className="px-6 py-3.5 whitespace-nowrap text-slate-500">{formatDate(d.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {rows.length === 0 && <p className="py-10 text-center text-sm text-slate-500">No deployments match your filters.</p>}
          </Card>
        </>
      )}
    </>
  );
}
