"use client";

import { ArrowRight, Download, FileText, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { LineChart } from "@/components/charts";
import { Counts, FixButton, SeverityBadge, ShieldScore, ShieldTabs } from "@/components/Shield";
import { Alert, Card, CardHeader, EmptyState, LinkButton, PageHeader, Spinner, formatDate } from "@/components/ui";
import { ApiError, shieldApi } from "@/lib/api";
import type { ShieldOverview } from "@/lib/types";

const SOURCE: Record<string, string> = {
  server_scan: "Server scan", exposure: "Exposure scan", code: "Code checks", image: "Image scan",
  frappe_app: "Custom Frappe app", iac: "Terraform", dast: "DAST",
};

export default function ShieldPage() {
  const [ov, setOv] = useState<ShieldOverview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    shieldApi.overview().then(setOv).catch((e) => setError(e instanceof ApiError ? e.message : "Couldn't load Shield"));
  }, []);

  const critical = ov?.findings.filter((f) => f.severity === "critical").length ?? 0;
  const trend = (ov?.trend ?? []).filter((t) => t.score !== null);

  return (
    <>
      <PageHeader
        title="Shield"
        description="Security across every client: server and site scans, exposure to the internet, code checks on every deploy, and sign-in activity. Worst first."
      />
      <ShieldTabs />
      {error && <Alert tone="error" className="mb-6">{error}</Alert>}
      {!ov ? (error ? null : <Spinner />) : (
        <>
          <div className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
            <Card className="flex items-center gap-4 px-5 py-4 lg:col-span-2">
              <ShieldScore score={ov.score} />
              <div>
                <div className="text-sm font-medium text-slate-900">Shield score</div>
                <div className="text-xs text-slate-500">Mean of the clients below. Each client&apos;s score averages its server scans, its
                  worst exposure scan and its code checks (0-100, higher is better).</div>
              </div>
            </Card>
            <Stat n={critical} label="Critical findings" tone={critical ? "text-red-600" : "text-emerald-600"} />
            <Stat n={ov.running.exposure_scans} label="Scans running" />
            <Link href="/shield/sign-ins"><Stat n={ov.new_locations_7d} label="New sign-in locations (7 days)" tone={ov.new_locations_7d ? "text-amber-600" : "text-slate-900"} /></Link>
          </div>

          {trend.length >= 2 && (
            <Card className="mb-6 px-6 py-5">
              <LineChart title="Shield score, last 90 days" times={trend.map((t) => new Date(t.day).getTime())}
                series={[{ name: "Score", values: trend.map((t) => t.score) }]} format={(v) => String(Math.round(v))} yMax={100} />
            </Card>
          )}

          <Card className="mb-6 overflow-hidden">
            <CardHeader title="Fix these first" description="Critical and high findings from the latest scans and checks of every client." />
            {ov.findings.length === 0 ? (
              <EmptyState icon={ShieldCheck} title="No critical or high findings"
                description="Run a server scan, an exposure scan, or deploy an app to see results here."
                action={<LinkButton href="/shield/exposure" variant="secondary">Scan exposure</LinkButton>} />
            ) : (
              <ul className="divide-y divide-slate-100">
                {ov.findings.slice(0, 25).map((f, i) => {
                  const tags = f.fix_tags?.length ? f.fix_tags : f.fix_tag ? [f.fix_tag] : [];
                  return (
                    <li key={i} className="flex flex-wrap items-start gap-3 px-6 py-3">
                      <SeverityBadge severity={f.severity} />
                      <div className="min-w-0 flex-1">
                        <Link href={f.link} className="text-sm font-medium hover:text-brand-600">{f.title}</Link>
                        <div className="text-xs text-slate-500">{f.client} · {SOURCE[f.source] ?? f.source} · <span className="font-mono">{f.where}</span>{f.at ? ` · ${formatDate(f.at)}` : ""}</div>
                        {f.fix && <div className="mt-1 text-xs text-slate-600">Fix: {f.fix}</div>}
                      </div>
                      {tags.length > 0 && f.deployment_id && <FixButton deploymentId={f.deployment_id} tags={tags} />}
                    </li>
                  );
                })}
              </ul>
            )}
          </Card>

          <Card className="overflow-hidden">
            <CardHeader title="Clients" description="Lowest score first. The customer copy of the report has no IP addresses or internal links." />
            {ov.clients.length === 0 ? (
              <EmptyState icon={ShieldCheck} title="No security data yet" description="Scores appear once a client has a scan or a code check." />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead className="bg-slate-50 text-left text-xs text-slate-500">
                    <tr>
                      <th className="px-6 py-2 font-medium">Client</th>
                      <th className="px-3 py-2 font-medium">Score</th>
                      <th className="px-3 py-2 font-medium">Servers & sites</th>
                      <th className="px-3 py-2 font-medium">Exposure</th>
                      <th className="px-3 py-2 font-medium">Code</th>
                      <th className="px-3 py-2 font-medium">Open findings</th>
                      <th className="px-6 py-2 text-right font-medium">Security report</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {ov.clients.map((c) => (
                      <tr key={c.client_id}>
                        <td className="px-6 py-3">
                          <Link href={`/shield/exposure?client=${c.client_id}`} className="font-medium hover:text-brand-600">{c.name}</Link>
                        </td>
                        <td className="px-3 py-3"><ShieldScore score={c.score} size="sm" /></td>
                        <td className="px-3 py-3 tabular-nums">{c.servers ?? "–"}</td>
                        <td className="px-3 py-3 tabular-nums">{c.exposure ?? "–"}</td>
                        <td className="px-3 py-3 tabular-nums">{c.code ?? "–"}</td>
                        <td className="px-3 py-3"><Counts s={{ critical: c.critical, high: c.high }} /></td>
                        <td className="px-6 py-3 text-right">
                          <span className="inline-flex gap-3 text-xs">
                            <a href={shieldApi.reportUrl(c.client_id, "md")} className="inline-flex items-center gap-1 text-slate-600 hover:text-slate-900"><FileText className="size-3.5" /> Markdown</a>
                            <a href={shieldApi.reportUrl(c.client_id, "pdf")} className="inline-flex items-center gap-1 text-slate-600 hover:text-slate-900"><Download className="size-3.5" /> PDF</a>
                            <a href={shieldApi.reportUrl(c.client_id, "pdf", true)} className="inline-flex items-center gap-1 font-medium text-slate-900 hover:underline"><Download className="size-3.5" /> Customer PDF</a>
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
          <div className="mt-4 flex items-center justify-between text-xs text-slate-400">
            <span>{ov.attribution}</span>
            <Link href="/shield/code" className="inline-flex items-center gap-1 hover:text-slate-700">All code checks <ArrowRight className="size-3" /></Link>
          </div>
        </>
      )}
    </>
  );
}

function Stat({ n, label, tone = "text-slate-900" }: { n: number | string; label: string; tone?: string }) {
  return (
    <Card className="h-full px-5 py-4">
      <div className={`text-2xl font-semibold tabular-nums ${tone}`}>{n}</div>
      <div className="text-xs font-medium text-slate-500">{label}</div>
    </Card>
  );
}
