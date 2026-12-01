"use client";

import { CheckCircle2, Clock, Loader2, XCircle } from "lucide-react";

import { Badge, cx } from "@/components/ui";
import type { PortalRequest } from "@/lib/portal";

const ACTIVE = ["queued", "planning", "running"];

/** A client request's status: a badge (compact) or, for launches, the progress bar. */
export function RequestStatus({ req, compact }: { req: PortalRequest; compact?: boolean }) {
  if (compact) {
    if (ACTIVE.includes(req.status)) {
      const step = req.stages ? req.stages[req.stage] : "In progress";
      return <Badge tone="sky"><Loader2 className="size-3 animate-spin" /> {req.label}: {step}…</Badge>;
    }
    if (req.status === "waiting_window") return <Badge tone="violet"><Clock className="size-3" /> Scheduled</Badge>;
    if (req.status === "succeeded") return <Badge tone="green"><CheckCircle2 className="size-3" /> Done</Badge>;
    return <Badge tone={req.status === "refused" ? "amber" : "red"}><XCircle className="size-3" /> {req.status === "refused" ? "Not done" : "Failed"}</Badge>;
  }
  const stages = req.stages ?? ["Working", "Done"];
  const done = req.status === "succeeded";
  const failed = req.status === "failed" || req.status === "refused";
  const at = done ? stages.length - 1 : req.stages ? req.stage : 0;
  return (
    <ol className="space-y-3">
      {stages.map((s, i) => {
        const state = done || i < at ? "done" : i === at ? (failed ? "failed" : req.status === "waiting_window" ? "waiting" : "current") : "todo";
        return (
          <li key={s} className="flex items-center gap-3">
            <span className={cx("grid size-7 place-items-center rounded-full text-xs font-semibold ring-1",
              state === "done" && "bg-emerald-50 text-emerald-700 ring-emerald-200",
              state === "current" && "bg-slate-950 text-white ring-slate-950",
              state === "waiting" && "bg-violet-50 text-violet-700 ring-violet-200",
              state === "failed" && "bg-red-50 text-red-700 ring-red-200",
              state === "todo" && "bg-white text-slate-400 ring-slate-200")}>
              {state === "done" ? <CheckCircle2 className="size-4" /> : state === "current" ? <Loader2 className="size-4 animate-spin" />
                : state === "failed" ? <XCircle className="size-4" /> : state === "waiting" ? <Clock className="size-4" /> : i + 1}
            </span>
            <span className={cx("text-sm", state === "todo" ? "text-slate-400" : "font-medium text-slate-900")}>{s}</span>
          </li>
        );
      })}
    </ol>
  );
}
