import { Badge, cx, type BadgeTone } from "@/components/ui";
import type { DeploymentStatus, Environment } from "@/lib/types";

/** The Launchpad mark: a rocket on its pad (same drawing as app/icon.svg, white on the tile). */
export function LogoMark({ className }: { className?: string }) {
  return (
    <span className={cx("grid size-8 shrink-0 place-items-center rounded-[0.6rem] bg-gradient-to-br from-brand-500 to-violet-600 shadow-lg shadow-brand-600/30", className)}>
      <svg viewBox="8 6 48 50" className="size-[78%]" aria-hidden="true">
        <path fill="#fff" d="M23.5 29 17.5 36v4l6-3zM40.5 29l6 7v4l-6-3z" />
        <path fill="#fff" fillRule="evenodd" d="M32 9c6.5 5.5 8.5 14 8.5 22v7h-17v-7c0-8 2-16.5 8.5-22Zm0 10.4a3.6 3.6 0 1 0 0 7.2 3.6 3.6 0 0 0 0-7.2Z" />
        <path fill="#fff" d="M28.5 40h7L32 45.5z" />
        <rect x="14" y="48.5" width="36" height="4.5" rx="2.25" fill="#fff" fillOpacity=".6" />
      </svg>
    </span>
  );
}

export function Logo({ dark = false, className }: { dark?: boolean; className?: string }) {
  return (
    <span className={cx("inline-flex items-center gap-2.5 font-semibold tracking-tight", className)} aria-label="Launchpad">
      <LogoMark />
      <span className={cx("text-lg", dark ? "text-white" : "text-slate-900")}>
        Launch<span className={dark ? "text-brand-300" : "text-brand-600"}>pad</span>
      </span>
    </span>
  );
}

const STATUS: Record<DeploymentStatus, { label: string; tone: BadgeTone }> = {
  draft: { label: "Draft", tone: "slate" },
  validated: { label: "Validated", tone: "sky" },
  preflight_passed: { label: "Preflight passed", tone: "brand" },
  planned: { label: "Planned", tone: "violet" },
  approved: { label: "Approved", tone: "violet" },
  running: { label: "Running", tone: "amber" },
  succeeded: { label: "Live", tone: "green" },
  failed: { label: "Failed", tone: "red" },
};

export function StatusBadge({ status }: { status: DeploymentStatus }) {
  const s = STATUS[status];
  return (
    <Badge tone={s.tone} dot>
      {s.label}
    </Badge>
  );
}

export function TierBadge({ tier }: { tier: number }) {
  return <Badge tone="brand">Tier {tier}</Badge>;
}

export function EnvBadge({ env }: { env: Environment }) {
  const tone: BadgeTone = env === "production" ? "red" : env === "staging" ? "amber" : "slate";
  return <Badge tone={tone}>{env}</Badge>;
}
