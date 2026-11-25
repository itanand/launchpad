"use client";

import { ArrowRightLeft, CheckCircle2, Circle, Globe, RotateCcw, Search, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { RunStatusBadge } from "@/components/runs";
import { Alert, Badge, Button, Card, CardHeader, Input, cx, formatDate } from "@/components/ui";
import type { BadgeTone } from "@/components/ui";
import { ApiError, migrationsApi } from "@/lib/api";
import type { MigrationDetail, MigrationDns, MigrationIssue, MigrationSideBrief } from "@/lib/types";

export const MIGRATION_TONE: Record<string, BadgeTone> = {
  draft: "slate", ready: "brand", blocked: "red", migrating: "violet", trial_done: "amber", migrated: "green", failed: "red",
  rolled_back: "amber",
};

const RUN_TITLE: Record<string, string> = { migration_check: "Compatibility check", migration: "Migration", migration_rollback: "Rollback" };

function human(n: number | null | undefined) {
  let v = Number(n ?? 0);
  for (const u of ["B", "KB", "MB", "GB"]) {
    if (v < 1024) return `${v.toFixed(u === "B" ? 0 : 1)} ${u}`;
    v /= 1024;
  }
  return `${v.toFixed(1)} TB`;
}

function Issues({ items, tone }: { items: MigrationIssue[]; tone: "error" | "warning" | "info" }) {
  if (!items.length) return null;
  return (
    <ul className={cx("space-y-1 text-sm", tone === "error" ? "text-red-700" : tone === "warning" ? "text-amber-800" : "text-slate-600")}>
      {items.map((i, n) => <li key={`${i.code}-${n}`} className="flex gap-2"><span>{tone === "error" ? "✕" : tone === "warning" ? "!" : "·"}</span>{i.text}</li>)}
    </ul>
  );
}

function Side({ title, s }: { title: string; s: MigrationSideBrief }) {
  return (
    <div className="rounded-xl p-4 ring-1 ring-slate-200">
      <div className="mb-2 text-sm font-semibold">{title}</div>
      <dl className="space-y-1 text-sm">
        <div className="flex justify-between gap-3"><dt className="text-slate-500">Frappe</dt><dd className="font-mono">{s.frappe_version ?? "?"}</dd></div>
        <div className="flex justify-between gap-3"><dt className="text-slate-500">Apps</dt>
          <dd className="text-right">{(s.apps.length ? s.apps : s.bench_apps).map((a) => `${a.app} ${a.version ?? ""}`.trim()).join(", ") || "-"}</dd></div>
        {s.db_bytes != null && <div className="flex justify-between gap-3"><dt className="text-slate-500">Database</dt><dd>{human(s.db_bytes)}</dd></div>}
        {s.disk_free_bytes != null && <div className="flex justify-between gap-3"><dt className="text-slate-500">Free disk</dt><dd>{human(s.disk_free_bytes)}</dd></div>}
        {Object.keys(s.counts).length > 0 && (
          <div><dt className="text-slate-500">Records</dt>
            <dd className="mt-1 flex flex-wrap gap-1">{Object.entries(s.counts).map(([k, v]) => <Badge key={k}>{k} {v}</Badge>)}</dd></div>
        )}
      </dl>
    </div>
  );
}

export function CheckPanel({ mig, isAdmin, onChange }: { mig: MigrationDetail; isAdmin: boolean; onChange: () => void }) {
  const router = useRouter();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const check = mig.check;
  const latestCheck = mig.runs.find((r) => r.kind === "migration_check");
  const active = mig.runs.some((r) => ["pending", "approved", "running"].includes(r.status));
  const needsAdmin = mig.production && !isAdmin;

  async function act(what: string, fn: () => Promise<{ id: string }>) {
    setBusy(what);
    setError(null);
    try {
      const run = await fn();
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "That didn't work");
      setBusy(null);
      onChange();
    }
  }

  const canApprove = latestCheck?.status === "succeeded" && check && check.summary.ok && check.run_id === latestCheck.id;
  return (
    <Card className="overflow-hidden">
      <CardHeader title="Compatibility check (the plan)"
        description="Read-only: versions, apps, record counts and disk on both sides. Approving it runs the migration."
        action={<Button size="sm" variant="secondary" loading={busy === "check"} disabled={active}
          onClick={() => act("check", () => migrationsApi.check(mig.id))}><Search className="size-4" /> {check ? "Check again" : "Run check"}</Button>} />
      <div className="space-y-4 px-6 pb-6">
        {!check ? (
          <p className="text-sm text-slate-500">Not checked yet.</p>
        ) : (
          <>
            <div className="text-xs text-slate-500">Checked {check.at ? formatDate(check.at) : ""}: {check.summary.blockers} blocker(s), {check.summary.warnings} warning(s)</div>
            <Issues items={check.blockers} tone="error" />
            <Issues items={check.warnings} tone="warning" />
            <Issues items={check.notes} tone="info" />
            <div className="grid gap-3 sm:grid-cols-2">
              <Side title={mig.source_kind === "s3" ? "Source (declared)" : `Source: ${mig.source_site}`} s={check.source} />
              <Side title={`Target: ${mig.target_site}`} s={check.target} />
            </div>
          </>
        )}
        {error && <Alert tone="error">{error}</Alert>}
        {canApprove && latestCheck && (
          <div className="rounded-xl bg-violet-50 p-4 ring-1 ring-violet-200">
            <div className="mb-2 text-sm font-medium text-violet-900">Approval</div>
            <p className="mb-3 text-sm text-violet-900/80">
              Recorded with your name and the time. {mig.production ? "Production is involved: only an admin can approve." : ""}
              {mig.source_kind === "setup" && " Run a trial first: the source keeps running. The final migration puts the source in maintenance mode, so the record counts must match exactly."}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button loading={busy === "trial"} disabled={active || needsAdmin}
                onClick={() => act("trial", () => migrationsApi.approve(mig.id, latestCheck.id, false))}>
                <ArrowRightLeft className="size-4" /> {mig.source_kind === "setup" ? "Approve trial migration" : "Approve migration"}
              </Button>
              {mig.source_kind === "setup" && (
                <Button variant="secondary" loading={busy === "final"} disabled={active || needsAdmin || !mig.can_final}
                  title={mig.can_final ? "" : "Run a successful trial first"}
                  onClick={() => confirm("Final migration: the source goes into maintenance mode (users can't work on it) until you roll back. Continue?")
                    && act("final", () => migrationsApi.approve(mig.id, latestCheck.id, true))}>
                  Approve final migration
                </Button>
              )}
            </div>
          </div>
        )}
      </div>
    </Card>
  );
}

export function Checklist({ mig, onChange }: { mig: MigrationDetail; onChange: () => void }) {
  const [dns, setDns] = useState<MigrationDns | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notes, setNotes] = useState<Record<string, string>>({});

  async function tick(id: string, done: boolean) {
    setError(null);
    try {
      await migrationsApi.tick(mig.id, id, done, notes[id]);
      onChange();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
    }
  }

  return (
    <Card className="overflow-hidden">
      <CardHeader title="Cutover checklist" description="Launchpad ticks the run items itself; people tick the rest."
        action={<Button size="sm" variant="secondary" onClick={() => migrationsApi.dns(mig.id).then(setDns).catch(() => setError("DNS lookup failed"))}>
          <Globe className="size-4" /> Check DNS</Button>} />
      {dns && (
        <div className="px-6 pb-3 text-sm">
          <Alert tone={dns.points_to_target ? "success" : dns.points_to_source ? "warning" : "info"}>
            {dns.site} resolves to {dns.resolved.join(", ") || "nothing"}.{" "}
            {dns.points_to_target ? "That's the target." : dns.points_to_source ? "That's still the source." : `The target is ${dns.target_ips.join(", ") || "unknown"}.`}
          </Alert>
        </div>
      )}
      <ul className="divide-y divide-slate-100">
        {mig.checklist.map((i) => (
          <li key={i.id} className="flex flex-wrap items-center gap-3 px-6 py-3">
            {i.done ? <CheckCircle2 className="size-5 text-emerald-600" /> : <Circle className="size-5 text-slate-300" />}
            <div className="min-w-0 flex-1">
              <div className="text-sm">{i.label} {i.automatic && <Badge tone="slate">from runs</Badge>}</div>
              {i.by && <div className="text-xs text-slate-500">{i.done ? "Ticked" : "Unticked"} by {i.by} {i.at && formatDate(i.at)}{i.note && ` · ${i.note}`}</div>}
            </div>
            {!i.automatic && (
              <div className="flex items-center gap-2">
                <Input className="h-8 w-48 text-xs" placeholder="Note (optional)" value={notes[i.id] ?? ""} onChange={(e) => setNotes({ ...notes, [i.id]: e.target.value })} />
                <Button size="sm" variant={i.done ? "secondary" : "primary"} onClick={() => tick(i.id, !i.done)}>{i.done ? "Untick" : "Done"}</Button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {error && <div className="px-6 pb-4"><Alert tone="error">{error}</Alert></div>}
    </Card>
  );
}

export function RollbackCard({ mig, isAdmin, onChange }: { mig: MigrationDetail; isAdmin: boolean; onChange: () => void }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (mig.source_kind !== "setup") return null;
  async function rollback() {
    if (!confirm("Roll back: the source leaves maintenance mode and the target goes into maintenance mode. Point DNS back to the source first. Continue?")) return;
    setBusy(true);
    setError(null);
    try {
      const run = await migrationsApi.rollback(mig.id, true);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start the rollback");
      setBusy(false);
      onChange();
    }
  }
  return (
    <Card className="p-6">
      <h3 className="flex items-center gap-2 font-semibold"><ShieldAlert className="size-4" /> Rollback</h3>
      <ol className="mt-3 list-decimal space-y-1 pl-5 text-sm text-slate-600">{mig.rollback_plan.map((s) => <li key={s}>{s}</li>)}</ol>
      {error && <Alert tone="error" className="mt-3">{error}</Alert>}
      <Button variant="secondary" className="mt-4" loading={busy} disabled={!mig.can_rollback || (mig.production && !isAdmin)} onClick={rollback}>
        <RotateCcw className="size-4" /> Roll back to the source
      </Button>
      {!mig.can_rollback && <p className="mt-2 text-xs text-slate-500">Available once a migration has run.</p>}
    </Card>
  );
}

export function MigrationRuns({ mig }: { mig: MigrationDetail }) {
  if (!mig.runs.length) return null;
  return (
    <Card className="overflow-hidden">
      <CardHeader title="Runs" />
      <ul className="divide-y divide-slate-100">
        {mig.runs.map((r) => (
          <li key={r.id}>
            <Link href={`/runs/${r.id}`} className="flex flex-wrap items-center gap-3 px-6 py-3 hover:bg-slate-50">
              <span className="flex-1 text-sm font-medium">{RUN_TITLE[r.kind]}{r.kind === "migration" && (r.final ? " (final)" : " (trial)")}</span>
              {r.summary && r.kind === "migration_check" && <span className="text-xs text-slate-500">{r.summary.blockers ?? 0} blocker(s)</span>}
              {r.summary && r.kind === "migration" && <span className="text-xs text-slate-500">{r.summary.pass ?? 0} pass, {r.summary.fail ?? 0} fail</span>}
              <span className="text-xs text-slate-500">{formatDate(r.created_at)}</span>
              <RunStatusBadge status={r.status} />
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}
