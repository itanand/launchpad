"use client";

import { Activity, ArrowRightLeft, Wrench, DatabaseBackup, BadgeCheck, Download, GitBranch, PlayCircle, Radar, Rocket, RotateCw, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import { RunStatusBadge, duration } from "@/components/runs";
import { Card, EmptyState, Input, LinkButton, PageHeader, Select, Spinner, formatDate } from "@/components/ui";
import { runsApi } from "@/lib/api";
import type { RunKind, RunStatus, RunSummary } from "@/lib/types";

const KIND: Record<RunKind, { label: string; icon: React.ComponentType<{ className?: string }> }> = {
  preflight: { label: "Preflight", icon: Radar },
  plan: { label: "Plan", icon: GitBranch },
  execute: { label: "Install", icon: Rocket },
  verify: { label: "Verification", icon: BadgeCheck },
  usage: { label: "Usage collection", icon: Activity },
  restore_test: { label: "Restore test", icon: DatabaseBackup },
  security_scan: { label: "Security scan", icon: ShieldCheck },
  harden_plan: { label: "Hardening plan", icon: ShieldCheck },
  harden: { label: "Hardening", icon: ShieldCheck },
  patch_plan: { label: "Patch plan", icon: ShieldCheck },
  patch: { label: "Patches", icon: ShieldCheck },
  app_deploy: { label: "App deploy", icon: Rocket },
  app_action: { label: "App action", icon: Rocket },
  migration_check: { label: "Migration check", icon: ArrowRightLeft },
  migration: { label: "Migration", icon: ArrowRightLeft },
  migration_rollback: { label: "Migration rollback", icon: ArrowRightLeft },
  day2_plan: { label: "Change plan", icon: Wrench },
  day2: { label: "Change", icon: Wrench },
};

export default function RunsPage() {
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [kind, setKind] = useState<RunKind | "">("");
  const [status, setStatus] = useState<RunStatus | "">("");
  const [q, setQ] = useState("");

  useEffect(() => {
    runsApi.list().then(setRuns).catch(() => setRuns([]));
  }, []);

  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (runs ?? []).filter(
      (r) =>
        (!kind || r.kind === kind) &&
        (!status || r.status === status) &&
        (!needle || `${r.site_name} ${r.client_name} ${r.requested_by_name ?? ""}`.toLowerCase().includes(needle)),
    );
  }, [runs, kind, status, q]);

  return (
    <>
      <PageHeader title="Runs" description="Every preflight, plan, install and verification, newest first. Each run keeps its full masked log." />
      {!runs ? (
        <Spinner />
      ) : runs.length === 0 ? (
        <Card>
          <EmptyState icon={PlayCircle} title="No runs yet" description="Open a deployment and run preflight to check its servers." action={<LinkButton href="/deployments">Go to deployments</LinkButton>} />
        </Card>
      ) : (
        <>
          <div className="mb-4 flex flex-wrap gap-3">
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search site, client or person" className="max-w-xs" />
            <Select value={kind} onChange={(e) => setKind(e.target.value as RunKind | "")} className="w-auto">
              <option value="">All kinds</option>
              {Object.entries(KIND).map(([k, v]) => (
                <option key={k} value={k}>{v.label}</option>
              ))}
            </Select>
            <Select value={status} onChange={(e) => setStatus(e.target.value as RunStatus | "")} className="w-auto">
              <option value="">Any status</option>
              {["pending", "approved", "running", "succeeded", "failed"].map((s) => (
                <option key={s} value={s}>{s}</option>
              ))}
            </Select>
            <span className="self-center text-sm text-slate-500">{shown.length} of {runs.length}</span>
          </div>
          <Card className="overflow-hidden">
            <ul className="divide-y divide-slate-100">
              {shown.map((r) => {
                const K = KIND[r.kind] ?? KIND.preflight;
                return (
                  <li key={r.id} className="flex items-center hover:bg-slate-50">
                    <Link href={`/runs/${r.id}`} className="flex min-w-0 flex-1 flex-wrap items-center gap-4 px-6 py-4">
                      <div className="grid size-9 place-items-center rounded-lg bg-slate-100 text-slate-900">
                        <K.icon className="size-4" />
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="font-medium">
                          <span>{K.label}</span> · <span className="font-mono">{r.site_name}</span>
                          {r.resumed_from_run_id && (
                            <span className="ml-2 inline-flex items-center gap-1 text-xs font-normal text-brand-600">
                              <RotateCw className="size-3" /> resumed from step {r.start_at_step}
                            </span>
                          )}
                        </div>
                        <div className="text-sm text-slate-500">
                          {r.client_name} · {formatDate(r.created_at)}
                          {(r.approved_by_name || r.requested_by_name) && <> · {r.approved_by_name ?? r.requested_by_name}</>}
                          {r.finished_at && <> · {duration(r.started_at, r.finished_at)}</>}
                        </div>
                        {r.status === "failed" && r.error_summary && <div className="mt-0.5 line-clamp-1 text-xs text-red-600">{r.error_summary}</div>}
                      </div>
                      {r.summary && (r.kind === "preflight" || r.kind === "verify") && (
                        <span className="flex gap-3 text-xs">
                          <span className="text-emerald-600">{r.summary.pass} pass</span>
                          {r.summary.warn > 0 && <span className="text-amber-600">{r.summary.warn} warn</span>}
                          {r.summary.fail > 0 && <span className="text-red-600">{r.summary.fail} fail</span>}
                        </span>
                      )}
                      {r.summary && typeof r.summary.changed === "number" && (
                        <span className="text-xs text-slate-500">{r.summary.noop ? "no changes" : `${r.summary.changed} changes`}</span>
                      )}
                      <RunStatusBadge status={r.status} />
                    </Link>
                    <a href={runsApi.logUrl(r.id)} title="Download the full log" className="mr-4 rounded-md p-2 text-slate-400 hover:bg-slate-100 hover:text-slate-700">
                      <Download className="size-4" />
                    </a>
                  </li>
                );
              })}
            </ul>
          </Card>
        </>
      )}
    </>
  );
}
