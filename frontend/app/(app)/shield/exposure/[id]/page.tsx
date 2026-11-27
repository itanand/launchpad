"use client";

import { ArrowLeft, Loader2, Lock, Radar } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { use, useCallback, useEffect, useState } from "react";

import { Counts, FixButton, SeverityBadge, ShieldScore, ShieldTabs } from "@/components/Shield";
import { Alert, Badge, Button, Card, CardHeader, PageHeader, Spinner, cx, formatDate } from "@/components/ui";
import { ApiError, shieldApi, type ScanProfile } from "@/lib/api";
import type { ExposureScanInfo } from "@/lib/types";

export default function ExposureScanPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const [s, setS] = useState<ExposureScanInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => shieldApi.getScan(id).then(setS).catch((e) => setError(e instanceof ApiError ? e.message : "Scan not found")), [id]);
  useEffect(() => { load(); }, [load]);
  const active = s?.status === "queued" || s?.status === "running";
  useEffect(() => {
    if (!active) return;
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [active, load]);

  if (!s) return error ? <Alert tone="error">{error}</Alert> : <Spinner />;

  async function rescan() {
    setBusy(true); setError(null);
    try {
      const n = await shieldApi.scan(s!.client_id, s!.address, s!.profile as ScanProfile);
      router.push(`/shield/exposure/${n.id}`);
    } catch (e) { setError(e instanceof ApiError ? e.message : "Couldn't start the scan"); setBusy(false); }
  }

  const open = (s.ports ?? []).filter((p) => p.state === "open");
  const flagged = new Map((s.findings ?? []).filter((f) => f.id.startsWith("port:")).map((f) => [f.port, f.severity]));

  return (
    <>
      <PageHeader title="Shield" description="External port scan from the Launchpad host: TCP connect, light version detection and certificate details. No intrusive scripts." />
      <ShieldTabs />
      <Link href={`/shield/exposure?client=${s.client_id}`} className="mb-4 inline-flex items-center gap-1 text-sm text-slate-500 hover:text-slate-800">
        <ArrowLeft className="size-4" /> {s.client_name ?? "Exposure"}
      </Link>
      {error && <Alert tone="error" className="mb-4">{error}</Alert>}

      <Card className="mb-6 flex flex-wrap items-center gap-5 px-6 py-5">
        {s.status === "succeeded" ? <ShieldScore score={s.summary.score} /> : <div className="grid size-14 place-items-center rounded-2xl bg-slate-100">
          {active ? <Loader2 className="size-6 animate-spin text-slate-400" /> : <Radar className="size-6 text-slate-400" />}</div>}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-lg font-semibold">{s.address}</span>
            {s.address !== s.ip && <span className="font-mono text-sm text-slate-500">{s.ip}</span>}
            <Badge tone={s.status === "failed" ? "red" : active ? "sky" : "green"}>{s.status}</Badge>
          </div>
          <div className="mt-1 text-sm text-slate-500">
            {s.profile} · {s.trigger === "schedule" ? "scheduled" : "manual"} · started {formatDate(s.created_at)}
            {s.finished_at && ` · finished ${formatDate(s.finished_at)}`}{s.scanner && ` · ${s.scanner}`}
          </div>
          {s.status === "succeeded" && <div className="mt-2"><Counts s={s.summary} /></div>}
        </div>
        <Button variant="secondary" onClick={rescan} loading={busy} disabled={active}><Radar className="size-4" /> Scan again</Button>
      </Card>

      {s.error && <Alert tone="error" title="The scan failed" className="mb-6">{s.error}</Alert>}
      {active && <Alert tone="info" className="mb-6">Scanning. This page refreshes by itself.</Alert>}

      {s.status === "succeeded" && (
        <>
          {(!!s.changes.opened?.length || !!s.changes.closed?.length) && (
            <Alert tone={s.changes.opened?.length ? "warning" : "success"} className="mb-6" title="Since the previous scan">
              {!!s.changes.opened?.length && <div>Newly open: {s.changes.opened.join(", ")}</div>}
              {!!s.changes.closed?.length && <div>Closed: {s.changes.closed.join(", ")}</div>}
            </Alert>
          )}
          <Card className="mb-6 overflow-hidden">
            <CardHeader title="Findings" description="Database, cache and admin ports open to the internet, unexpected ports, and certificate problems. With a matching hardening fix, Fix plans it (check mode, then approval)." />
            {(s.findings ?? []).length === 0 ? <div className="px-6 pb-5 text-sm text-emerald-700">Nothing unexpected is open.</div> : (
              <ul className="divide-y divide-slate-100">
                {(s.findings ?? []).map((f) => (
                  <li key={f.id} className="flex flex-wrap items-start gap-3 px-6 py-3">
                    <SeverityBadge severity={f.severity} />
                    <div className="min-w-0 flex-1">
                      <div className="text-sm font-medium">{f.title}</div>
                      {f.detail && <div className="text-xs text-slate-500">{f.detail}</div>}
                      <div className="mt-1 text-xs text-slate-600">Fix: {f.fix}</div>
                    </div>
                    {f.fix_tags.length > 0 && f.deployment_id && <FixButton deploymentId={f.deployment_id} tags={f.fix_tags} />}
                  </li>
                ))}
              </ul>
            )}
          </Card>
          <Card className="mb-6 overflow-hidden">
            <CardHeader title={`Open ports (${open.length})`} />
            <table className="w-full text-sm">
              <thead className="bg-slate-50 text-left text-xs text-slate-500">
                <tr><th className="px-6 py-2 font-medium">Port</th><th className="px-3 py-2 font-medium">Service</th><th className="px-3 py-2 font-medium">Detected</th><th className="px-6 py-2 font-medium">TLS</th></tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {open.map((p) => (
                  <tr key={p.port} className={cx(flagged.get(p.port) === "critical" && "bg-red-50/60")}>
                    <td className="px-6 py-2 font-mono">{p.port}/{p.protocol} {flagged.has(p.port) && <SeverityBadge severity={flagged.get(p.port)!} />}</td>
                    <td className="px-3 py-2">{p.service ?? "unknown"}{p.tunnel === "ssl" && " (TLS)"}</td>
                    <td className="px-3 py-2 text-slate-600">{[p.product, p.version].filter(Boolean).join(" ") || "–"}</td>
                    <td className="px-6 py-2 text-xs text-slate-600">
                      {p.tls ? <span className="inline-flex items-center gap-1"><Lock className="size-3" />{p.tls.subject ?? "?"} · {p.tls.issuer ?? "?"}
                        {p.tls.days_left != null && <> · {p.tls.days_left} days left</>}{p.tls.self_signed && " · self-signed"}</span> : "–"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        </>
      )}

      {(s.history ?? []).length > 1 && (
        <Card className="overflow-hidden">
          <CardHeader title="History of this address" />
          <ul className="divide-y divide-slate-100">
            {(s.history ?? []).map((h) => (
              <li key={h.id}>
                <Link href={`/shield/exposure/${h.id}`} className={cx("flex flex-wrap items-center gap-3 px-6 py-2.5 text-sm hover:bg-slate-50", h.id === s.id && "bg-slate-50")}>
                  <span className="w-44 text-slate-500">{formatDate(h.created_at)}</span>
                  <Badge tone={h.status === "failed" ? "red" : h.status === "succeeded" ? "slate" : "sky"}>{h.status}</Badge>
                  <span className="text-xs text-slate-600">open: {(h.summary.open_ports ?? []).join(", ") || "–"}</span>
                  {h.status === "succeeded" && <Counts s={h.summary} />}
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}
