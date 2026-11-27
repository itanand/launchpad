"use client";

import { ArrowRight, Code2, KeyRound } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { Counts, ShieldScore, ShieldTabs } from "@/components/Shield";
import { Alert, Badge, Button, Card, CardHeader, EmptyState, Field, Input, PageHeader, Select, Spinner, formatDate } from "@/components/ui";
import { ApiError, clientsApi, shieldApi } from "@/lib/api";
import type { Client, CodeCheckInfo } from "@/lib/types";

const KINDS: [string, string][] = [["", "Every check"], ["code", "Code checks (hosted apps)"], ["image", "Image scans"],
  ["frappe_app", "Custom Frappe apps"], ["iac", "Terraform"], ["dast", "Passive DAST"]];

export default function CodeChecksPage() {
  const [clients, setClients] = useState<Client[]>([]);
  const [clientId, setClientId] = useState("");
  const [kind, setKind] = useState("");
  const [rows, setRows] = useState<CodeCheckInfo[] | null>(null);
  const [scanners, setScanners] = useState<Record<string, string>>({});

  useEffect(() => {
    clientsApi.list().then(setClients).catch(() => undefined);
    shieldApi.options().then((o) => setScanners(o.scanners)).catch(() => undefined);
  }, []);
  useEffect(() => {
    setRows(null);
    shieldApi.codeChecks({ client_id: clientId || undefined, kind: kind || undefined }).then(setRows).catch(() => setRows([]));
  }, [clientId, kind]);

  return (
    <>
      <PageHeader title="Shield" description="Secrets, static analysis, vulnerable dependencies, Dockerfile lint, image scans with an SBOM, Terraform checks and passive DAST, on every deploy. Findings never block a deploy." />
      <ShieldTabs />
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Select className="w-64" value={clientId} onChange={(e) => setClientId(e.target.value)}>
          <option value="">Every client</option>
          {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </Select>
        <Select className="w-64" value={kind} onChange={(e) => setKind(e.target.value)}>
          {KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
        </Select>
        <span className="text-xs text-slate-500">The latest check of each app, repository and stack.</span>
      </div>

      <Card className="mb-6 overflow-hidden">
        {!rows ? <Spinner /> : rows.length === 0 ? (
          <EmptyState icon={Code2} title="No checks yet"
            description="Checks run on every hosted-app deploy, when a custom Frappe app is installed or updated, and before every Terraform plan." />
        ) : (
          <ul className="divide-y divide-slate-100">
            {rows.map((c) => (
              <li key={c.id}>
                <Link href={`/shield/code/${c.id}`} className="flex flex-wrap items-center gap-4 px-6 py-3 hover:bg-slate-50">
                  <ShieldScore score={c.status === "error" ? null : c.summary.score} size="sm" />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2 text-sm">
                      <span className="font-medium">{c.subject}</span>
                      <Badge tone="slate">{c.kind_label}</Badge>
                      {c.commit_sha && <span className="font-mono text-xs text-slate-500">{c.commit_sha.slice(0, 10)}</span>}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                      {formatDate(c.created_at)}
                      {c.status === "error" ? <span className="text-red-600">{c.error}</span> : <Counts s={c.summary} />}
                      {c.sbom_components != null && <span>SBOM: {c.sbom_components} components</span>}
                    </div>
                  </div>
                  <ArrowRight className="size-4 text-slate-300" />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        <StatusToken clients={clients} />
        <Card>
          <CardHeader title="Pinned scanners" description="From ansible/versions.yml. Never installed or upgraded at runtime." />
          <ul className="space-y-1 px-6 pb-5 font-mono text-xs text-slate-600">
            {Object.entries(scanners).map(([k, v]) => <li key={k}><span className="inline-block w-20 text-slate-400">{k}</span>{v}</li>)}
          </ul>
        </Card>
      </div>
    </>
  );
}

function StatusToken({ clients }: { clients: Client[] }) {
  const [clientId, setClientId] = useState("");
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const id = clientId || clients[0]?.id || "";

  useEffect(() => {
    if (!id) return;
    setConfigured(null);
    shieldApi.statusToken(id).then((r) => setConfigured(r.configured)).catch(() => setConfigured(null));
  }, [id]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setNote(null);
    try {
      await shieldApi.setStatusToken(id, token.trim());
      setToken(""); setConfigured(true);
      setNote({ tone: "success", text: "Saved. It's encrypted and never shown again." });
    } catch (e2) { setNote({ tone: "error", text: e2 instanceof ApiError ? e2.message : "Couldn't save" }); } finally { setBusy(false); }
  }

  return (
    <Card>
      <CardHeader title="Report checks to GitHub / GitLab"
        description="With a token, each deploy's checks show on the commit as launchpad/code-checks: red with a critical finding, green otherwise. Pull requests with a webhook get it too." />
      <form onSubmit={save} className="space-y-3 px-6 pb-5">
        <div className="flex items-center gap-3">
          <Select className="w-60" value={id} onChange={(e) => setClientId(e.target.value)}>
            {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </Select>
          {configured === true && <Badge tone="green">token set</Badge>}
          {configured === false && <Badge tone="slate">no token</Badge>}
        </div>
        <Field label="Token" hint="GitHub: fine-grained token with Commit statuses: write. GitLab: api scope.">
          <Input type="password" value={token} onChange={(e) => setToken(e.target.value)} placeholder={configured ? "Replace the saved token" : "ghp_… or glpat-…"} required minLength={8} autoComplete="off" />
        </Field>
        {note && <Alert tone={note.tone}>{note.text}</Alert>}
        <Button type="submit" variant="secondary" loading={busy} disabled={!id}><KeyRound className="size-4" /> Save token</Button>
      </form>
    </Card>
  );
}
