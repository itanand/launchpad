"use client";

import { ArrowRight, Calculator, Plus, Sparkles } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { TierBadge } from "@/components/brand";
import { Badge, Card, EmptyState, LinkButton, PageHeader, Spinner, formatDate } from "@/components/ui";
import { intakesApi } from "@/lib/api";
import type { Intake } from "@/lib/types";

export default function IntakesPage() {
  const [items, setItems] = useState<Intake[] | null>(null);
  useEffect(() => {
    intakesApi.list().then(setItems).catch(() => setItems([]));
  }, []);

  return (
    <>
      <PageHeader
        title="Sizing"
        description="Client intakes: users, modules, integrations, data. Each gives a recommended tier and server sizes that pre-fill a deployment."
        actions={<LinkButton href="/intakes/new"><Plus className="size-4" /> New intake</LinkButton>}
      />
      {!items ? (
        <Spinner />
      ) : items.length === 0 ? (
        <Card>
          <EmptyState icon={Calculator} title="No intakes yet" description="Describe a client's needs, or paste their notes and let Claude draft it." action={<LinkButton href="/intakes/new">New intake</LinkButton>} />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-slate-100">
            {items.map((i) => (
              <li key={i.id}>
                <Link href={`/intakes/${i.id}`} className="flex flex-wrap items-center gap-4 px-6 py-4 hover:bg-slate-50">
                  <div className="grid size-9 place-items-center rounded-lg bg-slate-100 text-slate-900">
                    <Calculator className="size-4" />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="font-medium">{i.name}</div>
                    <div className="text-sm text-slate-500">
                      {i.client_name} · {i.data.total_users} users, {i.data.concurrent_users} concurrent · {formatDate(i.created_at)}
                    </div>
                  </div>
                  {i.source === "claude" && <Badge tone="violet"><Sparkles className="size-3" /> from notes</Badge>}
                  <TierBadge tier={i.recommendation.recommended_tier} />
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
