"use client";

import { ArrowLeft, Save, Sparkles } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";

import { Reasons, TierCards } from "@/components/Sizing";
import { Alert, Button, Card, CardHeader, Field, Input, Select, Spinner, Textarea, Toggle, cx } from "@/components/ui";
import { ApiError, clientsApi, intakesApi } from "@/lib/api";
import { MODULES, type Client, type IntakeSpec, type JobLoad, type Module, type Recommendation } from "@/lib/types";

type FormState = {
  total_users: string;
  concurrent_users: string;
  modules: Module[];
  integrations: string;
  background_jobs: JobLoad;
  data_volume_gb: string;
  yearly_growth_gb: string;
  transactions_per_day: string;
  production: boolean;
  high_availability: boolean;
  notes: string;
};

const EMPTY: FormState = {
  total_users: "", concurrent_users: "", modules: ["accounting"], integrations: "", background_jobs: "medium",
  data_volume_gb: "5", yearly_growth_gb: "5", transactions_per_day: "", production: true, high_availability: false, notes: "",
};

function toSpec(f: FormState): IntakeSpec | null {
  const total = Number(f.total_users);
  const conc = Number(f.concurrent_users);
  if (!total || !conc || conc > total) return null;
  return {
    total_users: total,
    concurrent_users: conc,
    modules: f.modules,
    integrations: f.integrations.split(/[,\n]/).map((s) => s.trim()).filter(Boolean),
    background_jobs: f.background_jobs,
    data_volume_gb: Number(f.data_volume_gb) || 0,
    yearly_growth_gb: Number(f.yearly_growth_gb) || 0,
    transactions_per_day: f.transactions_per_day ? Number(f.transactions_per_day) : null,
    production: f.production,
    high_availability: f.high_availability,
    frappe_version: null,
    notes: f.notes || null,
  };
}

function NewIntake() {
  const router = useRouter();
  const params = useSearchParams();
  const [clients, setClients] = useState<Client[] | null>(null);
  const [clientId, setClientId] = useState(params.get("client") ?? "");
  const [name, setName] = useState("Initial sizing");
  const [f, setF] = useState<FormState>(EMPTY);
  const [source, setSource] = useState<"form" | "claude">("form");
  const [rec, setRec] = useState<Recommendation | null>(null);
  const [notes, setNotes] = useState("");
  const [drafting, setDrafting] = useState(false);
  const [draftInfo, setDraftInfo] = useState<{ assumptions: string[]; missing: string[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const set = <K extends keyof FormState>(k: K, v: FormState[K]) => setF((x) => ({ ...x, [k]: v }));

  useEffect(() => {
    clientsApi.list().then(setClients).catch(() => setClients([]));
  }, []);

  const spec = useMemo(() => toSpec(f), [f]);
  useEffect(() => {
    if (!spec) return setRec(null);
    const t = setTimeout(() => intakesApi.preview(spec).then(setRec).catch(() => setRec(null)), 300);
    return () => clearTimeout(t);
  }, [spec]);

  async function draft() {
    setDrafting(true);
    setError(null);
    try {
      const d = await intakesApi.extract(notes, clientId);
      const v = d.data;
      const s = (x: unknown) => (x === null || x === undefined ? "" : String(x));
      setF((cur) => ({
        ...cur,
        total_users: s(v.total_users) || cur.total_users,
        concurrent_users: s(v.concurrent_users) || cur.concurrent_users,
        modules: Array.isArray(v.modules) && v.modules.length ? (v.modules as Module[]) : cur.modules,
        integrations: Array.isArray(v.integrations) ? (v.integrations as string[]).join(", ") : cur.integrations,
        background_jobs: (v.background_jobs as JobLoad) || cur.background_jobs,
        data_volume_gb: s(v.data_volume_gb) || cur.data_volume_gb,
        yearly_growth_gb: s(v.yearly_growth_gb) || cur.yearly_growth_gb,
        transactions_per_day: s(v.transactions_per_day) || cur.transactions_per_day,
        production: typeof v.production === "boolean" ? v.production : cur.production,
        high_availability: typeof v.high_availability === "boolean" ? v.high_availability : cur.high_availability,
        notes: cur.notes || notes.slice(0, 5000),
      }));
      setDraftInfo({ assumptions: d.assumptions, missing: d.missing });
      setSource("claude");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't draft the intake");
    } finally {
      setDrafting(false);
    }
  }

  async function save() {
    if (!spec || !clientId) return;
    setSaving(true);
    setError(null);
    try {
      const i = await intakesApi.create({ client_id: clientId, name, source, data: spec });
      router.push(`/intakes/${i.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? (e.errors.map((x) => `${x.loc}: ${x.message}`).join("; ") || e.message) : "Couldn't save");
      setSaving(false);
    }
  }

  if (!clients) return <Spinner />;
  const toggleModule = (m: Module) => set("modules", f.modules.includes(m) ? f.modules.filter((x) => x !== m) : [...f.modules, m]);

  return (
    <>
      <Link href="/intakes" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Sizing
      </Link>
      <h1 className="text-2xl font-semibold tracking-tight">New sizing intake</h1>
      <p className="mt-1 mb-8 text-slate-500">Describe the client&apos;s needs. The recommendation updates as you type.</p>

      <div className="grid gap-6 lg:grid-cols-[1fr_24rem]">
        <div className="space-y-6">
          <Card className="overflow-hidden">
            <CardHeader title={<span className="inline-flex items-center gap-2"><Sparkles className="size-4 text-violet-600" /> Draft from client notes</span>}
              description="Paste notes or emails. Claude fills in the form below for you to check. Nothing is saved until you click Save." />
            <div className="space-y-3 p-6">
              <Textarea value={notes} onChange={(e) => setNotes(e.target.value)} rows={6} placeholder="e.g. 'We're a distributor with 3 warehouses, about 120 staff, 40-50 on the system at the same time. We sell on Shopify and use Razorpay…'" />
              <div className="flex items-center gap-3">
                <Button onClick={draft} loading={drafting} disabled={notes.trim().length < 20} variant="secondary">
                  <Sparkles className="size-4" /> Draft with Claude
                </Button>
                <span className="text-xs text-slate-500">Sent to the Anthropic API. Passwords and tokens are masked first; leave out anything not needed for sizing.</span>
              </div>
              {draftInfo && (
                <Alert tone={draftInfo.missing.length ? "warning" : "success"} title="Draft filled in. Check every field before saving.">
                  {draftInfo.missing.length > 0 && <div>Not in the notes: {draftInfo.missing.join(", ")}.</div>}
                  {draftInfo.assumptions.length > 0 && (
                    <ul className="mt-1 list-disc pl-4">
                      {draftInfo.assumptions.map((a) => <li key={a}>{a}</li>)}
                    </ul>
                  )}
                </Alert>
              )}
            </div>
          </Card>

          <Card className="space-y-5 p-6">
            <div className="grid gap-5 sm:grid-cols-2">
              <Field label="Client">
                <Select value={clientId} onChange={(e) => setClientId(e.target.value)}>
                  <option value="">Pick a client</option>
                  {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                </Select>
              </Field>
              <Field label="Name">
                <Input value={name} onChange={(e) => setName(e.target.value)} />
              </Field>
              <Field label="Total users" hint="People with a login">
                <Input type="number" min={1} value={f.total_users} onChange={(e) => set("total_users", e.target.value)} />
              </Field>
              <Field label="Concurrent users" hint="Active at the busiest time" error={spec === null && f.total_users && f.concurrent_users && Number(f.concurrent_users) > Number(f.total_users) ? "Can't be more than total users" : undefined}>
                <Input type="number" min={1} value={f.concurrent_users} onChange={(e) => set("concurrent_users", e.target.value)} />
              </Field>
              <Field label="Current data (GB)" hint="Database + attachments">
                <Input type="number" min={0} value={f.data_volume_gb} onChange={(e) => set("data_volume_gb", e.target.value)} />
              </Field>
              <Field label="Growth per year (GB)">
                <Input type="number" min={0} value={f.yearly_growth_gb} onChange={(e) => set("yearly_growth_gb", e.target.value)} />
              </Field>
              <Field label="Background job load" hint="Imports, scheduled reports, bulk email, syncs">
                <Select value={f.background_jobs} onChange={(e) => set("background_jobs", e.target.value as JobLoad)}>
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                </Select>
              </Field>
              <Field label="Transactions per day (optional)">
                <Input type="number" min={0} value={f.transactions_per_day} onChange={(e) => set("transactions_per_day", e.target.value)} />
              </Field>
            </div>
            <Field label="Modules">
              <div className="flex flex-wrap gap-2">
                {MODULES.map((m) => (
                  <button key={m} type="button" onClick={() => toggleModule(m)}
                    className={cx("rounded-full px-3 py-1 text-xs font-medium ring-1 transition", f.modules.includes(m) ? "bg-slate-950 text-white ring-slate-950" : "bg-white text-slate-600 ring-slate-200 hover:ring-brand-300")}>
                    {m}
                  </button>
                ))}
              </div>
            </Field>
            <Field label="Integrations" hint="Comma-separated, e.g. Shopify, Razorpay, bank feed">
              <Input value={f.integrations} onChange={(e) => set("integrations", e.target.value)} />
            </Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Toggle checked={f.production} onChange={(v) => set("production", v)} label="Production" description="Live use; sizes meet the production recommendation" />
              <Toggle checked={f.high_availability} onChange={(v) => set("high_availability", v)} label="High availability" description="Keeps running if an app server fails (Tier 3)" />
            </div>
            <Field label="Notes (optional)">
              <Textarea value={f.notes} onChange={(e) => set("notes", e.target.value)} rows={3} />
            </Field>
          </Card>
        </div>

        <div className="space-y-4 lg:sticky lg:top-6 lg:self-start">
          {rec ? <Reasons rec={rec} /> : <Alert tone="info">Enter total and concurrent users to see a recommendation.</Alert>}
          {error && <Alert tone="error">{error}</Alert>}
          <Button onClick={save} loading={saving} disabled={!spec || !clientId} className="w-full">
            <Save className="size-4" /> Save intake
          </Button>
        </div>
      </div>

      {rec && (
        <div className="mt-8">
          <h2 className="mb-4 font-semibold">Sizes for each tier</h2>
          <TierCards rec={rec} />
        </div>
      )}
    </>
  );
}

export default function NewIntakePage() {
  return (
    <Suspense fallback={<Spinner />}>
      <NewIntake />
    </Suspense>
  );
}
