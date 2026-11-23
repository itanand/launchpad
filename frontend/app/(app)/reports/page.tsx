"use client";

import { ArrowRight, FileText } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { TierBadge } from "@/components/brand";
import { RunStatusBadge } from "@/components/runs";
import { Badge, Card, EmptyState, LinkButton, PageHeader, Spinner, formatDate } from "@/components/ui";
import { reportsApi } from "@/lib/api";
import type { ReportListItem } from "@/lib/types";

export default function ReportsPage() {
  const [items, setItems] = useState<ReportListItem[] | null>(null);

  useEffect(() => {
    reportsApi.list().then(setItems).catch(() => setItems([]));
  }, []);

  return (
    <>
      <PageHeader title="Handover reports" description="One per installed deployment: servers, versions, verification, backups, monitoring and where the credentials are kept." />
      {!items ? (
        <Spinner />
      ) : items.length === 0 ? (
        <Card>
          <EmptyState icon={FileText} title="No reports yet" description="A report becomes available once an install succeeds." action={<LinkButton href="/deployments">Go to deployments</LinkButton>} />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-slate-100">
            {items.map((r) => (
              <li key={r.deployment_id}>
                <Link href={`/reports/${r.deployment_id}`} className="flex flex-wrap items-center gap-4 px-6 py-4 hover:bg-slate-50">
                  <div className="grid size-9 place-items-center rounded-lg bg-slate-100 text-slate-900">
                    <FileText className="size-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="font-mono font-medium">{r.site_name}</div>
                    <div className="text-sm text-slate-500">
                      {r.client_name}
                      {r.installed_at && <> · installed {formatDate(r.installed_at)}</>}
                    </div>
                  </div>
                  <TierBadge tier={r.tier} />
                  <Badge>{r.frappe_version}</Badge>
                  {r.verification ? <RunStatusBadge status={r.verification} /> : <Badge tone="amber">not verified</Badge>}
                  <ArrowRight className="size-4 text-slate-300" />
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}
