"use client";

import { ArrowLeft, Save } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { StackForm, emptySpec } from "@/components/Infra";
import { Alert, Button, Card, PageHeader, Select, Spinner } from "@/components/ui";
import { ApiError, clientsApi, iacApi } from "@/lib/api";
import type { Client, CloudAccount, IacMeta, StackSpecIn } from "@/lib/types";

function NewStack() {
  const params = useSearchParams();
  const router = useRouter();
  const intake = params.get("intake");
  const tier = params.get("tier");
  const [clientId, setClientId] = useState(params.get("client") ?? "");
  const [clients, setClients] = useState<Client[]>([]);
  const [meta, setMeta] = useState<IacMeta | null>(null);
  const [accounts, setAccounts] = useState<CloudAccount[] | null>(null);
  const [spec, setSpec] = useState<StackSpecIn | null>(null);
  const [note, setNote] = useState<{ tone: "success" | "warning" | "error"; text: string } | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    iacApi.meta().then(setMeta);
    clientsApi.list().then(setClients);
  }, []);
  useEffect(() => {
    if (!clientId || !meta) return;
    iacApi.accounts(clientId).then((a) => {
      setAccounts(a);
      setSpec(emptySpec(a[0], meta));
    });
  }, [clientId, meta]);

  // From a sizing intake: sizes from the recommendation, instance types from the cached price catalog.
  const accountId = spec?.cloud_account_id;
  const region = spec?.region;
  useEffect(() => {
    if (!intake || !accountId) return;
    iacApi.fromIntake(intake, accountId, region || undefined, tier ? Number(tier) : undefined).then((p) => {
      const { priced, ...rest } = p;
      setSpec((s) => ({ ...(s as StackSpecIn), ...rest, ssh_cidrs: s?.ssh_cidrs ?? [] }));
      setNote(priced
        ? { tone: "success", text: "Sized from the intake. Instance types are the cheapest that fit, from the cached price catalog: check them." }
        : { tone: "warning", text: "Sized from the intake. No price catalog is cached for this provider and region, so enter the instance types (or refresh prices on Cloud costs)." });
    }).catch((e) => setNote({ tone: "error", text: e instanceof ApiError ? e.message : "Couldn't read the intake" }));
    // Only when the account changes; region edits shouldn't overwrite the form.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intake, accountId, tier]);

  async function save() {
    if (!spec) return;
    setSaving(true);
    setNote(null);
    try {
      const st = await iacApi.create(clientId, spec);
      router.push(`/infrastructure/${st.id}`);
    } catch (e) {
      const err = e instanceof ApiError ? e : null;
      setNote({ tone: "error", text: err?.errors.length ? err.errors.map((x) => x.message).join("; ") : err?.message ?? "Couldn't save" });
      setSaving(false);
    }
  }

  return (
    <>
      <Link href={`/infrastructure${clientId ? `?client=${clientId}` : ""}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Infrastructure
      </Link>
      <PageHeader title="New infrastructure stack" description="The servers for one Frappe tier. Saving only records it; nothing is built until a plan is approved." />
      {!clientId ? (
        <Card className="p-6">
          <Select value="" onChange={(e) => setClientId(e.target.value)} className="max-w-sm" aria-label="Client">
            <option value="">Pick a client</option>
            {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </Select>
        </Card>
      ) : !meta || !accounts || !spec ? <Spinner /> : accounts.length === 0 ? (
        <Alert tone="warning" title="This client has no cloud account yet">
          Add one on the <Link href={`/infrastructure?client=${clientId}`} className="font-medium underline">Infrastructure</Link> page first.
        </Alert>
      ) : (
        <Card className="p-6">
          {note && <Alert tone={note.tone} className="mb-6">{note.text}</Alert>}
          <StackForm clientId={clientId} accounts={accounts} meta={meta} spec={spec} setSpec={setSpec} />
          <div className="mt-6 flex gap-2 border-t border-slate-100 pt-6">
            <Button onClick={save} loading={saving}><Save className="size-4" /> Save stack</Button>
          </div>
        </Card>
      )}
    </>
  );
}

export default function Page() {
  return <Suspense fallback={<Spinner />}><NewStack /></Suspense>;
}
