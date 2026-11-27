"use client";

import { ArrowRight, Loader2, Plus, Radar, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { Counts, ShieldTabs } from "@/components/Shield";
import { Alert, Badge, Button, Card, CardHeader, EmptyState, Field, Input, PageHeader, Select, Spinner, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, clientsApi, shieldApi, type ScanProfile } from "@/lib/api";
import type { Client, ClientExposure, ExposureScanInfo } from "@/lib/types";

const msg = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");
const PROFILES: [ScanProfile, string][] = [["top100", "Top 100 ports (about a minute)"], ["top1000", "Top 1000 ports (a few minutes)"], ["full", "All 65535 ports (up to an hour)"]];

export default function ExposurePage() {
  return <Suspense fallback={<Spinner />}><Exposure /></Suspense>;
}

function Exposure() {
  const params = useSearchParams();
  const router = useRouter();
  const [clients, setClients] = useState<Client[] | null>(null);
  const clientId = params.get("client") ?? clients?.[0]?.id ?? null;

  useEffect(() => { clientsApi.list().then(setClients).catch(() => setClients([])); }, []);

  return (
    <>
      <PageHeader title="Shield" description="External TCP port scans from Launchpad of a client's own servers, or addresses an admin authorised. Compares what's open with what the server should expose." />
      <ShieldTabs />
      {!clients ? <Spinner /> : clients.length === 0 ? (
        <Card><EmptyState icon={Radar} title="No clients yet" description="Add a client and its servers first." /></Card>
      ) : (
        <>
          <div className="mb-6 flex items-center gap-3">
            <span className="text-sm text-slate-500">Client</span>
            <Select className="w-72" value={clientId ?? ""} onChange={(e) => router.replace(`/shield/exposure?client=${e.target.value}`)}>
              {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </Select>
          </div>
          {clientId && <ClientExposurePanel key={clientId} clientId={clientId} />}
        </>
      )}
    </>
  );
}

function ClientExposurePanel({ clientId }: { clientId: string }) {
  const user = useUser();
  const router = useRouter();
  const [data, setData] = useState<ClientExposure | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [profile, setProfile] = useState<ScanProfile>("top1000");
  const [busy, setBusy] = useState<string | null>(null);
  const load = useCallback(() => shieldApi.exposure(clientId).then(setData).catch((e) => setError(msg(e))), [clientId]);
  useEffect(() => { load(); }, [load]);

  const running = (data?.scans ?? []).some((s) => s.status === "queued" || s.status === "running");
  useEffect(() => {
    if (!running) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [running, load]);

  if (!data) return error ? <Alert tone="error">{error}</Alert> : <Spinner />;

  async function scan(address: string) {
    setBusy(address); setError(null);
    try {
      const s = await shieldApi.scan(clientId, address, profile);
      router.push(`/shield/exposure/${s.id}`);
    } catch (e) { setError(msg(e)); setBusy(null); }
  }
  async function remove(targetId: string, address: string) {
    if (!confirm(`Remove ${address} from the scan scope? It can't be scanned again until an admin adds it back.`)) return;
    try { await shieldApi.removeTarget(targetId); load(); } catch (e) { setError(msg(e)); }
  }

  return (
    <div className="space-y-6">
      {error && <Alert tone="error">{error}</Alert>}
      <Card className="overflow-hidden">
        <CardHeader title="Scan scope"
          description="Only these addresses can be scanned: the client's registered servers, and addresses an admin added with a recorded authorisation. Anything else is refused and audited."
          action={<Select className="w-64" value={profile} onChange={(e) => setProfile(e.target.value as ScanProfile)}>
            {PROFILES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </Select>} />
        {data.targets.length === 0 ? (
          <div className="px-6 pb-5 text-sm text-slate-500">No servers with a public IP yet{user.role === "admin" ? ", and nothing in the scope. Add an address below." : ". An admin can add addresses to the scope."}</div>
        ) : (
          <ul className="divide-y divide-slate-100">
            {data.targets.map((t) => (
              <li key={t.address} className="flex flex-wrap items-center gap-3 px-6 py-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-sm font-medium">{t.address}</span>
                    <Badge tone={t.kind === "server" ? "slate" : "violet"}>{t.kind === "server" ? "registered server" : "scan scope"}</Badge>
                  </div>
                  <div className="text-xs text-slate-500">
                    {t.label} · expected open: {t.expected_ports.length ? t.expected_ports.join(", ") : "none"}
                    {t.reference && <> · authorised: {t.reference}{t.authorised_at ? ` (${formatDate(t.authorised_at)})` : ""}</>}
                  </div>
                </div>
                {t.kind === "scope" && user.role === "admin" && t.target_id && (
                  <Button variant="ghost" size="sm" onClick={() => remove(t.target_id!, t.address)} title="Remove from the scope"><Trash2 className="size-4" /></Button>
                )}
                <Button variant="secondary" size="sm" onClick={() => scan(t.address)} loading={busy === t.address}><Radar className="size-4" /> Scan</Button>
              </li>
            ))}
          </ul>
        )}
      </Card>

      {user.role === "admin" && <AddScope clientId={clientId} onAdded={load} />}

      <Schedule clientId={clientId} data={data} onSaved={load} />

      <Card className="overflow-hidden">
        <CardHeader title="Scans" description="Newest first. Each scan is compared with the previous one of the same address." />
        {data.scans.length === 0 ? <div className="px-6 pb-5 text-sm text-slate-500">No scans yet.</div> : (
          <ul className="divide-y divide-slate-100">{data.scans.map((s) => <ScanRow key={s.id} s={s} />)}</ul>
        )}
      </Card>
    </div>
  );
}

function ScanRow({ s }: { s: ExposureScanInfo }) {
  const active = s.status === "queued" || s.status === "running";
  return (
    <li>
      <Link href={`/shield/exposure/${s.id}`} className="flex flex-wrap items-center gap-3 px-6 py-3 hover:bg-slate-50">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-mono font-medium">{s.address}</span>
            {s.address !== s.ip && <span className="font-mono text-xs text-slate-500">{s.ip}</span>}
            {active ? <Badge tone="sky"><Loader2 className="size-3 animate-spin" /> {s.status}</Badge>
              : s.status === "failed" ? <Badge tone="red">failed</Badge> : <Counts s={s.summary} />}
            {!!s.changes.opened?.length && <Badge tone="red">newly open: {s.changes.opened.join(", ")}</Badge>}
            {!!s.changes.closed?.length && <Badge tone="green">closed: {s.changes.closed.join(", ")}</Badge>}
          </div>
          <div className="text-xs text-slate-500">
            {formatDate(s.created_at)} · {s.profile} · {s.trigger === "schedule" ? "scheduled" : "manual"}
            {s.summary.open_ports && ` · open: ${s.summary.open_ports.join(", ") || "none"}`}
            {s.error && <span className="text-red-600"> · {s.error.slice(0, 140)}</span>}
          </div>
        </div>
        <ArrowRight className="size-4 text-slate-300" />
      </Link>
    </li>
  );
}

function AddScope({ clientId, onAdded }: { clientId: string; onAdded: () => void }) {
  const [address, setAddress] = useState("");
  const [label, setLabel] = useState("");
  const [reference, setReference] = useState("");
  const [ports, setPorts] = useState("22, 80, 443");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      const expected = ports.split(/[\s,]+/).filter(Boolean).map(Number);
      if (expected.some((p) => !Number.isInteger(p) || p < 1 || p > 65535)) throw new ApiError(422, "Expected ports must be numbers from 1 to 65535");
      await shieldApi.addTarget(clientId, { address: address.trim(), label: label.trim() || null, reference: reference.trim(), expected_ports: expected });
      setAddress(""); setLabel(""); setReference("");
      onAdded();
    } catch (e2) { setError(msg(e2)); } finally { setBusy(false); }
  }

  return (
    <Card>
      <CardHeader title="Add to the scan scope" description="Admins only. For addresses that aren't registered servers (e.g. a load balancer or a client's own host). Record who authorised the scan: it's kept with every scan and in the audit log." />
      <form onSubmit={submit} className="grid gap-4 px-6 pb-5 sm:grid-cols-2">
        <Field label="Public IP or hostname"><Input value={address} onChange={(e) => setAddress(e.target.value)} placeholder="203.0.113.10 or lb.client.com" required /></Field>
        <Field label="Label" hint="Optional"><Input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Client's load balancer" /></Field>
        <Field label="Authorisation" hint="Who allowed it, and where: ticket, contract clause or email.">
          <Input value={reference} onChange={(e) => setReference(e.target.value)} placeholder="Email from client CTO, 2026-11-27, ticket OPS-123" required minLength={5} />
        </Field>
        <Field label="Ports meant to be open" hint="Anything else is a finding."><Input value={ports} onChange={(e) => setPorts(e.target.value)} /></Field>
        {error && <Alert tone="error" className="sm:col-span-2">{error}</Alert>}
        <div className="sm:col-span-2"><Button type="submit" loading={busy}><Plus className="size-4" /> Add to scope</Button></div>
      </form>
    </Card>
  );
}

function Schedule({ clientId, data, onSaved }: { clientId: string; data: ClientExposure; onSaved: () => void }) {
  const [frequency, setFrequency] = useState(data.schedule.frequency);
  const [profile, setProfile] = useState<ScanProfile>((data.schedule.profile as ScanProfile) ?? "top1000");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  async function save() {
    setBusy(true); setError(null); setSaved(false);
    try { await shieldApi.setSchedule(clientId, frequency, profile); setSaved(true); onSaved(); } catch (e) { setError(msg(e)); } finally { setBusy(false); }
  }

  return (
    <Card>
      <CardHeader title="Scheduled scans" description="Scans every address in the scope. A newly opened unexpected port raises an incident (Monitoring alerts)." />
      <div className="flex flex-wrap items-end gap-4 px-6 pb-5">
        <Field label="How often">
          <Select className="w-40" value={frequency} onChange={(e) => setFrequency(e.target.value)}>
            <option value="off">Off</option><option value="daily">Daily</option><option value="weekly">Weekly</option><option value="monthly">Monthly</option>
          </Select>
        </Field>
        <Field label="Ports">
          <Select className="w-64" value={profile} onChange={(e) => setProfile(e.target.value as ScanProfile)} disabled={frequency === "off"}>
            {PROFILES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </Select>
        </Field>
        <Button variant="secondary" onClick={save} loading={busy}>Save</Button>
        <div className="text-xs text-slate-500">
          {data.schedule.next_run_at ? `Next: ${formatDate(data.schedule.next_run_at)}` : "Not scheduled"}
          {data.schedule.last_run_at && ` · last: ${formatDate(data.schedule.last_run_at)}`}
          {saved && <span className="ml-2 text-emerald-600">Saved</span>}
        </div>
        {error && <Alert tone="error" className="w-full">{error}</Alert>}
      </div>
    </Card>
  );
}
