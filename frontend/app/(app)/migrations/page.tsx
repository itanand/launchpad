"use client";

import { ArrowRight, ArrowRightLeft, Plus } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { EnvBadge } from "@/components/brand";
import { MIGRATION_TONE as STATUS_TONE } from "@/components/migrations";
import { Badge, Card, EmptyState, LinkButton, PageHeader, Spinner } from "@/components/ui";
import { migrationsApi } from "@/lib/api";
import type { MigrationSummary } from "@/lib/types";

export default function MigrationsPage() {
  const [rows, setRows] = useState<MigrationSummary[] | null>(null);
  useEffect(() => {
    migrationsApi.list().then(setRows).catch(() => setRows([]));
  }, []);

  return (
    <>
      <PageHeader
        title="Migrations"
        description="Move a client's site, with all its data, onto a setup Launchpad built: compatibility check, approved migration, checks, cutover and rollback."
        actions={<LinkButton href="/migrations/new"><Plus className="size-4" /> New migration</LinkButton>}
      />
      {!rows ? (
        <Spinner />
      ) : rows.length === 0 ? (
        <Card>
          <EmptyState icon={ArrowRightLeft} title="No migrations yet"
            description="Install the target setup first, then migrate the client's site from its current server or from backup files in their S3 bucket."
            action={<LinkButton href="/migrations/new">New migration</LinkButton>} />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-slate-100">
            {rows.map((m) => (
              <li key={m.id}>
                <Link href={`/migrations/${m.id}`} className="flex flex-wrap items-center gap-4 px-6 py-4 hover:bg-slate-50">
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium">{m.name}</div>
                    <div className="text-sm text-slate-500">
                      {m.client_name} · {m.source_kind === "s3" ? "backup in S3" : `${m.source_name} (${m.source_site})`} →{" "}
                      <span className="font-mono">{m.target_site}</span> on {m.target_name}
                    </div>
                  </div>
                  {m.purpose === "upgrade" && <Badge tone="violet">major upgrade</Badge>}
                  {m.production && <EnvBadge env="production" />}
                  <Badge tone={STATUS_TONE[m.status] ?? "slate"}>{m.status_label}</Badge>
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
