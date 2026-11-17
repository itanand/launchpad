"use client";

import { ArrowLeft, Download, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useCallback, useEffect, useRef, useState } from "react";

import { ChangesSummary, ChangesTable, RunStatusBadge } from "@/components/Infra";
import { useUser } from "@/components/UserProvider";
import { Alert, Button, Card, CardHeader, Spinner, formatDate } from "@/components/ui";
import { ApiError, iacApi } from "@/lib/api";
import type { InfraRun, InfraStackSummary } from "@/lib/types";

const ACTIVE = ["pending", "approved", "running"];

export default function InfraRunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const user = useUser();
  const router = useRouter();
  const [run, setRun] = useState<(InfraRun & { stack: InfraStackSummary }) | null>(null);
  const [log, setLog] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const logRef = useRef<HTMLPreElement>(null);

  const load = useCallback(() => iacApi.run(id).then((r) => { setRun(r); setLog(r.log ?? ""); }).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load the run")), [id]);
  useEffect(() => { load(); }, [load]);

  // Live, masked log while the run is active (Server-Sent Events), then one final reload.
  const active = run ? ACTIVE.includes(run.status) : false;
  useEffect(() => {
    if (!active) return;
    const es = new EventSource(iacApi.streamUrl(id));
    let text = "";
    es.addEventListener("log", (e) => { text += JSON.parse((e as MessageEvent).data).text; setLog(text); });
    es.addEventListener("state", (e) => {
      const s = JSON.parse((e as MessageEvent).data);
      setRun((r) => (r ? { ...r, status: s.status, phase: s.phase, error_summary: s.error_summary, changes: s.changes } : r));
    });
    es.addEventListener("end", () => { es.close(); load(); });
    es.onerror = () => { es.close(); setTimeout(load, 3000); };
    return () => es.close();
  }, [active, id, load]);
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [log]);

  async function approve() {
    if (!run) return;
    const s = run.changes.summary;
    const destructive = run.mode === "destroy" || (s && (s.destroy || s.replace));
    if (!confirm(`${destructive ? "This DELETES or REPLACES cloud resources. " : ""}Apply this plan to ${run.stack.name} in ${run.stack.provider_label} (${run.stack.region}) now? Your approval is recorded.`)) return;
    setBusy(true);
    setError(null);
    try {
      const applied = await iacApi.approve(run.id);
      router.push(`/infrastructure/runs/${applied.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't approve");
      setBusy(false);
    }
  }

  if (!run) return error ? <Alert tone="error">{error}</Alert> : <Spinner />;
  const ap = run.stack.approvable;
  const canApprove = run.kind === "plan" && run.status === "succeeded" && ap?.run_id === run.id;
  const adminOnly = canApprove && ap?.needs_admin && user.role !== "admin";

  return (
    <>
      <Link href={`/infrastructure/${run.stack_id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> {run.stack.name}
      </Link>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-sm text-slate-500">{run.stack.client_name} · {run.stack.provider_label} · {run.stack.region}</div>
          <h1 className="mt-1 flex items-center gap-3 text-2xl font-semibold">
            terraform {run.kind}{run.mode === "destroy" && " (destroy)"} <RunStatusBadge status={run.status} />
          </h1>
          <div className="mt-1 text-sm text-slate-500">
            {run.requested_by && `Requested by ${run.requested_by} · `}{formatDate(run.created_at)}
            {run.approved_by && ` · approved by ${run.approved_by} ${run.approved_at ? formatDate(run.approved_at) : ""}`}
            {active && run.phase && ` · ${run.phase}`}
          </div>
        </div>
        <a href={iacApi.logUrl(run.id)} className="inline-flex h-10 items-center gap-2 rounded-lg bg-white px-4 text-sm font-medium text-slate-700 shadow-sm ring-1 ring-slate-200 hover:bg-slate-50">
          <Download className="size-4" /> Log
        </a>
      </div>
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}
      {run.status === "failed" && run.error_summary && (
        <Alert tone="error" className="mb-6" title="The run failed">
          <pre className="mt-1 font-mono text-xs whitespace-pre-wrap">{run.error_summary}</pre>
          <p className="mt-2">Fix the cause (credentials, quota, instance type, region), then run a new plan from the stack: Terraform carries on from what already exists.</p>
        </Alert>
      )}

      {run.kind === "plan" && run.status === "succeeded" && (
        <Card className="mb-6 overflow-hidden">
          <CardHeader title="What this plan does" description={<ChangesSummary changes={run.changes} />}
            action={canApprove && (
              <Button onClick={approve} loading={busy} disabled={!!adminOnly || ap?.stale} variant={run.mode === "destroy" ? "danger" : "primary"}
                title={adminOnly ? `${ap?.needs_admin}: only an admin can approve` : ap?.stale ? "The stack changed since this plan" : ""}>
                <ShieldCheck className="size-4" /> {run.mode === "destroy" ? "Approve destroy" : "Approve & apply"}
              </Button>
            )} />
          {canApprove && ap?.needs_admin && <div className="border-b border-amber-100 bg-amber-50 px-6 py-2 text-sm text-amber-800">{ap.needs_admin}: admin approval needed.</div>}
          {canApprove && ap?.stale && <div className="border-b border-red-100 bg-red-50 px-6 py-2 text-sm text-red-700">The stack changed after this plan. Run a new plan.</div>}
          {!canApprove && run.changes.summary?.total ? <div className="border-b border-slate-100 px-6 py-2 text-xs text-slate-500">Not approvable: it was already approved, a newer plan exists, or it expired.</div> : null}
          <ChangesTable changes={run.changes} />
        </Card>
      )}
      {run.kind === "apply" && run.changes.summary && (
        <Card className="mb-6 overflow-hidden">
          <CardHeader title="Approved changes" description={<ChangesSummary changes={run.changes} />} />
          {run.plan_run_id && <p className="px-6 py-3 text-xs text-slate-500">Applying exactly the saved plan from <Link className="underline" href={`/infrastructure/runs/${run.plan_run_id}`}>this plan run</Link>.</p>}
        </Card>
      )}

      <Card className="overflow-hidden">
        <CardHeader title="Output" description="Terraform's output; credentials are masked" />
        <pre ref={logRef} className="max-h-[36rem] overflow-auto bg-slate-950 px-6 py-4 font-mono text-[12px] leading-relaxed whitespace-pre-wrap text-slate-100">
          {log || (active ? "Waiting for the worker…" : "No output.")}
        </pre>
      </Card>
    </>
  );
}
