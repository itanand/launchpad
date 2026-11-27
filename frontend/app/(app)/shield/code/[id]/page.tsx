"use client";

import { ArrowLeft, Download, EyeOff, Undo2 } from "lucide-react";
import Link from "next/link";
import { use, useCallback, useEffect, useState } from "react";

import { Counts, SeverityBadge, ShieldScore, ShieldTabs } from "@/components/Shield";
import { Alert, Badge, Button, Card, CardHeader, Field, Input, PageHeader, Spinner, Toggle, cx, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, shieldApi } from "@/lib/api";
import type { CodeCheckInfo, CodeFinding } from "@/lib/types";

const msg = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong");
const CATEGORY: Record<string, string> = { secret: "Secret", sast: "Code", dependency: "Dependency", image: "Image", iac: "Terraform", dockerfile: "Dockerfile", dast: "DAST" };

export default function CodeCheckPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [c, setC] = useState<CodeCheckInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showSuppressed, setShowSuppressed] = useState(false);
  const load = useCallback(() => shieldApi.codeCheck(id).then(setC).catch((e) => setError(msg(e))), [id]);
  useEffect(() => { load(); }, [load]);

  if (!c) return error ? <Alert tone="error">{error}</Alert> : <Spinner />;
  const findings = (c.findings ?? []).filter((f) => showSuppressed || !f.suppressed);
  const back = c.app_id ? `/hosting/apps/${c.app_id}` : c.deployment_id ? `/deployments/${c.deployment_id}` : "/shield/code";

  return (
    <>
      <PageHeader title="Shield" description="A found secret is shown as file and line only, never its value. Findings never block a deploy." />
      <ShieldTabs />
      <Link href="/shield/code" className="mb-4 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800"><ArrowLeft className="size-4" /> Code checks</Link>
      {error && <Alert tone="error" className="mb-4">{error}</Alert>}

      <Card className="mb-6 flex flex-wrap items-center gap-5 px-6 py-5">
        <ShieldScore score={c.status === "error" ? null : c.summary.score} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-lg font-semibold">{c.subject}</span>
            <Badge tone="slate">{c.kind_label}</Badge>
          </div>
          <div className="mt-1 text-sm text-slate-500">
            {formatDate(c.created_at)}{c.commit_sha && <> · commit <span className="font-mono">{c.commit_sha.slice(0, 12)}</span></>}
            {c.run_id && <> · <Link href={`/runs/${c.run_id}`} className="underline">run</Link></>}
            {" · "}<Link href={back} className="underline">{c.app_id ? "app" : c.deployment_id ? "deployment" : "all checks"}</Link>
          </div>
          <div className="mt-2"><Counts s={c.summary} /></div>
        </div>
        {c.sbom_components != null && (
          <a href={shieldApi.sbomUrl(c.id)} className="inline-flex h-9 items-center gap-2 rounded-md px-3.5 text-sm font-medium ring-1 ring-inset ring-slate-200 hover:bg-slate-50">
            <Download className="size-4" /> SBOM ({c.sbom_components} components, CycloneDX)
          </a>
        )}
      </Card>

      {c.error && <Alert tone={c.status === "error" ? "error" : "warning"} className="mb-6" title={c.status === "error" ? "The checks didn't run" : "Some checks had problems"}>{c.error}</Alert>}

      <Card className="mb-6 overflow-hidden">
        <CardHeader title={`Findings (${c.summary.total})`}
          description="Worst first. Suppress a finding you accept, with a reason and an expiry: it then stops counting, here and in later checks with the same finding."
          action={c.summary.suppressed > 0 ? <Toggle checked={showSuppressed} onChange={setShowSuppressed} label={`Show suppressed (${c.summary.suppressed})`} /> : undefined} />
        {findings.length === 0 ? <div className="px-6 pb-5 text-sm text-emerald-700">No open findings.</div> : (
          <ul className="divide-y divide-slate-100">
            {findings.map((f) => <FindingRow key={f.fingerprint} check={c} f={f} onChange={load} />)}
          </ul>
        )}
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader title="Scanners" />
          <ul className="space-y-1 px-6 pb-5 text-xs">
            {Object.entries(c.tools).map(([k, v]) => (
              <li key={k} className="flex gap-2"><span className="w-24 font-mono text-slate-500">{k}</span>
                <span className={cx(v === "ok" ? "text-emerald-700" : v.startsWith("error") ? "text-red-600" : "text-slate-500")}>{v}</span></li>
            ))}
          </ul>
        </Card>
        {(c.history ?? []).length > 1 && (
          <Card className="overflow-hidden">
            <CardHeader title="History" />
            <ul className="divide-y divide-slate-100">
              {(c.history ?? []).map((h) => (
                <li key={h.id}>
                  <Link href={`/shield/code/${h.id}`} className={cx("flex flex-wrap items-center gap-3 px-6 py-2 text-sm hover:bg-slate-50", h.id === c.id && "bg-slate-50")}>
                    <span className="w-40 text-slate-500">{formatDate(h.created_at)}</span>
                    {h.commit_sha && <span className="font-mono text-xs text-slate-500">{h.commit_sha.slice(0, 8)}</span>}
                    <Counts s={h.summary} />
                  </Link>
                </li>
              ))}
            </ul>
          </Card>
        )}
      </div>
    </>
  );
}

function FindingRow({ check, f, onChange }: { check: CodeCheckInfo; f: CodeFinding; onChange: () => void }) {
  const user = useUser();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [days, setDays] = useState(90);
  const [all, setAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const canSuppress = f.severity !== "critical" || user.role === "admin";

  async function suppress(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setError(null);
    try { await shieldApi.suppress(check.id, { fingerprint: f.fingerprint, reason: reason.trim(), days, all_subjects: all }); onChange(); }
    catch (e2) { setError(msg(e2)); setBusy(false); }
  }
  async function unsuppress() {
    setBusy(true);
    try { await shieldApi.unsuppress(f.suppression!.id); onChange(); } catch (e) { setError(msg(e)); setBusy(false); }
  }

  return (
    <li className={cx("px-6 py-3", f.suppressed && "opacity-60", f.severity === "critical" && !f.suppressed && "bg-red-50/50")}>
      <div className="flex flex-wrap items-start gap-3">
        <SeverityBadge severity={f.severity} />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium">{f.title}</div>
          <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-slate-500">
            <span>{CATEGORY[f.category] ?? f.category} · {f.tool} · {f.rule}</span>
            {f.file && <span className="font-mono">{f.file}{f.line ? `:${f.line}` : ""}</span>}
            {f.package && <span>{f.package} {f.installed}{f.fixed ? ` → ${f.fixed}` : ""}</span>}
          </div>
          {f.fix && <div className="mt-1 text-xs text-slate-600">Fix: {f.fix}</div>}
          {f.reference && <a href={f.reference} target="_blank" rel="noreferrer" className="mt-0.5 inline-block text-xs text-slate-500 underline">Reference</a>}
          {f.suppression && <div className="mt-1 text-xs text-slate-600">Suppressed until {formatDate(f.suppression.expires_at)}: {f.suppression.reason}</div>}
        </div>
        {f.suppressed ? (
          <Button variant="ghost" size="sm" onClick={unsuppress} loading={busy}><Undo2 className="size-3.5" /> Unsuppress</Button>
        ) : canSuppress ? (
          <Button variant="ghost" size="sm" onClick={() => setOpen((o) => !o)}><EyeOff className="size-3.5" /> Suppress</Button>
        ) : <span className="text-xs text-slate-400" title="Only an admin can suppress a critical finding">admin to suppress</span>}
      </div>
      {open && !f.suppressed && (
        <form onSubmit={suppress} className="mt-3 grid gap-3 rounded-lg bg-slate-50 p-4 sm:grid-cols-4">
          <Field label="Reason" hint="Shown next to the finding and in the audit log.">
            <Input value={reason} onChange={(e) => setReason(e.target.value)} required minLength={5} placeholder="Only used in tests, not deployed" />
          </Field>
          <Field label="For (days)"><Input type="number" min={1} max={365} value={days} onChange={(e) => setDays(Number(e.target.value))} /></Field>
          <div className="sm:col-span-2 flex items-end gap-4">
            <Toggle checked={all} onChange={setAll} label="Every app of this client" />
            <Button type="submit" size="sm" loading={busy}>Suppress</Button>
          </div>
          {error && <Alert tone="error" className="sm:col-span-4">{error}</Alert>}
        </form>
      )}
    </li>
  );
}
