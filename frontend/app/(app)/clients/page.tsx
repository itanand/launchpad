"use client";

import { Building2, Mail, Plus, Search, X } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState, type FormEvent } from "react";

import { Alert, Button, Card, EmptyState, Field, Input, PageHeader, Spinner, Textarea, formatDate } from "@/components/ui";
import { ApiError, clientsApi } from "@/lib/api";
import type { Client } from "@/lib/types";

function slugify(name: string) {
  return name
    .toLowerCase()
    .replace(/\b(pvt|private|ltd|limited|llp|inc|llc|co)\b\.?/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 32);
}

function NewClientPanel({ onClose, onCreated }: { onClose: () => void; onCreated: (c: Client) => void }) {
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [codeTouched, setCodeTouched] = useState(false);
  const [contactName, setContactName] = useState("");
  const [contactEmail, setContactEmail] = useState("");
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const c = await clientsApi.create({ name, code, contact_name: contactName, contact_email: contactEmail, notes });
      onCreated(c);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not create the client");
      setSaving(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-slate-950/40 backdrop-blur-sm" onClick={onClose} />
      <form onSubmit={submit} className="relative flex h-full w-full max-w-md flex-col bg-white shadow-2xl animate-fade-in">
        <div className="flex items-center justify-between border-b border-slate-100 px-6 py-4">
          <h2 className="font-semibold">New client</h2>
          <button type="button" onClick={onClose} className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
            <X className="size-5" />
          </button>
        </div>
        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-6">
          <Field label="Company name" htmlFor="name">
            <Input
              id="name"
              required
              autoFocus
              value={name}
              placeholder="Acme Pvt Ltd"
              onChange={(e) => {
                setName(e.target.value);
                if (!codeTouched) setCode(slugify(e.target.value));
              }}
            />
          </Field>
          <Field label="Client code" htmlFor="code" hint="Short ID used in key names and reports. Lowercase letters, digits and hyphens.">
            <Input
              id="code"
              required
              value={code}
              placeholder="acme"
              className="font-mono"
              onChange={(e) => {
                setCodeTouched(true);
                setCode(e.target.value.toLowerCase());
              }}
            />
          </Field>
          <div className="grid gap-5 sm:grid-cols-2">
            <Field label="Contact name" htmlFor="cname">
              <Input id="cname" value={contactName} onChange={(e) => setContactName(e.target.value)} />
            </Field>
            <Field label="Contact email" htmlFor="cemail">
              <Input id="cemail" type="email" value={contactEmail} onChange={(e) => setContactEmail(e.target.value)} />
            </Field>
          </div>
          <Field label="Notes" htmlFor="notes">
            <Textarea id="notes" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Anything the team should know" />
          </Field>
          {error && <Alert tone="error">{error}</Alert>}
        </div>
        <div className="flex justify-end gap-2 border-t border-slate-100 px-6 py-4">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={saving}>
            Create client
          </Button>
        </div>
      </form>
    </div>
  );
}

export default function ClientsPage() {
  const router = useRouter();
  const [clients, setClients] = useState<Client[] | null>(null);
  const [creating, setCreating] = useState(false);
  const [q, setQ] = useState("");

  useEffect(() => {
    clientsApi.list().then(setClients).catch(() => setClients([]));
  }, []);

  const filtered = useMemo(
    () => (clients ?? []).filter((c) => `${c.name} ${c.code} ${c.contact_email ?? ""}`.toLowerCase().includes(q.toLowerCase())),
    [clients, q],
  );

  return (
    <>
      <PageHeader
        title="Clients"
        description="Companies we deploy Frappe for. Each client gets its own SSH key."
        actions={
          <Button onClick={() => setCreating(true)}>
            <Plus className="size-4" /> New client
          </Button>
        }
      />

      {!clients ? (
        <Spinner />
      ) : clients.length === 0 ? (
        <Card>
          <EmptyState
            icon={Building2}
            title="No clients yet"
            description="Add the first client to start planning their deployment."
            action={<Button onClick={() => setCreating(true)}>Add a client</Button>}
          />
        </Card>
      ) : (
        <>
          <div className="relative mb-4 max-w-sm">
            <Search className="pointer-events-none absolute top-2.5 left-3 size-4 text-slate-400" />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search clients" className="pl-9" />
          </div>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {filtered.map((c) => (
              <Link key={c.id} href={`/clients/${c.id}`} className="group">
                <Card className="h-full p-5 transition group-hover:-translate-y-0.5 group-hover:border-brand-200 group-hover:shadow-md">
                  <div className="flex items-start gap-3">
                    <div className="grid size-10 shrink-0 place-items-center rounded-xl bg-gradient-to-br from-slate-800 to-slate-950 text-sm font-semibold text-white uppercase">
                      {c.name.slice(0, 2)}
                    </div>
                    <div className="min-w-0">
                      <div className="truncate font-semibold text-slate-900">{c.name}</div>
                      <div className="font-mono text-xs text-slate-500">{c.code}</div>
                    </div>
                  </div>
                  {c.contact_email && (
                    <div className="mt-4 flex items-center gap-1.5 truncate text-sm text-slate-500">
                      <Mail className="size-3.5" /> {c.contact_email}
                    </div>
                  )}
                  <div className="mt-4 flex items-center justify-between border-t border-slate-100 pt-3 text-xs text-slate-500">
                    <span>
                      <span className="font-semibold text-slate-800">{c.deployment_count}</span> deployment{c.deployment_count === 1 ? "" : "s"}
                    </span>
                    <span>Added {formatDate(c.created_at).split(",")[0]}</span>
                  </div>
                </Card>
              </Link>
            ))}
          </div>
          {filtered.length === 0 && <p className="py-10 text-center text-sm text-slate-500">No clients match “{q}”.</p>}
        </>
      )}

      {creating && (
        <NewClientPanel
          onClose={() => setCreating(false)}
          onCreated={(c) => {
            setCreating(false);
            router.push(`/clients/${c.id}`);
          }}
        />
      )}
    </>
  );
}
