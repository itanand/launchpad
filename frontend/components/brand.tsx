import { Rocket } from "lucide-react";

import { Badge, cx, type BadgeTone } from "@/components/ui";
import type { DeploymentStatus, Environment } from "@/lib/types";

export function Logo({ dark = false, className }: { dark?: boolean; className?: string }) {
  return (
    <span className={cx("inline-flex items-center gap-2.5 font-semibold tracking-tight", className)}>
      <span className="grid size-8 place-items-center rounded-lg bg-gradient-to-br from-brand-500 to-violet-600 text-white shadow-lg shadow-brand-600/30">
        <Rocket className="size-4" />
      </span>
      <span className={dark ? "text-white" : "text-slate-900"}>
        Frappe <span className={dark ? "text-brand-300" : "text-brand-600"}>Launchpad</span>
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
