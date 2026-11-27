"use client";

import { Radar, Search } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { ShieldTabs } from "@/components/Shield";
import { Alert, Badge, Button, Card, CardHeader, Input, PageHeader } from "@/components/ui";
import { ApiError, shieldApi } from "@/lib/api";
import type { LookupResult } from "@/lib/types";

export default function LookupPage() {
  const [q, setQ] = useState("");
  const [res, setRes] = useState<LookupResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function go(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError(null);
    try { setRes(await shieldApi.lookup(q.trim())); } catch (e2) { setError(e2 instanceof ApiError ? e2.message : "Lookup failed"); setRes(null); }
    finally { setBusy(false); }
  }

  return (
    <>
      <PageHeader title="Shield" description="Who an IP address or hostname belongs to: DNS both ways, location and network owner, cloud provider, and whether it's one of our servers. Passive: nothing is sent to the address." />
      <ShieldTabs />
      <form onSubmit={go} className="mb-6 flex max-w-xl gap-2">
        <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="203.0.113.10 or erp.client.com" required />
        <Button type="submit" loading={busy}><Search className="size-4" /> Look up</Button>
      </form>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}
      {res && (
        <>
          {res.kind === "hostname" && !res.resolves && <Alert tone="warning" className="mb-4">{res.query} doesn&apos;t resolve.</Alert>}
          <div className="space-y-4">
            {res.addresses.map((a) => (
              <Card key={a.ip}>
                <CardHeader title={<span className="flex flex-wrap items-center gap-2 font-mono">{a.ip}
                  <Badge tone={a.public ? "slate" : "violet"}>{a.public ? `public IPv${a.version}` : "private / reserved"}</Badge>
                  {a.provider && <Badge tone="sky">{a.provider.label}</Badge>}</span>}
                  description={res.kind === "hostname" ? `${res.query} resolves to this address` : undefined} />
                <dl className="grid gap-x-6 gap-y-2 px-6 pb-5 text-sm sm:grid-cols-2">
                  <Row k="Reverse DNS" v={a.reverse_dns ?? "none"} mono />
                  <Row k="Location" v={a.place ?? (a.public ? "unknown (GeoIP files not downloaded yet?)" : "private network")} />
                  <Row k="Network owner" v={a.org ? `${a.org}${a.asn ? ` (AS${a.asn})` : ""}` : "unknown"} />
                  <Row k="Region" v={a.geo?.region ?? "–"} />
                </dl>
                <div className="border-t border-slate-100 px-6 py-4 text-sm">
                  {a.servers.length === 0 && a.scan_scope.length === 0 ? (
                    <span className="text-slate-500">Not a registered server, and not in any client&apos;s scan scope: it can&apos;t be port-scanned from Launchpad.</span>
                  ) : (
                    <ul className="space-y-1.5">
                      {a.servers.map((s) => (
                        <li key={s.server_id} className="flex flex-wrap items-center gap-2">
                          <Badge tone="green">our server</Badge>
                          <span className="font-medium">{s.hostname}</span>
                          <span className="text-slate-500">{s.roles.join(", ")} · {s.environment} · matched by {s.match.replace("_", " ")}</span>
                          <Link href={`/deployments/${s.deployment_id}`} className="text-slate-600 underline">{s.site_name}</Link>
                          {a.public && <Link href={`/shield/exposure?client=${s.client_id}`} className="inline-flex items-center gap-1 text-slate-600 underline"><Radar className="size-3" /> scan</Link>}
                        </li>
                      ))}
                      {a.scan_scope.map((t) => (
                        <li key={t.target_id} className="flex flex-wrap items-center gap-2">
                          <Badge tone="violet">in scan scope</Badge>
                          <span>{t.label ?? t.address}</span>
                          <Link href={`/shield/exposure?client=${t.client_id}`} className="text-slate-600 underline">exposure</Link>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </Card>
            ))}
          </div>
          <div className="mt-4 text-xs text-slate-400">{res.attribution}</div>
        </>
      )}
    </>
  );
}

function Row({ k, v, mono }: { k: string; v: string; mono?: boolean }) {
  return (
    <div className="flex gap-3">
      <dt className="w-32 shrink-0 text-slate-500">{k}</dt>
      <dd className={mono ? "font-mono text-xs leading-5" : ""}>{v}</dd>
    </div>
  );
}
