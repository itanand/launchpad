"use client";

import { ArrowRight, Globe, Plus, Server as ServerIcon } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { AppHealth, SetupForm, Usage } from "@/components/Hosting";
import { Badge, Button, Card, CardHeader, EmptyState, PageHeader, Spinner } from "@/components/ui";
import { hostingApi } from "@/lib/api";
import type { HostedAppSummary, HostingSetup } from "@/lib/types";

export default function HostingPage() {
  const [setups, setSetups] = useState<HostingSetup[] | null>(null);
  const [apps, setApps] = useState<HostedAppSummary[]>([]);
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    hostingApi.setups().then(setSetups).catch(() => setSetups([]));
    hostingApi.overview().then(setApps).catch(() => setApps([]));
  }, []);

  return (
    <>
      <PageHeader
        title="App hosting"
        description="Deploy web apps (static, React, Next.js, Node.js, Python or your own Dockerfile) from git onto the client's hosting servers, with their own domains, HTTPS and environment variables."
        actions={!creating && <Button onClick={() => setCreating(true)}><Plus className="size-4" /> New hosting setup</Button>}
      />
      {creating && <div className="mb-6"><SetupForm onDone={() => setCreating(false)} /></div>}
      {setups === null ? <Spinner /> : setups.length === 0 && !creating ? (
        <Card>
          <EmptyState icon={Globe} title="No hosting servers yet"
            description="Add a client's hosting server (separate from its Frappe servers), prepare it, then add apps."
            action={<Button onClick={() => setCreating(true)}><Plus className="size-4" /> New hosting setup</Button>} />
        </Card>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {setups.map((s) => (
            <Link key={s.id} href={`/hosting/setups/${s.id}`}>
              <Card className="h-full px-6 py-5 transition hover:border-brand-300 hover:shadow-md">
                <div className="flex items-start gap-3">
                  <ServerIcon className="mt-0.5 size-5 text-slate-400" />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold">{s.name}</span>
                      {s.production && <Badge tone="red">production</Badge>}
                      {s.ready ? <Badge tone="green" dot>prepared</Badge> : <Badge tone="amber">not prepared</Badge>}
                    </div>
                    <div className="mt-1 text-sm text-slate-500">
                      {s.client_name} · {s.project_name} / {s.stage_name} · {s.servers.map((x) => x.hostname).join(", ")}
                    </div>
                    <div className="mt-2 text-sm text-slate-600">{typeof s.apps === "number" ? s.apps : s.apps.length} app(s)</div>
                  </div>
                  <ArrowRight className="size-4 text-slate-400" />
                </div>
              </Card>
            </Link>
          ))}
        </div>
      )}
      {apps.length > 0 && (
        <Card className="mt-6 overflow-hidden">
          <CardHeader title="Apps" description="Health from the hosting servers every 5 minutes. Down apps open an incident." />
          <ul className="divide-y divide-slate-100">
            {apps.map((a) => (
              <li key={a.id}>
                <Link href={`/hosting/apps/${a.id}`} className="flex flex-wrap items-center gap-3 px-6 py-3 hover:bg-slate-50">
                  <span className="font-mono text-sm font-medium">{a.name}</span>
                  {a.preview_key && <Badge tone="sky">preview</Badge>}
                  <AppHealth status={a.status} state={a.state} />
                  <span className="text-sm text-slate-500">{a.domains[0]}</span>
                  <span className="ml-auto text-xs text-slate-400">{a.client_name} · {a.setup_name}</span>
                  <Usage state={a.state} />
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}
