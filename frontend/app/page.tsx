import {
  ArrowRight,
  CheckCircle2,
  ClipboardCheck,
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

export const metadata: Metadata = { title: "Frappe Launchpad · 8848 Digital" };

const FLOW = [
  { icon: ListChecks, title: "Validate", text: "Inventory and secrets are checked against the tier's rules and minimum resources." },
  { icon: Radar, title: "Preflight", text: "SSH, OS, sudo, CPU, RAM, disk, ports and DNS checked on every server." },
  { icon: GitBranch, title: "Plan", text: "A dry run (ansible --check --diff) shows exactly what will change." },
  { icon: UserCheck, title: "Approve", text: "A named person approves. The user and timestamp are recorded." },
  { icon: Terminal, title: "Execute", text: "Tested, idempotent Ansible roles run, with live logs and secrets masked." },
  { icon: ClipboardCheck, title: "Verify", text: "HTTPS, login, workers, scheduler, socketio, DB and Redis are all checked." },
  { icon: FileText, title: "Hand over", text: "A report for the client, with credentials referenced, never printed." },
];

const SECURITY = [
  { icon: KeyRound, title: "Keys are never uploaded", text: "Launchpad generates an ed25519 key per client. You only ever copy the public half." },
  { icon: Fingerprint, title: "Secrets encrypted at rest", text: "Database, admin and S3 secrets are encrypted, never returned to the browser and masked in every log line." },
  { icon: ShieldCheck, title: "Approval gate", text: "Nothing runs on a server without a recorded approval. Only admins can approve production." },
  { icon: ScrollText, title: "Full audit trail", text: "Logins, runs, approvals and every secret access are logged." },
  { icon: RefreshCcw, title: "Idempotent by design", text: "Running twice is safe. A failed run resumes from the step that broke." },
  { icon: FileCheck2, title: "No ad-hoc commands", text: "Only tested Ansible roles, with dependency versions pinned per Frappe version." },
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
            <a href="#how" className="hover:text-white">How it works</a>
            <a href="#tiers" className="hover:text-white">Tiers</a>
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
              Frappe servers,{" "}
              <span className="bg-gradient-to-r from-brand-300 via-violet-300 to-sky-300 bg-clip-text text-transparent">set up right</span>{" "}
              every time.
            </h1>
            <p className="mt-6 max-w-xl text-lg leading-relaxed text-slate-300">
              Launchpad turns a server list into a verified, production-ready Frappe/ERPNext site. Every inventory is
              validated, every server preflighted, every change reviewed and approved, and every deployment ends with a
              handover report.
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
            <dl className="mt-14 grid max-w-lg grid-cols-3 gap-6 border-t border-white/10 pt-8">
              {[
                ["3", "deployment tiers"],
                ["7", "controlled steps"],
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

      <Prerequisites versions={prereqs} />

      {/* Security */}
      <section id="security" className="mx-auto max-w-7xl scroll-mt-10 px-6 py-24">
        <div className="max-w-2xl">
          <p className="text-sm font-semibold text-brand-600">Security first</p>
          <h2 className="mt-2 text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">Built to be trusted with client servers</h2>
        </div>
        <div className="mt-14 grid gap-x-10 gap-y-12 sm:grid-cols-2 lg:grid-cols-3">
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
            Create the client, describe the servers and let Launchpad do the rest, safely.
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
