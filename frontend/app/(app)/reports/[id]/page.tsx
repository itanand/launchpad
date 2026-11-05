"use client";

import { ArrowLeft, Download, FileDown, Lock, Printer } from "lucide-react";
import Link from "next/link";
import { use, useEffect, useState } from "react";

import { TierBadge } from "@/components/brand";
import { RunStatusBadge } from "@/components/runs";
import { Alert, Badge, Card, CardHeader, Spinner, cx } from "@/components/ui";
import { ApiError, reportsApi } from "@/lib/api";
import type { HandoverReport, ReportSection } from "@/lib/types";

const RESULT_TONE: Record<string, string> = {
  PASS: "text-emerald-700",
  WARN: "text-amber-700",
  FAIL: "text-red-700",
  SKIP: "text-slate-400",
};

function Section({ sec }: { sec: ReportSection }) {
  const isCreds = sec.title.startsWith("Credentials");
  return (
    <Card className="overflow-hidden break-inside-avoid">
      <CardHeader title={<span className="inline-flex items-center gap-2">{isCreds && <Lock className="size-4 text-slate-500" />}{sec.title}</span>} />
      <div className="space-y-4 p-6">
        {sec.text && <p className="text-sm text-slate-600">{sec.text}</p>}
        {sec.kv && (
          <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[12rem_1fr]">
            {sec.kv.map(([k, v]) => (
              <div key={k} className="contents">
                <dt className="text-slate-500">{k}</dt>
                <dd className="font-medium break-words text-slate-900">{v}</dd>
              </div>
            ))}
          </dl>
        )}
        {sec.table && (
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                  {sec.table[0].map((h) => (
                    <th key={h} className="py-2 pr-4">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {sec.table[1].map((row, i) => (
                  <tr key={i}>
                    {row.map((c, j) => (
                      <td key={j} className={cx("py-2 pr-4 align-top", RESULT_TONE[c] && `font-semibold ${RESULT_TONE[c]}`, /^(python|sudo|cd |\/)/.test(c) && "font-mono text-xs")}>
                        {c}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Card>
  );
}

export default function ReportPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [rep, setRep] = useState<HandoverReport | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    reportsApi.get(id).then(setRep).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load the report"));
  }, [id]);

  if (error)
    return (
      <>
        <Link href={`/deployments/${id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
          <ArrowLeft className="size-4" /> Deployment
        </Link>
        <Alert tone="info" title="No report yet">{error}</Alert>
      </>
    );
  if (!rep) return <Spinner />;
  const d = rep.deployment;

  return (
    <>
      <Link href={`/deployments/${id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900 print:hidden">
        <ArrowLeft className="size-4" /> {d.site_name}
      </Link>
      <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="text-sm font-medium text-brand-600">Handover report</div>
          <h1 className="mt-1 font-mono text-2xl font-semibold">{d.site_name}</h1>
          <div className="mt-2 flex flex-wrap items-center gap-2 text-sm text-slate-500">
            <span>{rep.client.name}</span>
            <TierBadge tier={d.tier} />
            <Badge>{d.frappe_version}</Badge>
            {rep.verification ? <RunStatusBadge status={rep.verification.status} /> : <Badge tone="amber">not verified</Badge>}
            <span>generated {rep.generated_at}</span>
          </div>
        </div>
        <div className="flex gap-2 print:hidden">
          <a href={reportsApi.markdownUrl(id)} className="inline-flex h-10 items-center gap-2 rounded-lg bg-white px-4 text-sm font-medium text-slate-700 shadow-sm ring-1 ring-slate-200 hover:bg-slate-50">
            <Download className="size-4" /> Markdown
          </a>
          <a href={reportsApi.pdfUrl(id)} className="inline-flex h-10 items-center gap-2 rounded-lg bg-brand-600 px-4 text-sm font-medium text-white shadow-sm hover:bg-brand-700">
            <FileDown className="size-4" /> PDF
          </a>
          <button onClick={() => window.print()} className="inline-flex h-10 items-center gap-2 rounded-lg px-3 text-sm text-slate-600 hover:bg-slate-100" title="Print">
            <Printer className="size-4" />
          </button>
        </div>
      </div>
      {!rep.verification && (
        <Alert tone="warning" title="This install hasn't been verified yet" className="mb-6">
          Run verification from the deployment page so the report includes the post-install checks.
        </Alert>
      )}
      <Alert tone="info" className="mb-6">
        Credentials are referenced, not printed. They stay encrypted in Launchpad; an admin retrieves one from the Launchpad host with the command shown, and every retrieval is audited.
      </Alert>
      <div className="space-y-6">
        {rep.sections.map((sec) => (
          <Section key={sec.title} sec={sec} />
        ))}
      </div>
    </>
  );
}
