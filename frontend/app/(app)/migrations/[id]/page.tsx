"use client";

import { ArrowLeft, ArrowRight, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useCallback, useEffect, useState } from "react";

import { EnvBadge } from "@/components/brand";
import { CheckPanel, Checklist, MIGRATION_TONE, MigrationRuns, RollbackCard } from "@/components/migrations";
import { Alert, Badge, Button, Card, Spinner } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, migrationsApi } from "@/lib/api";
import type { MigrationDetail } from "@/lib/types";

export default function MigrationPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const user = useUser();
  const [mig, setMig] = useState<MigrationDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    migrationsApi.get(id).then(setMig).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load the migration"));
  }, [id]);
  useEffect(load, [load]);
  useEffect(() => {
    if (!mig?.runs.some((r) => ["pending", "approved", "running"].includes(r.status))) return;
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [mig, load]);

  async function remove() {
    if (!mig || !confirm(`Delete the migration record "${mig.name}"? Nothing on the servers changes.`)) return;
    try {
      await migrationsApi.remove(mig.id);
      router.push("/migrations");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not delete");
    }
  }

  if (error) return <Alert tone="error">{error}</Alert>;
  if (!mig) return <Spinner />;
  const isAdmin = user?.role === "admin";
  return (
    <>
      <Link href="/migrations" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Migrations
      </Link>
      <div className="mb-8 flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="text-sm text-slate-500">{mig.client_name}</div>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight">{mig.name}</h1>
          <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
            <Badge tone={MIGRATION_TONE[mig.status] ?? "slate"}>{mig.status_label}</Badge>
            {mig.purpose === "upgrade" && <Badge tone="violet">major upgrade</Badge>}
            {mig.production && <EnvBadge env="production" />}
            <Badge>{mig.transfer === "direct" ? "server to server" : "through S3"}</Badge>
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2 text-sm text-slate-600">
            {mig.source_deployment_id ? (
              <Link className="font-mono underline-offset-2 hover:underline" href={`/deployments/${mig.source_deployment_id}`}>{mig.source_site}</Link>
            ) : (
              <span>s3://{mig.settings.s3?.bucket}/{mig.settings.s3?.prefix}</span>
            )}
            <ArrowRight className="size-4 text-slate-400" />
            <Link className="font-mono underline-offset-2 hover:underline" href={`/deployments/${mig.target_deployment_id}`}>{mig.target_site}</Link>
            <span className="text-slate-400">({mig.target_name}, {mig.target_frappe_version})</span>
          </div>
        </div>
        <Button variant="danger" size="sm" onClick={remove}><Trash2 className="size-4" /> Delete</Button>
      </div>
      {mig.notes && <Card className="mb-6 p-4 text-sm whitespace-pre-wrap text-slate-600">{mig.notes}</Card>}
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <CheckPanel mig={mig} isAdmin={isAdmin} onChange={load} />
          <Checklist mig={mig} onChange={load} />
        </div>
        <div className="space-y-6">
          <MigrationRuns mig={mig} />
          <RollbackCard mig={mig} isAdmin={isAdmin} onChange={load} />
        </div>
      </div>
    </>
  );
}
