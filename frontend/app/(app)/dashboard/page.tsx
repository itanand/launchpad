"use client";

import { Activity, ArrowRightLeft, Wrench, AlertTriangle, ArrowRight, BadgeCheck, Building2, Calculator, CheckCircle2, DatabaseBackup, DollarSign, FileText, GitBranch, HeartPulse, PlayCircle, Plus, Radar, Rocket, RotateCw, Server, Settings, ShieldCheck, TrendingDown, XCircle } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { RunStatusBadge } from "@/components/runs";
import { Badge, Card, CardHeader, EmptyState, LinkButton, PageHeader, Spinner, cx, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { CertificatesCard } from "@/components/Day2";
import { SecurityDashboardCard } from "@/components/SecurityDashboardCard";
import { dashboardApi } from "@/lib/api";
import type { DashboardSummary, RunKind } from "@/lib/types";

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

const KIND: Record<RunKind, { label: string; icon: React.ComponentType<{ className?: string }> }> = {
  preflight: { label: "Preflight", icon: Radar },
  plan: { label: "Plan", icon: GitBranch },
  execute: { label: "Install", icon: Rocket },
  verify: { label: "Verify", icon: BadgeCheck },
  usage: { label: "Usage", icon: Activity },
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

const ATTENTION = {
  approval: { icon: ShieldCheck, tone: "bg-violet-50 text-violet-600", cta: "Review & approve" },
  failed_install: { icon: RotateCw, tone: "bg-red-50 text-red-600", cta: "Resume" },
  verify_failed: { icon: AlertTriangle, tone: "bg-amber-50 text-amber-600", cta: "See checks" },
};

const MODULES = [
  { href: "/intakes", icon: Calculator, title: "Sizing", text: "Intake → recommended tier and server sizes. Draft from client notes with Claude." },
  { href: "/costs", icon: DollarSign, title: "Cloud costs", text: "Monthly cost of each tier on AWS, Azure, GCP, DigitalOcean and Hetzner." },
  { href: "/deployments/new", icon: Rocket, title: "New deployment", text: "Wizard with tier diagrams, live validation and YAML/CSV upload." },
  { href: "/runs", icon: PlayCircle, title: "Runs", text: "Every preflight, plan, install, verification and usage pull, with full logs." },
  { href: "/reports", icon: FileText, title: "Handover reports", text: "Servers, versions, checks, backups. Markdown and PDF." },
  { href: "/optimization", icon: TrendingDown, title: "Optimization", text: "Measured usage vs. cost: right-size and switch providers." },
];

/** Metric card: label, large number, context line. Monochrome; `tone` is kept for callers but no longer coloured. */
function Stat({ icon: Icon, label, value, hint, href }: {
  icon: React.ComponentType<{ className?: string }>; label: string; value: number | string; hint?: string; tone: string; href: string;
}) {
  return (
    <Link href={href} className="group">
      <Card className="p-5 transition-colors group-hover:border-slate-300">
        <div className="flex items-center justify-between text-[13px] font-medium text-slate-500">
          {label}
          <Icon className="size-4 text-slate-400 transition-colors group-hover:text-slate-900" />
        </div>
        <div className="mt-3 text-3xl font-semibold tracking-tight tabular-nums text-slate-950">{value}</div>
        {hint && <div className="mt-1 truncate text-xs text-slate-500">{hint}</div>}
      </Card>
    </Link>
  );
}

function Bar({ parts }: { parts: { n: number; cls: string; label: string }[] }) {
  const total = parts.reduce((a, p) => a + p.n, 0);
  if (!total) return <div className="h-2 rounded-full bg-slate-100" />;
  return (
    <div className="flex h-2 overflow-hidden rounded-full bg-slate-100">
      {parts.filter((p) => p.n).map((p) => (
        <div key={p.label} className={p.cls} style={{ width: `${(p.n / total) * 100}%` }} title={`${p.label}: ${p.n}`} />
      ))}
    </div>
  );
}

export default function DashboardPage() {
  const user = useUser();
  const [s, setS] = useState<DashboardSummary | null>(null);

  useEffect(() => {
    dashboardApi.summary().then(setS).catch(() => undefined);
  }, []);

  if (!s) return <Spinner />;
  const c = s.counts;
  const runs = (s.runs_7d.succeeded ?? 0) + (s.runs_7d.failed ?? 0) + (s.runs_7d.running ?? 0) + (s.runs_7d.pending ?? 0) + (s.runs_7d.approved ?? 0);
  const freshPrices = s.pricing.filter((p) => p.status === "ok" && !p.stale).length;

  return (
    <>
      <PageHeader
        eyebrow={greeting()}
        title={`Welcome, ${user.full_name.split(" ")[0]}`}
        description="Everything across client deployments: what needs you, what's running, and how the installed sites are doing."
        actions={
          <>
            <LinkButton href="/intakes/new" variant="secondary"><Calculator className="size-4" /> New intake</LinkButton>
            <LinkButton href="/deployments/new"><Plus className="size-4" /> New deployment</LinkButton>
          </>
        }
      />

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat icon={Building2} label="Clients" value={c.clients} hint={`${c.intakes} sizing intakes`} tone="bg-sky-50 text-sky-600" href="/clients" />
        <Stat icon={Rocket} label="Deployments" value={c.deployments} hint={`${c.production_deployments} production · T1 ${s.by_tier["1"]} · T2 ${s.by_tier["2"]} · T3 ${s.by_tier["3"]}`} tone="bg-slate-100 text-slate-900" href="/deployments" />
        <Stat icon={Server} label="Servers managed" value={c.servers} hint={`${c.reports} handover reports`} tone="bg-violet-50 text-violet-600" href="/reports" />
        <Stat icon={PlayCircle} label="Runs this week" value={runs} hint={`${s.runs_7d.succeeded ?? 0} succeeded · ${s.runs_7d.failed ?? 0} failed`} tone="bg-emerald-50 text-emerald-600" href="/runs" />
      </div>

      <div className="mt-8 grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader title="Needs attention" description="Plans waiting for approval, installs to resume, sites failing verification" />
          {s.attention.length === 0 ? (
            <EmptyState icon={CheckCircle2} title="All clear" description="Nothing is waiting on you right now." />
          ) : (
            <ul className="divide-y divide-slate-100">
              {s.attention.map((a) => {
                const A = ATTENTION[a.kind];
                return (
                  <li key={`${a.kind}-${a.run_id}`}>
                    <Link href={`/runs/${a.run_id}`} className="flex items-center gap-4 px-6 py-3.5 transition hover:bg-slate-50">
                      <div className={cx("grid size-9 shrink-0 place-items-center rounded-lg", A.tone)}><A.icon className="size-4" /></div>
                      <div className="min-w-0 flex-1">
                        <div className="truncate font-medium text-slate-900">{a.site_name} <span className="font-normal text-slate-500">· {a.client_name}</span></div>
                        <div className="truncate text-sm text-slate-500">{a.text}{a.at && ` · ${formatDate(a.at)}`}</div>
                      </div>
                      {a.production && <Badge tone="red">production</Badge>}
                      <span className="hidden text-sm font-medium text-brand-600 sm:inline">{A.cta}</span>
                      <ArrowRight className="size-4 text-slate-300" />
                    </Link>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card className="p-6">
          <div className="flex items-center gap-2 font-semibold"><HeartPulse className="size-4 text-emerald-600" /> Installed sites</div>
          <p className="mt-1 text-sm text-slate-500">Latest post-install verification per site</p>
          <div className="mt-5 space-y-4">
            <Bar parts={[
              { n: s.health.healthy, cls: "bg-emerald-500", label: "Healthy" },
              { n: s.health.issues, cls: "bg-red-500", label: "Issues" },
              { n: s.health.unverified, cls: "bg-slate-300", label: "Not verified" },
            ]} />
            <dl className="grid grid-cols-3 gap-2 text-center text-sm">
              <div><dt className="text-2xl font-semibold text-emerald-600">{s.health.healthy}</dt><dd className="text-xs text-slate-500">healthy</dd></div>
              <div><dt className="text-2xl font-semibold text-red-600">{s.health.issues}</dt><dd className="text-xs text-slate-500">issues</dd></div>
              <div><dt className="text-2xl font-semibold text-slate-400">{s.health.unverified}</dt><dd className="text-xs text-slate-500">not verified</dd></div>
            </dl>
          </div>
          <div className="mt-6 border-t border-slate-100 pt-5">
            <div className="flex items-center justify-between text-sm font-semibold">
              <span className="flex items-center gap-2"><DollarSign className="size-4 text-slate-500" /> Price catalogs</span>
              <Link href="/costs" className="text-xs font-medium text-brand-600">{freshPrices}/{s.pricing.length} fresh</Link>
            </div>
            <ul className="mt-3 space-y-1.5 text-xs">
              {s.pricing.map((p) => (
                <li key={p.provider} className="flex items-center gap-2">
                  {p.status === "ok" ? <CheckCircle2 className={cx("size-3.5", p.stale ? "text-amber-500" : "text-emerald-600")} /> : <XCircle className="size-3.5 text-slate-300" />}
                  <span className="text-slate-700">{p.label}</span>
                  <span className="font-mono text-slate-400">{p.region}</span>
                  <span className="ml-auto text-slate-400">{p.fetched_at ? formatDate(p.fetched_at) : "never"}</span>
                </li>
              ))}
            </ul>
          </div>
        </Card>
      </div>

      <SecurityDashboardCard />
      <div className="mt-6"><CertificatesCard /></div>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader title="Recent runs" action={<Link href="/runs" className="text-sm font-medium text-brand-600 hover:text-brand-700">View all</Link>} />
          {s.recent_runs.length === 0 ? (
            <EmptyState icon={PlayCircle} title="No runs yet" description="Runs appear here once you run preflight on a deployment." />
          ) : (
            <ul className="divide-y divide-slate-100">
              {s.recent_runs.map((r) => {
                const K = KIND[r.kind] ?? KIND.preflight;
                return (
                  <li key={r.id}>
                    <Link href={`/runs/${r.id}`} className="flex items-center gap-4 px-6 py-3 transition hover:bg-slate-50">
                      <K.icon className="size-4 text-slate-400" />
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-sm"><span className="font-medium">{K.label}</span> · <span className="font-mono">{r.site_name}</span></div>
                        <div className="truncate text-xs text-slate-500">{r.client_name} · {formatDate(r.created_at)}</div>
                      </div>
                      <RunStatusBadge status={r.status} />
                    </Link>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card className="overflow-hidden">
          <div className="relative overflow-hidden bg-slate-950 p-6 text-white">
            <div className="bg-grid-dark absolute inset-0 [mask-image:linear-gradient(to_bottom,black,transparent)]" />
            <Radar className="relative size-6 text-slate-300" />
            <h3 className="relative mt-3 font-semibold">Getting a new client live</h3>
            <p className="relative mt-1 text-sm text-slate-400">The path every deployment follows.</p>
          </div>
          <ol className="space-y-3 p-6 text-sm">
            {[
              ["Create the client and add its SSH key", "/clients"],
              ["Size it (intake) and compare clouds", "/intakes/new"],
              ["Create the deployment from the recommendation", "/deployments/new"],
              ["Preflight → plan → approve → install", "/deployments"],
              ["Verify and hand over the report", "/reports"],
            ].map(([label, href], i) => (
              <li key={label}>
                <Link href={href} className="group flex items-center gap-3">
                  <span className="grid size-6 shrink-0 place-items-center rounded-full bg-slate-100 text-xs font-semibold text-slate-600 group-hover:bg-slate-950 group-hover:text-white">{i + 1}</span>
                  <span className="text-slate-700 group-hover:text-slate-900">{label}</span>
                </Link>
              </li>
            ))}
          </ol>
        </Card>
      </div>

      <h2 className="mt-10 mb-4 font-semibold text-slate-900">Workspaces</h2>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {[...MODULES, ...(user.role === "admin"
          ? [{ href: "/settings", icon: Settings, title: "Settings", text: "Integration keys for all clients (Claude, pricing APIs, monitoring)." },
             { href: "/audit", icon: ShieldCheck, title: "Audit log", text: "Logins, approvals, resumes, secret access and downloads." }]
          : [])].map((m) => (
          <Link key={m.href} href={m.href} className="group rounded-2xl border border-slate-200 bg-white p-5 transition hover:-translate-y-0.5 hover:border-brand-200 hover:shadow-lg hover:">
            <div className="flex items-center gap-3">
              <div className="grid size-9 place-items-center rounded-lg bg-slate-100 text-slate-900 transition group-hover:bg-slate-950 group-hover:text-white"><m.icon className="size-4" /></div>
              <span className="font-semibold text-slate-900">{m.title}</span>
              <ArrowRight className="ml-auto size-4 text-slate-300 transition group-hover:translate-x-0.5 group-hover:text-brand-500" />
            </div>
            <p className="mt-2 text-sm text-slate-600">{m.text}</p>
          </Link>
        ))}
      </div>
    </>
  );
}
