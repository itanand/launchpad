"use client";

import { Globe2, MapPin, Wrench } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { ScoreBadge } from "@/components/Security";
import { Badge, Button, cx, formatDate, type BadgeTone } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, auth, securityApi } from "@/lib/api";
import type { FindingSeverity, SignIn } from "@/lib/types";

/** Same thresholds as the Phase 19 scans (backend services/security.py grade). */
export function gradeOf(score: number | null | undefined): string | null {
  if (score == null) return null;
  return score >= 90 ? "A" : score >= 75 ? "B" : score >= 60 ? "C" : score >= 40 ? "D" : "F";
}

export function ShieldScore({ score, size = "md" }: { score: number | null | undefined; size?: "sm" | "md" | "lg" }) {
  return <ScoreBadge score={score ?? null} grade={gradeOf(score)} size={size} />;
}

const SEV_TONE: Record<string, BadgeTone> = { critical: "red", high: "amber", medium: "sky", low: "slate", info: "slate" };

export function SeverityBadge({ severity }: { severity: FindingSeverity | string }) {
  return <Badge tone={SEV_TONE[severity] ?? "slate"} dot={severity === "critical"}>{severity}</Badge>;
}

export function Counts({ s }: { s: { critical?: number; high?: number; medium?: number; low?: number; suppressed?: number } }) {
  const parts: [string, number | undefined, BadgeTone][] = [
    ["critical", s.critical, "red"], ["high", s.high, "amber"], ["medium", s.medium, "sky"], ["low", s.low, "slate"],
  ];
  const shown = parts.filter(([, n]) => n);
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      {shown.length === 0 ? <Badge tone="green">no findings</Badge> : shown.map(([k, n, t]) => <Badge key={k} tone={t}>{n} {k}</Badge>)}
      {!!s.suppressed && <Badge tone="slate">{s.suppressed} suppressed</Badge>}
    </span>
  );
}

const TABS: [string, string][] = [
  ["/shield", "Overview"],
  ["/shield/servers", "Servers & sites"],
  ["/shield/exposure", "Exposure"],
  ["/shield/code", "Code checks"],
  ["/shield/sign-ins", "Sign-ins"],
  ["/shield/lookup", "IP lookup"],
];

/** Shield's own navigation: every security page in one place (D30). */
export function ShieldTabs() {
  const pathname = usePathname();
  const active = (href: string) => (href === "/shield" ? pathname === href : pathname === href || pathname.startsWith(href + "/"));
  return (
    <div className="mb-6 flex flex-wrap gap-1 border-b border-slate-200">
      {TABS.map(([href, label]) => (
        <Link key={href} href={href}
          className={cx("-mb-px border-b-2 px-3.5 py-2 text-sm font-medium",
            active(href) ? "border-slate-950 text-slate-900" : "border-transparent text-slate-500 hover:text-slate-800")}>
          {label}
        </Link>
      ))}
      <Link href="/incidents" className="-mb-px border-b-2 border-transparent px-3.5 py-2 text-sm font-medium text-slate-500 hover:text-slate-800">
        Incidents
      </Link>
    </div>
  );
}

/** "Fix" for a finding with matching Phase 19 hardening tags: a check-mode plan, then the usual approval on the run page. */
export function FixButton({ deploymentId, tags, size = "sm" }: { deploymentId: string; tags: string[]; size?: "sm" | "md" }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function go() {
    setBusy(true);
    setError(null);
    try {
      const run = await securityApi.hardenPlan(deploymentId, tags);
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't plan the fix");
      setBusy(false);
    }
  }
  return (
    <span className="inline-flex flex-col items-end gap-1">
      <Button variant="secondary" size={size} onClick={go} loading={busy} title={`Plan the hardening fix: ${tags.join(", ")} (check mode, then approval)`}>
        <Wrench className="size-3.5" /> Fix
      </Button>
      {error && <span className="max-w-xs text-right text-xs text-red-600">{error}</span>}
    </span>
  );
}

function ago(iso: string) {
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400 * 2) return `${Math.round(s / 3600)} h ago`;
  return formatDate(iso);
}

/** Phase 20A corner badge: this session's public IP and place, the last sign-in, and a list of recent ones. */
export function SignInBadge() {
  const user = useUser();
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<SignIn[] | null>(null);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    auth.signIns(10).then((r) => setRows(r.sign_ins)).catch(() => setRows([]));
    const close = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  const prev = user.previous_sign_in;
  const where = user.session_place;
  return (
    <div className="relative" ref={ref}>
      <button onClick={() => setOpen((o) => !o)}
        className="hidden items-center gap-1.5 rounded-md border border-slate-200 px-2 py-1 text-xs text-slate-600 hover:bg-slate-50 md:inline-flex"
        title="Where you're signed in from. Click for your recent sign-ins.">
        <Globe2 className="size-3.5 text-slate-400" />
        <span>Signed in from <span className="font-mono text-slate-900">{user.session_ip ?? "unknown"}</span>{where ? ` · ${where}` : ""}</span>
        {prev && <span className="hidden text-slate-400 xl:inline">· last: {ago(prev.at)}{prev.ip ? ` from ${prev.ip}` : ""}</span>}
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-[26rem] rounded-xl border border-slate-200 bg-white p-4 text-sm shadow-xl">
          <div className="font-medium text-slate-900">Your recent sign-ins</div>
          <p className="mt-0.5 text-xs text-slate-500">
            Didn&apos;t recognise one? Sign out everywhere on <Link href="/account" className="underline" onClick={() => setOpen(false)}>Your account</Link> and change your password.
          </p>
          <ul className="mt-3 max-h-80 divide-y divide-slate-100 overflow-y-auto">
            {rows === null ? <li className="py-2 text-slate-400">Loading…</li> : rows.length === 0 ? <li className="py-2 text-slate-400">No sign-ins recorded.</li> : rows.map((r) => (
              <li key={r.id} className="flex items-start gap-2 py-2">
                <MapPin className={cx("mt-0.5 size-3.5 shrink-0", r.new_location ? "text-amber-500" : "text-slate-300")} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-mono text-xs">{r.ip ?? "unknown"}</span>
                    {r.place && <span className="text-xs text-slate-600">{r.place}</span>}
                    {r.current && <Badge tone="green">this session</Badge>}
                    {r.new_location && <Badge tone="amber">new location</Badge>}
                  </div>
                  <div className="text-xs text-slate-500">
                    {formatDate(r.at)} · {r.method === "google" ? "Google" : "password"}{r.mfa ? " + 2FA" : ""}{r.geo?.org ? ` · ${r.geo.org}` : ""}
                  </div>
                </div>
              </li>
            ))}
          </ul>
          <div className="mt-3 flex items-center justify-between text-[11px] text-slate-400">
            <span>IP geolocation by DB-IP (looked up on Launchpad)</span>
            <Link href="/shield/sign-ins" className="text-slate-600 hover:underline" onClick={() => setOpen(false)}>All sign-in activity</Link>
          </div>
        </div>
      )}
    </div>
  );
}
