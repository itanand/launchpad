import {
  Activity,
  ArrowRight,
  Cloud,
  Download,
  FolderKanban,
  HeartPulse,
  Server,
  Siren,
  Users,
  BadgeCheck,
  Building2,
  Calculator,
  CheckCircle2,
  ClipboardCheck,
  DatabaseBackup,
  DollarSign,
  Eye,
  Gauge,
  LayoutDashboard,
  Network,
  PlayCircle,
  Rocket,
  Settings,
  Sparkles,
  TrendingDown,
  FileCheck2,
  FileText,
  Fingerprint,
  GitBranch,
  KeyRound,
  ListChecks,
  Loader2,
  Radar,
  RefreshCcw,
  ScrollText,
  ShieldCheck,
  Terminal,
  UserCheck,
} from "lucide-react";
import type { Metadata } from "next";
import { cookies } from "next/headers";
import Link from "next/link";

import { Logo } from "@/components/brand";
import { Prerequisites, getPrereqs } from "@/components/Prerequisites";
import { TIER_INFO, TierDiagram } from "@/components/TierDiagram";
import { SESSION_COOKIE } from "@/lib/api";

export const metadata: Metadata = { title: "Launchpad · 8848 Digital" };

const FLOW = [
  { icon: ListChecks, title: "Validate", text: "Inventory and secrets are checked against the tier's rules and minimum resources." },
  { icon: Radar, title: "Preflight", text: "SSH, OS, sudo, CPU, RAM, disk, ports and DNS checked on every server." },
  { icon: GitBranch, title: "Plan", text: "A dry run (ansible --check --diff) shows exactly what will change." },
  { icon: UserCheck, title: "Approve", text: "A named person approves. The user and timestamp are recorded." },
  { icon: Terminal, title: "Execute", text: "Tested, idempotent Ansible roles run, with live logs and secrets masked." },
  { icon: ClipboardCheck, title: "Verify", text: "HTTPS, login, workers, scheduler, socketio, DB and Redis are all checked." },
  { icon: FileText, title: "Hand over", text: "A report for the client, with credentials referenced, never printed." },
];

const STAGES = [
  {
    icon: Calculator,
    stage: "Plan",
    title: "Size it and price it",
    features: [
      { icon: Calculator, title: "Sizing intake", text: "Users, concurrency, modules, integrations, job load and data growth become a recommended tier and vCPU/RAM/disk for every server, with the reasons." },
      { icon: Sparkles, title: "Claude-assisted intake", text: "Paste the client's notes or emails. Claude drafts the intake and lists what's missing and what it assumed. An engineer reviews before anything is saved." },
      { icon: DollarSign, title: "Multi-cloud cost comparison", text: "Monthly cost of each tier on AWS, Azure, Google Cloud, DigitalOcean and Hetzner, live from their pricing APIs. Export CSV or a client-ready estimate." },
    ],
  },
  {
    icon: Cloud,
    stage: "Build",
    title: "Create the servers in the client's cloud",
    features: [
      { icon: Cloud, title: "Infrastructure as code", text: "Terraform builds the network, firewall, VMs, disks, static IPs and DNS on AWS, Azure or Google Cloud, sized from the intake and the price catalog." },
      { icon: UserCheck, title: "Plan, approve, apply", text: "A saved terraform plan, a recorded approval, then exactly that plan is applied, with live masked logs. Destroy and replace need an admin." },
      { icon: Download, title: "The client owns it", text: "State and credentials stay in the client's own account. Download the Terraform project and run it without Launchpad. The new IPs flow straight into a deployment." },
    ],
  },
  {
    icon: Rocket,
    stage: "Deploy",
    title: "Install it, with approval",
    features: [
      { icon: Building2, title: "Deployment wizard", text: "Site, Frappe version, apps (ERPNext, HR, custom repos), SSL and backups. Pre-filled from the sizing recommendation or a Terraform stack, or upload YAML/CSV." },
      { icon: Radar, title: "Per-client SSH keys + preflight", text: "Launchpad generates the key; preflight checks SSH, OS, sudo, resources, ports, private network and DNS on every server." },
      { icon: Network, title: "Tiers 1, 2 and 3", text: "Single server, app + database, or web / app / database. Multiple app servers share files over NFS, with sticky socket.io sessions." },
      { icon: BadgeCheck, title: "Post-install verification", text: "HTTPS, Administrator login, workers, scheduler, socket.io, database, Redis, backups and monitoring checked after every install, with one-click repair for bench processes." },
      { icon: RefreshCcw, title: "Resume from the failed step", text: "A failed run stops at the step that broke, shows the log excerpt and a suggested fix, and resumes from there after approval." },
      { icon: FileText, title: "Handover reports", text: "Servers, versions, verification, backups, monitoring and operations commands, as Markdown or PDF. Credentials are referenced, never printed." },
    ],
  },
  {
    icon: HeartPulse,
    stage: "Monitor",
    title: "Know before the client does",
    features: [
      { icon: HeartPulse, title: "Server monitoring agent", text: "A lightweight agent reports CPU, memory, disk, network, MariaDB, Redis, Nginx and Supervisor over outbound HTTPS, with revocable per-server tokens." },
      { icon: Activity, title: "Frappe-aware health", text: "Sites, apps and versions, workers and queue backlogs, scheduler health, failed and long-running jobs, and application errors, per bench." },
      { icon: DatabaseBackup, title: "Backup intelligence", text: "Database and file backups: age, size, integrity, the offsite copy in S3, and controlled restore tests." },
      { icon: Siren, title: "Alerts and incidents", text: "Thresholds per client, deduplicated alerts, an incident timeline with evidence, acknowledgement and notes, and email and Slack notifications." },
      { icon: Eye, title: "Existing client setups", text: "Watch sites Launchpad didn't build: a read-only scan finds benches, sites, versions and ports, then only the monitoring agent is installed." },
      { icon: LayoutDashboard, title: "One dashboard", text: "Infrastructure overview, server and site health, backups, workers and the scheduler, with historical charts against each client's thresholds." },
    ],
  },
  {
    icon: TrendingDown,
    stage: "Optimize",
    title: "Pay for what's used",
    features: [
      { icon: Activity, title: "Usage from the servers", text: "CPU, memory, disk and network averages and p95 from each server's own history, read over SSH." },
      { icon: Gauge, title: "Right-sizing", text: "Oversized, idle and undersized servers flagged, with a smaller spec that keeps headroom, and never below production minimums." },
      { icon: TrendingDown, title: "Savings report", text: "Saving on the same provider and on the cheapest one, per server and per client, with the measurements behind every number." },
    ],
  },
];

const DASHBOARDS = [
  { icon: LayoutDashboard, title: "Dashboard", text: "What needs you: approvals, installs to resume, failing sites, open incidents, recent runs." },
  { icon: Building2, title: "Clients", text: "Each client's SSH key, projects and stages, deployments and its own integration keys." },
  { icon: Calculator, title: "Sizing", text: "Intakes with the recommended tier and sizes for all three tiers, ready to become a deployment." },
  { icon: DollarSign, title: "Cloud costs", text: "Provider × tier cost matrix, cheapest option marked, line items per server, exports." },
  { icon: Cloud, title: "Infrastructure", text: "Cloud accounts and Terraform stacks: plan, approve, apply, destroy, download." },
  { icon: Rocket, title: "Deployments", text: "Servers, tier diagram, preflight, plan and install, verification and report for each site." },
  { icon: Eye, title: "Existing setups", text: "Client sites Launchpad didn't build: scan, then a monitor-only agent install." },
  { icon: PlayCircle, title: "Runs", text: "Live logs with progress, plans with diffs, the approval gate, resume and full log downloads." },
  { icon: HeartPulse, title: "Monitoring", text: "Servers, sites, backups, workers and scheduler, with history charts and agent management." },
  { icon: Siren, title: "Incidents", text: "Open, acknowledged and resolved incidents, with timeline, evidence and notifications sent." },
  { icon: FileText, title: "Reports", text: "Handover report per installed site, with verification status, as Markdown or PDF." },
  { icon: TrendingDown, title: "Optimization", text: "Measured usage vs. what each server costs, flags, right-sized specs and savings." },
  { icon: Users, title: "Users", text: "Admins: add engineers and admins, change roles, reset passwords, disable accounts." },
  { icon: Settings, title: "Settings", text: "Admins: Claude, pricing, monitoring and alert channels for all clients; clients can override." },
  { icon: ScrollText, title: "Audit log", text: "Admins: every login, approval, resume, secret access, rule change and download." },
];

const SECURITY = [
  { icon: KeyRound, title: "Keys are never uploaded", text: "Launchpad generates an ed25519 key per client. You only ever copy the public half." },
  { icon: Fingerprint, title: "Secrets encrypted at rest", text: "Database, admin and S3 secrets are encrypted, never returned to the browser and masked in every log line." },
  { icon: ShieldCheck, title: "Approval gate", text: "Nothing runs on a server without a recorded approval. Only admins can approve production." },
  { icon: ScrollText, title: "Full audit trail", text: "Logins, runs, approvals and every secret access are logged." },
  { icon: RefreshCcw, title: "Idempotent by design", text: "Running twice is safe. A failed run resumes from the step that broke." },
  { icon: FileCheck2, title: "No ad-hoc commands", text: "Only tested Ansible roles, with dependency versions pinned per Frappe version." },
  { icon: KeyRound, title: "Per-client integration keys", text: "Claude, cloud pricing and monitoring keys per client or for all clients. Encrypted, write-only, every use audited." },
  { icon: Eye, title: "Read-only where it can be", text: "Preflight, scans, verification and usage collection only read. Anything that changes a server needs approval." },
  { icon: Server, title: "Agents report out, never in", text: "Monitoring agents send over outbound HTTPS with a per-server token you can rotate or revoke. No port is opened on the server." },
  { icon: Cloud, title: "Your cloud, your state", text: "Terraform state and credentials live in the client's own account. The credential is scoped, encrypted and only passed to Terraform." },
  { icon: FolderKanban, title: "Production is protected", text: "Projects have Production, UAT, Staging and Development stages. Anything on production needs an admin's approval." },
  { icon: Users, title: "Roles for the team", text: "Admins and engineers, every action tied to a named person. Disabling a user signs them out at once." },
];

function RunPreview() {
  const steps = [
    { label: "Validate inventory", done: true },
    { label: "Preflight · 3 servers", done: true },
    { label: "Plan · 42 changes", done: true },
    { label: "Approved by Anand · 10:42", done: true },
    { label: "Execute · bench, nginx, ssl", running: true },
    { label: "Verify site" },
    { label: "Handover report" },
  ];
  return (
    <div className="relative animate-float">
      <div className="absolute -inset-4 rounded-3xl bg-gradient-to-tr from-brand-600/30 via-violet-500/20 to-sky-400/20 blur-2xl" />
      <div className="relative overflow-hidden rounded-2xl border border-white/10 bg-slate-900/80 shadow-2xl backdrop-blur">
        <div className="flex items-center gap-2 border-b border-white/10 px-4 py-3">
          <span className="size-2.5 rounded-full bg-red-400/80" />
          <span className="size-2.5 rounded-full bg-amber-400/80" />
          <span className="size-2.5 rounded-full bg-emerald-400/80" />
          <span className="ml-3 font-mono text-xs text-slate-400">erp.acme.example · tier 3</span>
        </div>
        <div className="space-y-2.5 p-5">
          {steps.map((s) => (
            <div key={s.label} className="flex items-center gap-3 text-sm">
              {s.done ? (
                <CheckCircle2 className="size-4 text-emerald-400" />
              ) : s.running ? (
                <Loader2 className="size-4 animate-spin text-brand-300" />
              ) : (
                <span className="size-4 rounded-full border border-slate-600" />
              )}
              <span className={s.done ? "text-slate-200" : s.running ? "text-white" : "text-slate-500"}>{s.label}</span>
            </div>
          ))}
        </div>
        <div className="border-t border-white/10 bg-black/30 px-5 py-3 font-mono text-[11px] leading-relaxed text-slate-400">
          <div>
            <span className="text-emerald-400">ok:</span> [acme-app-01] frappe_site : create site
          </div>
          <div>
            <span className="text-sky-400">changed:</span> [acme-web-01] nginx_ssl : issue certificate
          </div>
          <div>
            <span className="text-slate-500">db_root_password=</span>
            <span className="text-amber-300">********</span>
          </div>
        </div>
      </div>
    </div>
  );
}

function MonitorPreview() {
  const servers: [string, string, number, number][] = [
    ["acme-web-01", "Tier 3 · web", 22, 41],
    ["acme-app-01", "Tier 3 · app", 68, 74],
    ["acme-db-01", "Tier 3 · db", 35, 62],
  ];
  const bar = (v: number) => (v >= 65 ? "bg-amber-400" : "bg-emerald-400");
  return (
    <div className="relative">
      <div className="absolute -inset-4 rounded-3xl bg-gradient-to-tr from-brand-200/60 via-violet-200/40 to-sky-200/40 blur-2xl" />
      <div className="relative space-y-4">
        <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xl">
          <div className="flex items-center justify-between border-b border-slate-100 px-5 py-3">
            <span className="text-sm font-semibold text-slate-900">Acme Pvt Ltd · Production</span>
            <span className="inline-flex items-center gap-1.5 text-xs text-emerald-700"><span className="size-1.5 rounded-full bg-emerald-500" /> 3 online</span>
          </div>
          <div className="divide-y divide-slate-100">
            {servers.map(([name, role, cpu, mem]) => (
              <div key={name} className="grid grid-cols-[1fr_6rem_6rem] items-center gap-4 px-5 py-3 text-sm">
                <div>
                  <div className="flex items-center gap-2 font-mono text-slate-900">
                    <Server className="size-3.5 text-slate-400" /> {name}
                  </div>
                  <div className="text-xs text-slate-500">{role}</div>
                </div>
                {[["CPU", cpu], ["Mem", mem]].map(([l, v]) => (
                  <div key={String(l)}>
                    <div className="flex justify-between text-[11px] text-slate-500"><span>{l}</span><span className="tabular-nums">{v}%</span></div>
                    <div className="mt-1 h-1.5 rounded-full bg-slate-100"><div className={`h-1.5 rounded-full ${bar(Number(v))}`} style={{ width: `${v}%` }} /></div>
                  </div>
                ))}
              </div>
            ))}
          </div>
          <div className="grid grid-cols-3 border-t border-slate-100 bg-slate-50/60 text-center text-xs">
            {[["Site", "Healthy", "text-emerald-700"], ["Last backup", "3 h · in S3", "text-emerald-700"], ["Queue", "142 waiting", "text-amber-700"]].map(([l, v, c]) => (
              <div key={l} className="px-3 py-2.5">
                <div className="text-slate-500">{l}</div>
                <div className={`font-medium ${c}`}>{v}</div>
              </div>
            ))}
          </div>
        </div>
        <div className="rounded-2xl border border-amber-200 bg-white p-5 shadow-lg">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
            <Siren className="size-4 text-amber-600" /> Queue backlog on acme-app-01
            <span className="ml-auto rounded-full bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-700 ring-1 ring-amber-200">Warning</span>
          </div>
          <ol className="mt-3 space-y-1.5 border-l border-slate-200 pl-4 text-xs text-slate-600">
            <li><span className="font-mono text-slate-400">10:41</span> Opened: long queue 142 jobs (threshold 100)</li>
            <li><span className="font-mono text-slate-400">10:41</span> Sent to Slack #ops-alerts and by email</li>
            <li><span className="font-mono text-slate-400">10:46</span> Acknowledged by Priya: &ldquo;Month-end import running&rdquo;</li>
          </ol>
          <p className="mt-3 text-[11px] text-slate-400">Illustration with sample data.</p>
        </div>
      </div>
    </div>
  );
}

export default async function LandingPage() {
  const signedIn = (await cookies()).has(SESSION_COOKIE);
  const prereqs = await getPrereqs();
  const cta = signedIn ? { href: "/dashboard", label: "Open dashboard" } : { href: "/login", label: "Sign in" };

  return (
    <div className="bg-white">
      {/* Hero */}
      <div className="relative isolate overflow-hidden bg-slate-950">
        <div className="bg-grid absolute inset-0 -z-10 [mask-image:radial-gradient(ellipse_at_top,black,transparent_70%)]" />
        <div className="absolute -top-40 left-1/2 -z-10 h-[36rem] w-[60rem] -translate-x-1/2 rounded-full bg-brand-600/25 blur-3xl" />
        <div className="absolute top-60 -right-40 -z-10 h-80 w-80 rounded-full bg-violet-600/20 blur-3xl" />

        <header className="mx-auto flex max-w-7xl items-center justify-between px-6 py-5">
          <Logo dark />
          <nav className="hidden items-center gap-8 text-sm text-slate-300 md:flex">
            <a href="#features" className="hover:text-white">Features</a>
            <a href="#how" className="hover:text-white">How it works</a>
            <a href="#tiers" className="hover:text-white">Tiers</a>
            <a href="#monitoring" className="hover:text-white">Monitoring</a>
            <a href="#dashboards" className="hover:text-white">Dashboards</a>
            <a href="#prerequisites" className="hover:text-white">Prerequisites</a>
            <a href="#security" className="hover:text-white">Security</a>
          </nav>
          <Link href={cta.href} className="rounded-lg bg-white/10 px-4 py-2 text-sm font-medium text-white ring-1 ring-white/20 backdrop-blur transition hover:bg-white/20">
            {cta.label}
          </Link>
        </header>

        <section className="mx-auto grid max-w-7xl items-center gap-16 px-6 pt-16 pb-24 lg:grid-cols-2 lg:pt-24 lg:pb-32">
          <div className="animate-fade-in">
            <div className="mb-6 inline-flex items-center gap-2 rounded-full bg-white/5 px-3 py-1 text-xs font-medium text-brand-200 ring-1 ring-white/10">
              <span className="size-1.5 rounded-full bg-emerald-400" /> Internal platform · 8848 Digital LLP
            </div>
            <h1 className="text-4xl font-semibold tracking-tight text-white sm:text-6xl">
              Frappe infrastructure,{" "}
              <span className="bg-gradient-to-r from-brand-300 via-violet-300 to-sky-300 bg-clip-text text-transparent">set up right</span>{" "}
              every time.
            </h1>
            <p className="mt-6 max-w-xl text-lg leading-relaxed text-slate-300">
              From the first client conversation to a monitored, right-sized production site. Launchpad sizes the
              servers, prices them across five clouds, builds them in the client&apos;s own cloud, installs a verified
              Frappe/ERPNext site behind an approval gate, and then keeps watching: health, backups, alerts and costs.
            </p>
            <div className="mt-10 flex flex-wrap items-center gap-4">
              <Link
                href={cta.href}
                className="group inline-flex items-center gap-2 rounded-lg bg-brand-500 px-6 py-3 font-medium text-white shadow-lg shadow-brand-600/40 transition hover:bg-brand-400"
              >
                {signedIn ? "Open dashboard" : "Get started"}
                <ArrowRight className="size-4 transition-transform group-hover:translate-x-0.5" />
              </Link>
              <a href="#how" className="px-2 py-3 text-sm font-medium text-slate-300 hover:text-white">
                See how it works →
              </a>
            </div>
            <dl className="mt-14 grid max-w-xl grid-cols-2 gap-6 border-t border-white/10 pt-8 sm:grid-cols-4">
              {[
                ["3", "deployment tiers"],
                ["5", "clouds priced"],
                ["3", "clouds built"],
                ["0", "ad-hoc commands"],
              ].map(([n, l]) => (
                <div key={l}>
                  <dt className="text-3xl font-semibold text-white">{n}</dt>
                  <dd className="mt-1 text-sm text-slate-400">{l}</dd>
                </div>
              ))}
            </dl>
          </div>
          <RunPreview />
        </section>
      </div>

      {/* Features */}
      <section id="features" className="mx-auto max-w-7xl scroll-mt-10 px-6 pt-24">
        <div className="max-w-2xl">
          <p className="text-sm font-semibold text-brand-600">Features</p>
          <h2 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">The whole life of a client&apos;s servers</h2>
          <p className="mt-4 text-lg text-slate-600">
            Plan, build, deploy, monitor and optimize in one place, with the same controls at every stage.
          </p>
        </div>
        <div className="mt-10 flex flex-wrap items-center gap-2 text-sm">
          {STAGES.map((st, i) => (
            <span key={st.stage} className="flex items-center gap-2">
              <span className="inline-flex items-center gap-2 rounded-full bg-slate-900 px-3 py-1.5 font-medium text-white">
                <st.icon className="size-4 text-brand-300" /> {st.stage}
              </span>
              {i < STAGES.length - 1 && <ArrowRight className="size-4 text-slate-300" />}
            </span>
          ))}
        </div>
        <div className="mt-10 space-y-12">
          {STAGES.map((st) => (
            <div key={st.stage} className="grid gap-6 lg:grid-cols-[14rem_1fr]">
              <div>
                <div className="text-xs font-semibold tracking-wide text-brand-600 uppercase">{st.stage}</div>
                <h3 className="mt-1 text-xl font-semibold text-slate-900">{st.title}</h3>
              </div>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {st.features.map((f) => (
                  <div key={f.title} className="group rounded-2xl border border-slate-200 bg-white p-5 transition hover:-translate-y-0.5 hover:border-brand-200 hover:shadow-lg hover:shadow-brand-100">
                    <div className="grid size-10 place-items-center rounded-xl bg-brand-50 text-brand-600 transition group-hover:bg-brand-600 group-hover:text-white">
                      <f.icon className="size-5" />
                    </div>
                    <h4 className="mt-4 font-semibold text-slate-900">{f.title}</h4>
                    <p className="mt-1.5 text-sm leading-relaxed text-slate-600">{f.text}</p>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* Flow */}
      <section id="how" className="mx-auto max-w-7xl scroll-mt-10 px-6 py-24">
        <div className="max-w-2xl">
          <p className="text-sm font-semibold text-brand-600">How it works</p>
          <h2 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">Seven steps, always in this order</h2>
          <p className="mt-4 text-lg text-slate-600">
            Nothing is skipped and nothing runs early. If a step fails, Launchpad stops, shows the failing step with its
            log, suggests a fix and resumes from there.
          </p>
        </div>
        <ol className="mt-14 grid gap-4 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-7">
          {FLOW.map((s, i) => (
            <li key={s.title} className="group relative rounded-2xl border border-slate-200 bg-white p-5 transition hover:-translate-y-0.5 hover:border-brand-200 hover:shadow-lg hover:shadow-brand-100">
              <div className="flex items-center justify-between">
                <div className="grid size-10 place-items-center rounded-xl bg-brand-50 text-brand-600 transition group-hover:bg-brand-600 group-hover:text-white">
                  <s.icon className="size-5" />
                </div>
                <span className="font-mono text-xs text-slate-400">0{i + 1}</span>
              </div>
              <h3 className="mt-4 font-semibold text-slate-900">{s.title}</h3>
              <p className="mt-1.5 text-sm leading-relaxed text-slate-600">{s.text}</p>
            </li>
          ))}
        </ol>
      </section>

      {/* Tiers */}
      <section id="tiers" className="scroll-mt-10 border-y border-slate-200 bg-slate-50">
        <div className="mx-auto max-w-7xl px-6 py-24">
          <div className="max-w-2xl">
            <p className="text-sm font-semibold text-brand-600">Deployment tiers</p>
            <h2 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">Pick the shape that fits the client</h2>
            <p className="mt-4 text-lg text-slate-600">
              Each tier has its own playbook. Launchpad rejects a server list that doesn&apos;t match the tier&apos;s
              roles or minimum resources, and tells you exactly why.
            </p>
          </div>
          <div className="mt-14 grid gap-6 lg:grid-cols-3">
            {([1, 2, 3] as const).map((t) => {
              const info = TIER_INFO[t];
              return (
                <div key={t} className="flex flex-col rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
                  <div className="flex items-center justify-between">
                    <span className="rounded-full bg-brand-50 px-2.5 py-0.5 text-xs font-semibold text-brand-700">Tier {t}</span>
                    <span className="text-xs text-slate-500">{info.servers}</span>
                  </div>
                  <h3 className="mt-4 text-lg font-semibold text-slate-900">{info.name}</h3>
                  <p className="text-sm text-slate-600">{info.tagline}</p>
                  <div className="my-6 overflow-x-auto rounded-xl bg-slate-50 py-6 ring-1 ring-slate-100">
                    <TierDiagram tier={t} compact />
                  </div>
                  <p className="mt-auto text-sm text-slate-600">
                    <span className="font-medium text-slate-900">Best for:</span> {info.bestFor}
                  </p>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* Monitoring */}
      <section id="monitoring" className="mx-auto max-w-7xl scroll-mt-10 px-6 py-24">
        <div className="grid items-center gap-14 lg:grid-cols-2">
          <div>
            <p className="text-sm font-semibold text-brand-600">Monitoring and incidents</p>
            <h2 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">Every client site, on one screen</h2>
            <p className="mt-4 text-lg text-slate-600">
              After go-live, Launchpad keeps watching: the servers, the Frappe benches on them, and the backups that
              protect them. When something drifts, an incident opens with its evidence, and the right people hear about it.
            </p>
            <ul className="mt-8 space-y-3 text-slate-700">
              {[
                "Server metrics and services, every minute",
                "Workers, queues, scheduler and errors, per site",
                "Backup age, integrity and offsite copy",
                "Deduplicated alerts by email and Slack",
                "Also for sites Launchpad didn't build",
              ].map((t) => (
                <li key={t} className="flex items-center gap-3">
                  <CheckCircle2 className="size-5 text-brand-600" /> {t}
                </li>
              ))}
            </ul>
          </div>
          <MonitorPreview />
        </div>
      </section>

      {/* Internal dashboards */}
      <section id="dashboards" className="relative isolate scroll-mt-10 overflow-hidden bg-slate-950">
        <div className="bg-grid absolute inset-0 -z-10 opacity-40 [mask-image:radial-gradient(ellipse_at_center,black,transparent_75%)]" />
        <div className="mx-auto max-w-7xl px-6 py-24">
          <div className="max-w-2xl">
            <p className="text-sm font-semibold text-brand-300">Internal dashboards</p>
            <h2 className="mt-2 text-3xl font-semibold tracking-tight text-white sm:text-4xl">One workspace for every part of the job</h2>
            <p className="mt-4 text-lg text-slate-300">
              Signed-in engineers get a workspace for each stage. Admins also get settings and the audit log.
            </p>
          </div>
          <div className="mt-14 grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
            {DASHBOARDS.map((d) => (
              <div key={d.title} className="rounded-2xl border border-white/10 bg-white/5 p-5 backdrop-blur transition hover:border-brand-400/40 hover:bg-white/10">
                <div className="grid size-9 place-items-center rounded-lg bg-brand-500/20 text-brand-200">
                  <d.icon className="size-4" />
                </div>
                <h3 className="mt-4 font-semibold text-white">{d.title}</h3>
                <p className="mt-1.5 text-sm leading-relaxed text-slate-400">{d.text}</p>
              </div>
            ))}
          </div>
          <div className="mt-12 grid gap-6 lg:grid-cols-3">
            <div className="rounded-2xl border border-white/10 bg-slate-900/80 p-5">
              <div className="text-xs font-semibold tracking-wide text-slate-400 uppercase">Cloud costs · Tier 2</div>
              {[["Hetzner", 62, true], ["DigitalOcean", 136, false], ["Azure", 214, false], ["AWS", 248, false], ["Google Cloud", 231, false]].map(([n, v, best]) => (
                <div key={String(n)} className="mt-3 flex items-center gap-3 text-sm">
                  <span className="w-28 text-slate-300">{n}</span>
                  <div className="h-2 flex-1 rounded-full bg-white/5"><div className={best ? "h-2 rounded-full bg-emerald-400" : "h-2 rounded-full bg-brand-400/70"} style={{ width: `${(Number(v) / 260) * 100}%` }} /></div>
                  <span className="w-12 text-right font-mono text-xs text-slate-400">${String(v)}</span>
                </div>
              ))}
              <p className="mt-4 text-[11px] text-slate-500">Illustration. Real figures come from the providers&apos; APIs.</p>
            </div>
            <div className="rounded-2xl border border-white/10 bg-slate-900/80 p-5">
              <div className="text-xs font-semibold tracking-wide text-slate-400 uppercase">Verification · erp.acme.example</div>
              <ul className="mt-3 space-y-2 text-sm">
                {["Site loads (HTTPS)", "SSL certificate · 87 days", "Administrator login", "Workers, scheduler, socket.io", "Database and Redis", "Backup uploaded to S3"].map((c) => (
                  <li key={c} className="flex items-center gap-2 text-slate-300"><CheckCircle2 className="size-4 text-emerald-400" /> {c}</li>
                ))}
              </ul>
            </div>
            <div className="rounded-2xl border border-white/10 bg-slate-900/80 p-5">
              <div className="text-xs font-semibold tracking-wide text-slate-400 uppercase">Optimization · acme-app-01</div>
              <div className="mt-3 grid grid-cols-2 gap-3 text-sm">
                <div><div className="text-xs text-slate-500">CPU p95</div><div className="text-xl font-semibold text-white">18%</div></div>
                <div><div className="text-xs text-slate-500">Memory p95</div><div className="text-xl font-semibold text-white">31%</div></div>
                <div><div className="text-xs text-slate-500">Now</div><div className="text-slate-300">8 vCPU · 32 GB</div></div>
                <div><div className="text-xs text-slate-500">Recommended</div><div className="text-emerald-300">4 vCPU · 16 GB</div></div>
              </div>
              <div className="mt-4 flex items-center gap-2 rounded-lg bg-emerald-400/10 px-3 py-2 text-sm text-emerald-300">
                <TrendingDown className="size-4" /> Saves $142/month on the same provider
              </div>
            </div>
          </div>
        </div>
      </section>

      <Prerequisites versions={prereqs} />

      {/* Security */}
      <section id="security" className="mx-auto max-w-7xl scroll-mt-10 px-6 py-24">
        <div className="max-w-2xl">
          <p className="text-sm font-semibold text-brand-600">Security first</p>
          <h2 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">Built to be trusted with client servers</h2>
        </div>
        <div className="mt-14 grid gap-x-10 gap-y-12 sm:grid-cols-2 lg:grid-cols-4">
          {SECURITY.map((f) => (
            <div key={f.title} className="flex gap-4">
              <div className="grid size-11 shrink-0 place-items-center rounded-xl bg-slate-900 text-white">
                <f.icon className="size-5" />
              </div>
              <div>
                <h3 className="font-semibold text-slate-900">{f.title}</h3>
                <p className="mt-1 text-sm leading-relaxed text-slate-600">{f.text}</p>
              </div>
            </div>
          ))}
        </div>
      </section>

      {/* CTA */}
      <section className="px-6 pb-24">
        <div className="relative mx-auto max-w-7xl overflow-hidden rounded-3xl bg-gradient-to-br from-brand-600 via-brand-700 to-violet-800 px-8 py-16 text-center shadow-xl sm:px-16">
          <div className="bg-grid absolute inset-0 opacity-30" />
          <h2 className="relative text-3xl font-semibold tracking-tight text-white">Ready for the next implementation?</h2>
          <p className="relative mx-auto mt-3 max-w-xl text-brand-100">
            Size it, build it, deploy it, monitor it, and keep it right-sized, safely.
          </p>
          <Link href={cta.href} className="relative mt-8 inline-flex items-center gap-2 rounded-lg bg-white px-6 py-3 font-medium text-brand-700 shadow-lg transition hover:bg-brand-50">
            {signedIn ? "Open dashboard" : "Sign in to Launchpad"} <ArrowRight className="size-4" />
          </Link>
        </div>
      </section>

      <footer className="border-t border-slate-200">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-6 py-8 text-sm text-slate-500">
          <Logo className="text-sm" />
          <span>© {new Date().getFullYear()} 8848 Digital LLP · Internal use only</span>
        </div>
      </footer>
    </div>
  );
}
