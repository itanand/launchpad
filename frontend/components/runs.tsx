"use client";

import { Check, CheckCircle2, CircleDashed, Copy, Loader2, MinusCircle, TriangleAlert, XCircle } from "lucide-react";
import { useState } from "react";

import { Badge, cx, type BadgeTone } from "@/components/ui";
import type { CheckStatus, RunStatus } from "@/lib/types";

const RUN_STATUS: Record<RunStatus, { label: string; tone: BadgeTone }> = {
  pending: { label: "Queued", tone: "slate" },
  awaiting_approval: { label: "Awaiting approval", tone: "violet" },
  approved: { label: "Approved", tone: "violet" },
  running: { label: "Running", tone: "amber" },
  succeeded: { label: "Succeeded", tone: "green" },
  failed: { label: "Failed", tone: "red" },
  cancelled: { label: "Cancelled", tone: "slate" },
};

export function RunStatusBadge({ status }: { status: RunStatus }) {
  const s = RUN_STATUS[status];
  return (
    <Badge tone={s.tone} dot={status !== "running" && status !== "pending"}>
      {(status === "running" || status === "pending") && <Loader2 className="size-3 animate-spin" />}
      {s.label}
    </Badge>
  );
}

export const isActive = (s: RunStatus) => s === "pending" || s === "running";

const CHECK_STYLE: Record<CheckStatus, { icon: React.ComponentType<{ className?: string }>; cls: string; label: string }> = {
  pass: { icon: CheckCircle2, cls: "text-emerald-600", label: "Pass" },
  fail: { icon: XCircle, cls: "text-red-600", label: "Fail" },
  warn: { icon: TriangleAlert, cls: "text-amber-500", label: "Warning" },
  skip: { icon: MinusCircle, cls: "text-slate-300", label: "Skipped" },
};

export function CheckIcon({ status, className }: { status: CheckStatus | "pending"; className?: string }) {
  if (status === "pending") return <CircleDashed className={cx("size-5 text-slate-300", className)} />;
  const { icon: Icon, cls, label } = CHECK_STYLE[status];
  return <Icon className={cx("size-5", cls, className)} aria-label={label} />;
}

export function CopyButton({ text, label = "Copy", className }: { text: string; label?: string; className?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1800);
      }}
      className={cx(
        "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition",
        copied ? "bg-emerald-500/15 text-emerald-300" : "bg-white/10 text-slate-200 hover:bg-white/20",
        className,
      )}
    >
      {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
      {copied ? "Copied" : label}
    </button>
  );
}

export function CodeBlock({ code, copy = true, className }: { code: string; copy?: boolean; className?: string }) {
  return (
    <div className={cx("group relative rounded-xl bg-slate-950 ring-1 ring-slate-800", className)}>
      {copy && (
        <div className="absolute top-2.5 right-2.5">
          <CopyButton text={code} />
        </div>
      )}
      <pre className="overflow-x-auto p-4 pr-24 font-mono text-[12.5px] leading-relaxed text-slate-200">{code}</pre>
    </div>
  );
}

export function duration(start: string | null, end: string | null) {
  if (!start) return "";
  const ms = (end ? new Date(end) : new Date()).getTime() - new Date(start).getTime();
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}
