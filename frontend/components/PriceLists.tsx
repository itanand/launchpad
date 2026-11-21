"use client";

import { Pencil, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { useUser } from "@/components/UserProvider";
import { Alert, Badge, Button, Card, CardHeader, Field, Input, Select, Textarea, formatDate } from "@/components/ui";
import { ApiError, opsApi } from "@/lib/api";
import type { ManualPriceList } from "@/lib/types";

const EXAMPLE = "sku,vcpu,ram_gb,monthly,disk_gb\nCloud VPS 10,4,8,5.50,75\nCloud VPS 20,6,12,9.00,100";

function toCsv(l: ManualPriceList) {
  return ["sku,vcpu,ram_gb,monthly,disk_gb", ...l.items.map((i) => `${i.sku},${i.vcpu},${i.ram_gb},${i.monthly},${i.disk_included_gb}`)].join("\n");
}

/** Price lists for providers without a pricing API (Contabo, bare metal). Admins maintain them; everyone sees them. */
export function PriceLists() {
  const user = useUser();
  const admin = user.role === "admin";
  const [data, setData] = useState<{ providers: Record<string, string>; max_age_days: number; lists: ManualPriceList[] } | null>(null);
  const [form, setForm] = useState({ provider: "contabo", region: "", source: "", currency: "USD", csv: "" });
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => opsApi.manualLists().then(setData).catch(() => setData({ providers: {}, max_age_days: 90, lists: [] })), []);
  useEffect(() => {
    load();
  }, [load]);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await opsApi.saveManual(form);
      setEditing(false);
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't save the price list");
    } finally {
      setBusy(false);
    }
  }

  async function remove(l: ManualPriceList) {
    if (!confirm(`Delete the ${l.label} price list for ${l.region}?`)) return;
    await opsApi.deleteManual(l.provider, l.region);
    await load();
  }

  return (
    <Card className="mt-6 overflow-hidden">
      <CardHeader
        title="Price lists you maintain"
        description={`Contabo and bare metal have no pricing API, so their plans are entered here with where the prices came from. Used in estimates, optimisation and monthly reports; flagged for review after ${data?.max_age_days ?? 90} days.`}
        action={admin && !editing ? <Button size="sm" variant="secondary" onClick={() => { setForm({ provider: "contabo", region: "", source: "", currency: "USD", csv: "" }); setEditing(true); }}>Add price list</Button> : undefined}
      />
      <div className="space-y-4 p-6">
        {error && <Alert tone="error">{error}</Alert>}
        {editing && (
          <div className="space-y-3 rounded-xl p-4 ring-1 ring-slate-200">
            <div className="grid gap-3 sm:grid-cols-4">
              <Field label="Provider">
                <Select value={form.provider} onChange={(e) => setForm({ ...form, provider: e.target.value })}>
                  {Object.entries(data?.providers ?? { contabo: "Contabo", bare_metal: "Bare metal / colocation" }).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </Select>
              </Field>
              <Field label="Region or location"><Input value={form.region} onChange={(e) => setForm({ ...form, region: e.target.value })} placeholder="EU, US-central, Mumbai DC" /></Field>
              <Field label="Currency">
                <Select value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value })}>
                  {["USD", "EUR", "INR", "GBP"].map((c) => <option key={c}>{c}</option>)}
                </Select>
              </Field>
              <Field label="Source" hint="Price page and date, or the quote">
                <Input value={form.source} onChange={(e) => setForm({ ...form, source: e.target.value })} placeholder="contabo.com VPS page, 2026-11-19" />
              </Field>
            </div>
            <Field label="Plans (CSV)" hint="sku, vcpu, ram_gb, monthly price, included disk GB. Non-USD prices are converted with ECB daily rates.">
              <Textarea rows={6} className="font-mono text-xs" value={form.csv} placeholder={EXAMPLE} onChange={(e) => setForm({ ...form, csv: e.target.value })} />
            </Field>
            <div className="flex gap-2">
              <Button size="sm" loading={busy} onClick={save} disabled={!form.region || !form.source || !form.csv.trim()}>Save</Button>
              <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>
            </div>
          </div>
        )}
        {data?.lists.length === 0 && !editing && <p className="text-sm text-slate-500">None yet.{admin ? "" : " An admin can add them."}</p>}
        {data?.lists.map((l) => (
          <div key={`${l.provider}-${l.region}`} className="rounded-xl ring-1 ring-slate-200">
            <div className="flex flex-wrap items-center gap-2 border-b border-slate-100 px-4 py-2 text-sm">
              <span className="font-semibold">{l.label}</span>
              <span className="font-mono text-xs text-slate-500">{l.region}</span>
              {l.stale && <Badge tone="amber">review prices</Badge>}
              <span className="text-xs text-slate-500">{l.meta.count} plans · {l.meta.source} · entered by {l.meta.entered_by}{l.fetched_at ? ` on ${formatDate(l.fetched_at)}` : ""}{l.meta.original_currency !== "USD" ? ` · converted from ${l.meta.original_currency}` : ""}</span>
              {admin && (
                <span className="ml-auto flex gap-1">
                  <Button size="sm" variant="ghost" onClick={() => { setForm({ provider: l.provider, region: l.region, source: l.meta.source, currency: "USD", csv: toCsv(l) }); setEditing(true); }}><Pencil className="size-3.5" /></Button>
                  <Button size="sm" variant="ghost" onClick={() => remove(l)}><Trash2 className="size-3.5" /></Button>
                </span>
              )}
            </div>
            <div className="flex flex-wrap gap-2 px-4 py-3 text-xs">
              {l.items.map((i) => (
                <span key={i.sku} className="rounded-md bg-slate-50 px-2 py-1 ring-1 ring-slate-200">
                  <span className="font-medium">{i.sku}</span> · {i.vcpu} vCPU · {i.ram_gb} GB · ${i.monthly.toFixed(2)}/mo
                </span>
              ))}
            </div>
          </div>
        ))}
      </div>
    </Card>
  );
}
