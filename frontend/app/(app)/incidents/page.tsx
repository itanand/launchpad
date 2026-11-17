"use client";

import { Siren } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { IncidentTable } from "@/components/incidents";
import { Alert, Button, Card, EmptyState, LinkButton, PageHeader, Select, Spinner } from "@/components/ui";
import { ApiError, clientsApi, incidentsApi } from "@/lib/api";
import type { Client, IncidentPage } from "@/lib/types";

const PAGE = 50;

export default function IncidentsPage() {
  const [data, setData] = useState<IncidentPage | null>(null);
  const [clients, setClients] = useState<Client[]>([]);
  const [status, setStatus] = useState("active");
  const [severity, setSeverity] = useState("");
  const [client, setClient] = useState("");
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    clientsApi.list().then(setClients).catch(() => setClients([]));
  }, []);
  const load = useCallback(() => {
    incidentsApi.list({ status, severity, client_id: client, limit: PAGE, offset })
      .then((d) => { setData(d); setError(null); })
      .catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load incidents"));
  }, [status, severity, client, offset]);
  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [load]);

  const reset = (fn: (v: string) => void) => (e: React.ChangeEvent<HTMLSelectElement>) => { fn(e.target.value); setOffset(0); };

  return (
    <>
      <PageHeader
        title="Incidents"
        description="Opened by alert rules, one per problem and target. They resolve on their own when the condition clears, and reopen if it comes back within 30 minutes."
        actions={<LinkButton href="/monitoring/alerts" variant="secondary" size="sm">Alert rules</LinkButton>}
      />
      {data && (
        <div className="mb-4 flex flex-wrap gap-4 text-sm text-slate-600">
          <span><b className="text-red-600 tabular-nums">{data.counts.critical}</b> critical</span>
          <span><b className="text-amber-600 tabular-nums">{data.counts.warning}</b> warning</span>
          <span><b className="tabular-nums">{data.counts.acknowledged}</b> acknowledged</span>
        </div>
      )}
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Select value={status} onChange={reset(setStatus)} className="w-auto" aria-label="Status">
          <option value="active">Active (open + acknowledged)</option>
          <option value="open">Open</option>
          <option value="acknowledged">Acknowledged</option>
          <option value="resolved">Resolved</option>
          <option value="all">All</option>
        </Select>
        <Select value={severity} onChange={reset(setSeverity)} className="w-auto" aria-label="Severity">
          <option value="">Any severity</option>
          <option value="critical">Critical</option>
          <option value="warning">Warning</option>
        </Select>
        <Select value={client} onChange={reset(setClient)} className="w-auto min-w-48" aria-label="Client">
          <option value="">All clients</option>
          {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </Select>
      </div>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}
      {!data ? <Spinner /> : (
        <Card className="overflow-hidden">
          {data.incidents.length ? <IncidentTable incidents={data.incidents} /> : (
            <EmptyState icon={Siren} title={status === "active" ? "No active incidents" : "No incidents match"} description="Alert rules are evaluated every minute against the data the agents send." />
          )}
          {data.total > PAGE && (
            <div className="flex items-center justify-between border-t border-slate-100 px-6 py-3 text-sm text-slate-600">
              <span>{offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}</span>
              <span className="flex gap-2">
                <Button size="sm" variant="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
                <Button size="sm" variant="secondary" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
              </span>
            </div>
          )}
        </Card>
      )}
    </>
  );
}
