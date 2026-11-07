"use client";

import { DatabaseBackup } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { CheckList, HealthBadge } from "@/components/FrappeHealth";
import { ago } from "@/components/monitoring";
import { Alert, Badge, Button, Card, CardHeader, formatDate, type BadgeTone } from "@/components/ui";
import { ApiError, runsApi } from "@/lib/api";
import type { BackupInfo, FrappeSiteInfo } from "@/lib/types";

const KIND: Record<string, string> = { database: "Database", public_files: "Public files", private_files: "Private files" };
const INTEGRITY: Record<string, { tone: BadgeTone; label: string }> = {
  ok: { tone: "green", label: "Verified" },
  warn: { tone: "amber", label: "Check" },
  failed: { tone: "red", label: "Damaged" },
  skipped: { tone: "slate", label: "Encrypted" },
  pending: { tone: "slate", label: "Waiting" },
};
const OFFSITE: Record<string, { tone: BadgeTone; label: string }> = {
  confirmed: { tone: "green", label: "In S3" },
  missing: { tone: "amber", label: "Not in S3" },
  mismatch: { tone: "red", label: "Size differs" },
  not_configured: { tone: "slate", label: "Not set up" },
  unknown: { tone: "slate", label: "Waiting" },
};

export function bytes(n: number | null | undefined) {
  let v = n ?? 0;
  for (const unit of ["B", "KB", "MB", "GB"]) {
    if (v < 1024) return unit === "B" ? `${v} B` : `${v.toFixed(1)} ${unit}`;
    v /= 1024;
  }
  return `${v.toFixed(1)} TB`;
}

function TestRestoreButton({ site, backup }: { site: FrappeSiteInfo; backup: BackupInfo }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const file = backup.latest.find((f) => f.kind === "database");

  async function start() {
    if (!confirm(
      `Test restoring ${site.site_name}?\n\n` +
      `Imports the newest database backup${file ? ` (${file.name}, ${bytes(file.bytes)})` : ""} into a temporary database, unpacks the file backups into a temporary folder, checks them, then deletes all of it.\n\n` +
      "The live site's data isn't changed, but the server will be busier while it runs, so pick a quiet time.\n\n" +
      "This is recorded as an approval with your name and the time.",
    )) return;
    setBusy(true);
    setError(null);
    try {
      const run = await runsApi.startRestoreTest(site.deployment_id, site.site_name);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't start the restore test");
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col items-end gap-2">
      <Button variant="secondary" onClick={start} loading={busy} disabled={!file}>
        <DatabaseBackup className="size-4" /> Test restore
      </Button>
      {error && <Alert tone="error">{error}</Alert>}
    </div>
  );
}

/** A site's backups: health, the newest of each kind, database size history and restore tests. */
export function BackupDetail({ site }: { site: FrappeSiteInfo }) {
  const b = site.backup;
  if (!b) return null;
  const test = b.last_restore_test;
  return (
    <div className="border-t border-slate-100">
      <CardHeader
        title={<span className="flex items-center gap-2">Backups <HealthBadge status={b.status} /></span>}
        description={`${b.local_count} files on the server, ${bytes(b.local_bytes)}${b.checker.checked_at ? ` · last checked ${ago(b.checker.checked_at)}` : ""}`}
        action={<TestRestoreButton site={site} backup={b} />}
      />
      <CheckList checks={b.checks} />
      {b.latest.length > 0 && (
        <div className="overflow-x-auto border-t border-slate-100">
          <table className="min-w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs text-slate-500 uppercase">
              <tr><th className="px-6 py-2">Newest</th><th className="px-4 py-2">File</th><th className="px-4 py-2 text-right">Size</th><th className="px-4 py-2">Age</th><th className="px-4 py-2">Integrity</th><th className="px-4 py-2">Offsite</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {b.latest.map((f) => (
                <tr key={f.name} className="align-top">
                  <td className="px-6 py-2 font-medium">{KIND[f.kind] ?? f.kind}</td>
                  <td className="px-4 py-2 font-mono text-xs break-all">{f.name}</td>
                  <td className="px-4 py-2 text-right tabular-nums">{bytes(f.bytes)}</td>
                  <td className="px-4 py-2 text-xs">{ago(f.taken_at)}</td>
                  <td className="px-4 py-2" title={f.integrity_detail ?? undefined}><Badge tone={INTEGRITY[f.integrity]?.tone ?? "slate"}>{INTEGRITY[f.integrity]?.label ?? f.integrity}</Badge></td>
                  <td className="px-4 py-2"><Badge tone={OFFSITE[f.offsite]?.tone ?? "slate"}>{OFFSITE[f.offsite]?.label ?? f.offsite}</Badge></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="grid gap-6 border-t border-slate-100 p-6 lg:grid-cols-2">
        <div>
          <div className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">Database backup history</div>
          {b.history.length ? (
            <ul className="max-h-48 divide-y divide-slate-50 overflow-auto text-xs">
              {b.history.map((h) => (
                <li key={h.name} className="flex justify-between gap-4 py-1.5">
                  <span>{formatDate(h.taken_at)}{!h.local_present && <span className="text-slate-400"> · removed from the server</span>}</span>
                  <span className="tabular-nums">{bytes(h.bytes)}</span>
                </li>
              ))}
            </ul>
          ) : <p className="text-sm text-slate-500">None yet.</p>}
        </div>
        <div>
          <div className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">Last restore test</div>
          {test ? (
            <p className="text-sm text-slate-600">
              <Badge tone={test.ok ? "green" : "red"}>{test.ok ? "Passed" : "Failed"}</Badge>{" "}
              {ago(test.at)}{test.backup && <> using <span className="font-mono text-xs break-all">{test.backup}</span></>}{" "}
              <a href={`/runs/${test.run_id}`} className="text-brand-600 hover:underline">View run</a>
            </p>
          ) : <p className="text-sm text-slate-500">Never tested. A backup isn&apos;t proven until it has been restored.</p>}
        </div>
      </div>
    </div>
  );
}
