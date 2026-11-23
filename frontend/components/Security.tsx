"use client";

import { ArrowLeft, ArrowRight, ChevronDown, Clock, Download, FileText, Package, RotateCw, ShieldAlert, ShieldCheck, User, Wrench } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import { CheckIcon, RunStatusBadge, duration, isActive } from "@/components/runs";
import { HardenPicker, PatchPlanForm, SecurityLive } from "@/components/SecurityOps";
import { Alert, Badge, Button, Card, CardHeader, cx, formatDate, type BadgeTone } from "@/components/ui";
import { ApiError, runsApi, securityApi } from "@/lib/api";
import type { Check, DeploymentSecurity, PreflightServer, Run, RunSummary, SecurityCategory, SecuritySeverity, SecuritySummary } from "@/lib/types";

export const CATEGORY_LABELS: Record<SecurityCategory, string> = {
  access: "SSH and accounts",
  network: "Firewall and open ports",
  updates: "Updates and patches",
  services: "Services",
  files: "File permissions",
  frappe: "Frappe settings",
  vulnerabilities: "Known vulnerabilities",
  site: "Website (HTTPS)",
};
const CATEGORY_ORDER: SecurityCategory[] = ["access", "network", "updates", "vulnerabilities", "site", "frappe", "files", "services"];

const SEVERITY: Record<SecuritySeverity, { label: string; tone: BadgeTone; rank: number }> = {
  critical: { label: "Critical", tone: "red", rank: 0 },
  high: { label: "High", tone: "amber", rank: 1 },
  medium: { label: "Medium", tone: "sky", rank: 2 },
  low: { label: "Low", tone: "slate", rank: 3 },
};

export function SeverityBadge({ severity }: { severity?: SecuritySeverity | null }) {
  if (!severity) return null;
  const s = SEVERITY[severity];
  return <Badge tone={s.tone}>{s.label}</Badge>;
}

function gradeTone(grade: string | null | undefined): string {
  if (grade === "A") return "from-emerald-500 to-emerald-600";
  if (grade === "B") return "from-lime-500 to-emerald-600";
  if (grade === "C") return "from-amber-400 to-amber-600";
  if (grade === "D") return "from-orange-500 to-red-500";
  if (grade === "F") return "from-red-500 to-red-700";
  return "from-slate-300 to-slate-400";
}

export function ScoreBadge({ score, grade, size = "md" }: { score: number | null | undefined; grade: string | null | undefined; size?: "sm" | "md" | "lg" }) {
  const dims = size === "lg" ? "size-24 text-3xl" : size === "sm" ? "size-10 text-sm" : "size-14 text-lg";
  return (
    <div className={cx("grid shrink-0 place-items-center rounded-2xl bg-gradient-to-br font-semibold text-white shadow-lg shadow-slate-900/10", dims, gradeTone(grade))}
      title={score == null ? "Not scanned" : `Score ${score} / 100`}>
      <div className="text-center leading-none">
        <div>{grade ?? "–"}</div>
        {size !== "sm" && <div className="mt-1 text-[0.55em] font-medium opacity-90">{score ?? "–"}/100</div>}
      </div>
    </div>
  );
}

const securitySummary = (run: Run | RunSummary): SecuritySummary | null => {
  const s = "result" in run && run.result && "servers" in run.result ? run.result.summary : run.summary;
  return (s as unknown as SecuritySummary) ?? null;
};

// --------------------------------------------------------------------------- deployment card

export function SecurityCard({ deploymentId }: { deploymentId: string }) {
  const router = useRouter();
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [sec, setSec] = useState<DeploymentSecurity | null>(null);
  const [panel, setPanel] = useState<"fix" | "patch" | null>(null);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    runsApi.forDeployment(deploymentId).then(setRuns).catch(() => setRuns([]));
    securityApi.forDeployment(deploymentId).then(setSec).catch(() => setSec(null));
  }, [deploymentId]);

  const scans = (runs ?? []).filter((r) => r.kind === "security_scan");
  const last = scans[0];
  const lastDone = scans.find((r) => r.status === "succeeded");
  const s = lastDone ? securitySummary(lastDone) : null;

  async function start() {
    setStarting(true);
    setError(null);
    try {
      const run = await securityApi.startScan(deploymentId);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start the scan");
      setStarting(false);
    }
  }

  return (
    <Card className="overflow-hidden">
      <div className="flex items-start gap-4 p-6">
        {s ? <ScoreBadge score={s.score} grade={s.grade} /> : (
          <div className="grid size-11 shrink-0 place-items-center rounded-xl bg-gradient-to-br from-slate-700 to-slate-900 text-white shadow-lg">
            <ShieldCheck className="size-5" />
          </div>
        )}
        <div className="min-w-0 flex-1">
          <h3 className="font-semibold">Security scan</h3>
          <p className="mt-0.5 text-sm text-slate-500">
            Read-only: SSH, firewall, open ports, updates, accounts, Frappe settings, known vulnerabilities and HTTPS. Changes nothing.
          </p>
        </div>
      </div>
      {last && (
        <Link href={`/runs/${(lastDone ?? last).id}`} className="mx-6 mb-4 flex items-center gap-3 rounded-xl bg-slate-50 px-4 py-3 text-sm ring-1 ring-slate-200 transition hover:ring-brand-300">
          <RunStatusBadge status={last.status} />
          <span className="text-slate-600">{formatDate((lastDone ?? last).created_at)}</span>
          {s && (
            <span className="ml-auto flex gap-2 text-xs">
              {s.failed_by_severity?.critical > 0 && <span className="text-red-600">{s.failed_by_severity.critical} critical</span>}
              <span className="text-red-600">{s.fail} fail</span>
              <span className="text-amber-600">{s.warn} warn</span>
            </span>
          )}
          <ArrowRight className="size-4 text-slate-300" />
        </Link>
      )}
      {sec && <div className="px-6 pb-4"><SecurityLive sec={sec} /></div>}
      {sec && sec.runs.length > 0 && (
        <ul className="mx-6 mb-4 space-y-1 text-sm">
          {sec.runs.slice(0, 4).map((r) => (
            <li key={r.id}>
              <Link href={`/runs/${r.id}`} className="flex items-center gap-2 hover:text-brand-600">
                <RunStatusBadge status={r.status} />
                <span>{({ harden_plan: "Hardening plan", harden: "Hardening", patch_plan: "Patch plan", patch: "Patches" } as Record<string, string>)[r.kind]}</span>
                <span className="ml-auto text-xs text-slate-400">{formatDate(r.created_at)}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      {sec && panel === "fix" && (
        <div className="border-t border-slate-100 px-6 py-4">
          <HardenPicker deploymentId={deploymentId} tags={sec.tags} suggested={sec.suggested} onClose={() => setPanel(null)} />
        </div>
      )}
      {sec && panel === "patch" && (
        <div className="border-t border-slate-100 px-6 py-4">
          <PatchPlanForm deploymentId={deploymentId} production={sec.production} onClose={() => setPanel(null)} />
        </div>
      )}
      <div className="border-t border-slate-100 bg-slate-50/50 px-6 py-4">
        {error && <Alert tone="error" className="mb-3">{error}</Alert>}
        <Button onClick={start} loading={starting} disabled={!!last && isActive(last.status)} className="w-full">
          <ShieldCheck className="size-4" /> {last ? "Scan again" : "Run security scan"}
        </Button>
        {sec && (
          <div className="mt-2 grid grid-cols-2 gap-2">
            <Button variant="secondary" onClick={() => setPanel(panel === "fix" ? null : "fix")}>
              <Wrench className="size-4" /> Fix{sec.suggested.length ? ` (${sec.suggested.length})` : ""}
            </Button>
            <Button variant="secondary" onClick={() => setPanel(panel === "patch" ? null : "patch")}>
              <Package className="size-4" /> Patches
            </Button>
          </div>
        )}
      </div>
    </Card>
  );
}

// --------------------------------------------------------------------------- run view

type Finding = Check & { where: string };

const PATCH_CHECKS = new Set(["security_updates", "reboot_required"]);

function FindingRow({ f, deploymentId }: { f: Finding; deploymentId: string }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function fix() {
    setBusy(true);
    setError(null);
    try {
      const run = PATCH_CHECKS.has(f.id) ? await securityApi.patchPlan(deploymentId, "security") : await securityApi.hardenPlan(deploymentId, [f.fix_tag!]);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create the plan");
      setBusy(false);
    }
  }
  return (
    <li className={cx("px-6 py-3", f.status === "fail" && "bg-red-50/40")}>
      <button onClick={() => setOpen((v) => !v)} className="flex w-full items-start gap-3 text-left">
        <CheckIcon status={f.status} className="mt-0.5 shrink-0" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium text-slate-800">{f.label}</span>
            <SeverityBadge severity={f.severity} />
            <span className="font-mono text-xs text-slate-400">{f.where}</span>
          </div>
          <div className={cx("text-sm", f.status === "fail" ? "text-red-700" : "text-slate-600")}>{f.detail}</div>
        </div>
        {f.fix && <ChevronDown className={cx("mt-1 size-4 shrink-0 text-slate-400 transition", open && "rotate-180")} />}
      </button>
      {open && f.fix && (
        <div className="mt-2 ml-8 flex flex-wrap items-start gap-3 rounded-lg bg-slate-50 px-4 py-3 text-sm ring-1 ring-slate-200">
          <Wrench className="mt-0.5 size-4 shrink-0 text-slate-500" />
          <div className="min-w-0 flex-1">
            <div className="font-medium text-slate-700">How to fix</div>
            <div className="text-slate-600">{f.fix}</div>
          </div>
          {f.fix_tag || PATCH_CHECKS.has(f.id) ? (
            <Button variant="secondary" onClick={fix} loading={busy}
              title="Creates a plan that shows what would change. Nothing changes until it's approved.">
              {PATCH_CHECKS.has(f.id) ? "Plan patches" : "Plan fix"}
            </Button>
          ) : (
            <span className="text-xs text-slate-500">Fix by hand</span>
          )}
          {error && <div className="basis-full text-sm text-red-600">{error}</div>}
        </div>
      )}
    </li>
  );
}

export function SecurityRunView({ run }: { run: Run }) {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [rerunning, setRerunning] = useState(false);
  const [showLog, setShowLog] = useState(false);
  const [showAll, setShowAll] = useState<string | null>(null);
  const active = isActive(run.status);
  const servers: PreflightServer[] = run.result && "servers" in run.result ? run.result.servers : [];
  const s = securitySummary(run);
  const log = run.steps.map((st) => st.log).join("\n").trim();

  const findings: Finding[] = useMemo(() => {
    const out = servers.flatMap((g) => g.checks.filter((c) => (c.status === "fail" || c.status === "warn") && c.severity).map((c) => ({ ...c, where: g.hostname })));
    return out.sort((a, b) => SEVERITY[a.severity!].rank - SEVERITY[b.severity!].rank || (a.status === "fail" ? 0 : 1) - (b.status === "fail" ? 0 : 1));
  }, [servers]);

  async function rerun() {
    setRerunning(true);
    try {
      const next = await securityApi.startScan(run.deployment_id);
      router.push(`/runs/${next.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start the scan");
      setRerunning(false);
    }
  }

  return (
    <>
      <Link href={`/deployments/${run.deployment_id}`} className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> {run.site_name}
      </Link>

      <div className="mb-8 flex flex-wrap items-start justify-between gap-4 animate-fade-in">
        <div className="flex items-start gap-5">
          {s && !active && <ScoreBadge score={s.score} grade={s.grade} size="lg" />}
          <div>
            <div className="flex items-center gap-2 text-sm font-medium text-brand-600">
              <ShieldCheck className="size-4" /> Security scan <span className="font-normal text-slate-500">· read-only, nothing was changed</span>
            </div>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight">{run.site_name}</h1>
            <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-slate-500">
              <RunStatusBadge status={run.status} />
              <span>{run.client_name}</span>
              {run.requested_by_name && <span className="inline-flex items-center gap-1"><User className="size-3.5" /> {run.requested_by_name}</span>}
              <span className="inline-flex items-center gap-1">
                <Clock className="size-3.5" /> {formatDate(run.created_at)}
                {run.started_at && <> · {duration(run.started_at, run.finished_at)}</>}
              </span>
            </div>
          </div>
        </div>
        {!active && (
          <div className="flex flex-wrap gap-2">
            {s && (
              <>
                <a href={securityApi.reportUrl(run.id, "pdf")} className="inline-flex h-10 items-center gap-2 rounded-lg px-4 text-sm font-medium text-slate-600 hover:bg-slate-100">
                  <FileText className="size-4" /> Report (PDF)
                </a>
                <a href={securityApi.reportUrl(run.id, "pdf", true)} title="No IP addresses; for the client"
                  className="inline-flex h-10 items-center gap-2 rounded-lg px-4 text-sm font-medium text-slate-600 hover:bg-slate-100">
                  <Download className="size-4" /> Client version
                </a>
                <a href={securityApi.reportUrl(run.id, "md")} className="inline-flex h-10 items-center gap-2 rounded-lg px-4 text-sm font-medium text-slate-600 hover:bg-slate-100">
                  <Download className="size-4" /> Markdown
                </a>
              </>
            )}
            <Button variant="secondary" onClick={rerun} loading={rerunning}><RotateCw className="size-4" /> Scan again</Button>
          </div>
        )}
      </div>

      {error && <Alert tone="error" className="mb-6">{error}</Alert>}

      {active && (
        <Card className="mb-6 overflow-hidden">
          <div className="p-10 text-center">
            <div className="mx-auto mb-4 grid size-14 place-items-center rounded-full bg-brand-50">
              <ShieldCheck className="size-7 animate-pulse text-brand-600" />
            </div>
            <div className="font-medium">{run.status === "pending" ? "Waiting for a worker…" : "Scanning…"}</div>
            <p className="mt-1 text-sm text-slate-500">
              Reading SSH, firewall, update and Frappe settings over SSH, looking up known vulnerabilities, then checking the site&apos;s HTTPS from Launchpad.
            </p>
            <div className="mx-auto mt-6 flex max-w-md justify-center gap-6 text-sm">
              {run.steps.map((st) => (
                <div key={st.position} className="flex items-center gap-1.5">
                  <CheckIcon status={st.status === "succeeded" ? "pass" : st.status === "failed" ? "fail" : "pending"} className="size-4" />
                  <span className="text-slate-600">{st.name.replace(" (from Launchpad)", "")}</span>
                </div>
              ))}
            </div>
          </div>
        </Card>
      )}

      {!active && !run.result && run.error_summary && (
        <Alert tone="error" title="The scan couldn't run" className="mb-6">{run.error_summary}</Alert>
      )}

      {s && !active && (
        <div className="space-y-6">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {(["critical", "high", "medium", "low"] as SecuritySeverity[]).map((sev) => {
              const n = findings.filter((f) => f.severity === sev).length;
              return (
                <div key={sev} className={cx("rounded-xl px-4 py-3 ring-1", n ? (sev === "critical" ? "bg-red-50 text-red-700 ring-red-200" : sev === "high" ? "bg-amber-50 text-amber-800 ring-amber-200" : "bg-sky-50 text-sky-700 ring-sky-200") : "bg-emerald-50 text-emerald-700 ring-emerald-200")}>
                  <div className="text-2xl font-semibold tabular-nums">{n}</div>
                  <div className="text-xs font-medium opacity-80">{SEVERITY[sev].label} findings</div>
                </div>
              );
            })}
          </div>

          {run.status === "failed" && run.error_summary && <Alert tone="error" title={run.error_summary} />}

          <Card className="overflow-hidden">
            <CardHeader
              title={findings.length ? "Findings to fix" : "No findings"}
              description={findings.length
                ? "Most severe first. Open a finding to see the fix; Plan fix shows what would change, and you approve it to apply."
                : `All ${s.pass} checks passed${s.skip ? ` (${s.skip} skipped)` : ""}.`}
            />
            {findings.length > 0 ? (
              <ul className="divide-y divide-slate-100">{findings.map((f) => <FindingRow key={`${f.where}-${f.id}`} f={f} deploymentId={run.deployment_id} />)}</ul>
            ) : (
              <div className="flex items-center gap-3 px-6 pb-6 text-sm text-emerald-700"><ShieldCheck className="size-5" /> Nothing to fix.</div>
            )}
          </Card>

          <div className="grid gap-6 lg:grid-cols-2">
            {servers.map((g) => {
              const fails = g.checks.filter((c) => c.status === "fail").length;
              const open = showAll === g.hostname;
              const byCat = CATEGORY_ORDER.map((cat) => ({ cat, checks: g.checks.filter((c) => c.category === cat) })).filter((x) => x.checks.length);
              const reach = g.checks.find((c) => c.id === "reach");
              return (
                <Card key={g.hostname} className="overflow-hidden">
                  <button onClick={() => setShowAll(open ? null : g.hostname)} className="flex w-full items-center gap-3 border-b border-slate-100 px-6 py-4 text-left">
                    <div className={cx("grid size-9 place-items-center rounded-lg text-white", fails ? "bg-red-600" : "bg-slate-900")}>
                      {fails ? <ShieldAlert className="size-4" /> : <ShieldCheck className="size-4" />}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="font-mono font-medium">{g.hostname}</div>
                      <div className="font-mono text-xs text-slate-500">{g.address}</div>
                    </div>
                    <span className="text-xs text-slate-500">{g.checks.filter((c) => c.status === "pass").length}/{g.checks.filter((c) => c.status !== "skip").length} pass</span>
                    <ChevronDown className={cx("size-4 text-slate-400 transition", open && "rotate-180")} />
                  </button>
                  {reach && reach.status !== "pass" && <div className="border-b border-slate-100 bg-amber-50/50 px-6 py-2 text-sm text-amber-800">{reach.detail}</div>}
                  {open ? byCat.map(({ cat, checks }) => (
                    <div key={cat}>
                      <div className="bg-slate-50 px-6 py-1.5 text-xs font-medium tracking-wide text-slate-500 uppercase">{CATEGORY_LABELS[cat]}</div>
                      <ul className="divide-y divide-slate-50">
                        {checks.filter((c) => c.id !== "reach").map((c) => (
                          <li key={c.id} className="flex gap-3 px-6 py-2.5">
                            <CheckIcon status={c.status} className="mt-0.5 shrink-0" />
                            <div className="min-w-0">
                              <div className="text-sm font-medium text-slate-800">{c.label}</div>
                              <div className="text-sm text-slate-500">{c.detail}</div>
                            </div>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )) : (
                    <div className="flex flex-wrap gap-2 px-6 py-3">
                      {byCat.map(({ cat, checks }) => {
                        const f = checks.filter((c) => c.status === "fail").length;
                        const w = checks.filter((c) => c.status === "warn").length;
                        return (
                          <Badge key={cat} tone={f ? "red" : w ? "amber" : "green"}>{CATEGORY_LABELS[cat]}{f + w ? `: ${f + w}` : ""}</Badge>
                        );
                      })}
                    </div>
                  )}
                </Card>
              );
            })}
          </div>
        </div>
      )}

      {log && (
        <Card className="mt-6 overflow-hidden">
          <button onClick={() => setShowLog((v) => !v)} className="flex w-full items-center justify-between px-6 py-4 text-left">
            <div>
              <div className="font-semibold">Scan log</div>
              <div className="text-sm text-slate-500">Secrets are masked before the log is stored.</div>
            </div>
            <ChevronDown className={cx("size-5 text-slate-400 transition", showLog && "rotate-180")} />
          </button>
          {showLog && <pre className="max-h-[32rem] overflow-auto bg-slate-950 p-5 font-mono text-xs leading-relaxed text-slate-300">{log}</pre>}
        </Card>
      )}
    </>
  );
}
