"use client";

import { ArrowLeft, Cloud, Rocket, Sparkles, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useEffect, useState } from "react";

import { Reasons, TierCards } from "@/components/Sizing";
import { Alert, Badge, Button, Card, LinkButton, Spinner, formatDate } from "@/components/ui";
import { ApiError, intakesApi } from "@/lib/api";
import type { Intake } from "@/lib/types";

export default function IntakePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const [i, setI] = useState<Intake | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    intakesApi.get(id).then(setI).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the intake"));
  }, [id]);

  async function remove() {
    if (!i || !confirm(`Delete the intake "${i.name}"?`)) return;
    await intakesApi.remove(i.id);
    router.push("/intakes");
  }

  if (error) return <Alert tone="error">{error}</Alert>;
  if (!i) return <Spinner />;
  const d = i.data;
  const facts: [string, string][] = [
    ["Users", `${d.total_users} total, ${d.concurrent_users} concurrent`],
    ["Modules", d.modules.join(", ") || "-"],
    ["Integrations", d.integrations.join(", ") || "none"],
    ["Background jobs", d.background_jobs],
    ["Data", `${d.data_volume_gb} GB now, +${d.yearly_growth_gb} GB/year`],
    ["Transactions/day", d.transactions_per_day ? String(d.transactions_per_day) : "-"],
    ["Environment", `${d.production ? "Production" : "Non-production"}${d.high_availability ? ", high availability" : ""}`],
  ];

  return (
    <>
      <Link href="/intakes" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Sizing
      </Link>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-sm font-medium text-brand-600">{i.client_name}</div>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight">{i.name}</h1>
          <div className="mt-2 flex items-center gap-2 text-sm text-slate-500">
            {i.source === "claude" && <Badge tone="violet"><Sparkles className="size-3" /> drafted from notes, reviewed</Badge>}
            {formatDate(i.created_at)}
          </div>
        </div>
        <div className="flex gap-2">
          <LinkButton href={`/costs?intake=${i.id}`} variant="secondary">Compare cloud costs</LinkButton>
          <Button variant="danger" size="md" onClick={remove}><Trash2 className="size-4" /></Button>
        </div>
      </div>

      <div className="mb-8 grid gap-6 lg:grid-cols-[1fr_22rem]">
        <Reasons rec={i.recommendation} />
        <Card className="p-5">
          <dl className="space-y-2 text-sm">
            {facts.map(([k, v]) => (
              <div key={k} className="flex justify-between gap-4">
                <dt className="text-slate-500">{k}</dt>
                <dd className="text-right font-medium text-slate-800">{v}</dd>
              </div>
            ))}
          </dl>
        </Card>
      </div>

      <TierCards
        rec={i.recommendation}
        action={(t) => (
          <div className="space-y-2">
            <LinkButton href={`/deployments/new?intake=${i.id}&tier=${t}`} variant={t === i.recommendation.recommended_tier ? "primary" : "secondary"} className="w-full">
              <Rocket className="size-4" /> Create Tier {t} deployment
            </LinkButton>
            <LinkButton href={`/infrastructure/new?client=${i.client_id}&intake=${i.id}&tier=${t}`} variant="ghost" size="sm" className="w-full"
              title="Create the servers with Terraform in the client's AWS, Azure or Google Cloud account first">
              <Cloud className="size-4" /> Build the servers in the cloud
            </LinkButton>
          </div>
        )}
      />
    </>
  );
}
