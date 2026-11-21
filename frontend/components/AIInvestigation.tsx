"use client";

import { ArrowRight, Bot, ChevronDown, ChevronRight, CircleHelp, ShieldCheck, Sparkles, ThumbsDown, ThumbsUp, Wrench } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import { ago } from "@/components/monitoring";
import { Alert, Badge, Button, Card, CardHeader, Textarea, cx, formatDate, type BadgeTone } from "@/components/ui";
import { ApiError, aiApi } from "@/lib/api";
import type { AIInvestigation, AIResultData, Confidence, EvidenceItem, Rating } from "@/lib/types";

const CONF: Record<Confidence, BadgeTone> = { high: "green", medium: "amber", low: "slate" };
const URGENCY: Record<string, BadgeTone> = { now: "red", soon: "amber", later: "slate" };

function done(inv: AIInvestigation | null): inv is AIInvestigation & { result: AIResultData } {
  return !!inv && inv.status === "succeeded" && "summary" in inv.result;
}

function EvidenceChips({ ids, items, open, toggle, counter }: { ids: string[]; items: Map<string, EvidenceItem>; open: Set<string>; toggle: (id: string) => void; counter?: boolean }) {
  if (!ids.length) return null;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs">
      <span className="text-slate-500">{counter ? "Against:" : "Evidence:"}</span>
      {ids.map((id) => (
        <button
          key={id}
          onClick={() => toggle(id)}
          title={items.get(id)?.title}
          className={cx("rounded-md px-1.5 py-0.5 font-mono ring-1 ring-inset", counter ? "bg-amber-50 text-amber-800 ring-amber-200" : "bg-brand-50 text-brand-700 ring-brand-200",
            open.has(id) && "ring-2")}
        >
          {id}
        </button>
      ))}
    </div>
  );
}

function EvidencePanel({ ids, items }: { ids: string[]; items: Map<string, EvidenceItem> }) {
  const shown = ids.map((id) => items.get(id)).filter(Boolean) as EvidenceItem[];
  if (!shown.length) return null;
  return (
    <div className="mt-2 space-y-2">
      {shown.map((e) => (
        <div key={e.id} className="rounded-lg ring-1 ring-slate-200">
          <div className="flex flex-wrap items-baseline gap-x-2 border-b border-slate-100 px-3 py-1.5 text-xs">
            <span className="font-mono font-semibold text-brand-700">{e.id}</span>
            <span className="font-medium text-slate-800">{e.title}</span>
            <span className="text-slate-500">{e.source}{e.at ? ` · ${formatDate(e.at)}` : ""}</span>
          </div>
          <pre className="max-h-56 overflow-auto bg-slate-50 p-3 font-mono text-[11px] leading-relaxed text-slate-700">{JSON.stringify(e.data, null, 2)}</pre>
        </div>
      ))}
    </div>
  );
}

function Rate({ inv, target, onChange }: { inv: AIInvestigation; target: string; onChange: (inv: AIInvestigation) => void }) {
  const mine = inv.feedback.mine[target]?.rating;
  const counts = inv.feedback.summary[target];
  const [busy, setBusy] = useState(false);
  async function rate(r: Rating) {
    setBusy(true);
    try {
      onChange(await aiApi.feedback(inv.id, target, r));
    } finally {
      setBusy(false);
    }
  }
  const btn = (r: Rating, label: string, Icon: React.ComponentType<{ className?: string }>) => (
    <button
      disabled={busy}
      onClick={() => rate(r)}
      title={label}
      className={cx("inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs ring-1 ring-inset transition-colors",
        mine === r ? "bg-slate-800 text-white ring-slate-800" : "text-slate-500 ring-slate-200 hover:bg-slate-50")}
    >
      <Icon className="size-3" />
      {label}
      {counts?.[r] ? <span className="tabular-nums opacity-70">{counts[r]}</span> : null}
    </button>
  );
  return (
    <div className="flex flex-wrap items-center gap-1">
      {btn("helpful", "Right", ThumbsUp)}
      {btn("partly", "Partly", CircleHelp)}
      {btn("wrong", "Wrong", ThumbsDown)}
    </div>
  );
}

export function AIInvestigationPanel({ incidentId, resolved, onTimelineChange }: { incidentId: string; resolved: boolean; onTimelineChange: () => void }) {
  const [history, setHistory] = useState<AIInvestigation[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [detail, setDetail] = useState<AIInvestigation | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [comment, setComment] = useState("");
  const [showHistory, setShowHistory] = useState(false);

  const load = useCallback(async () => {
    try {
      const h = await aiApi.history(incidentId);
      setHistory(h.investigations);
      return h.investigations;
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't load investigations");
      return null;
    }
  }, [incidentId]);

  const current = useMemo(() => history?.find((i) => i.id === selected) ?? history?.[0] ?? null, [history, selected]);
  const active = current && (current.status === "queued" || current.status === "running");

  useEffect(() => {
    load();
  }, [load]);

  // Poll while an investigation is queued or running; refresh the timeline once it lands.
  useEffect(() => {
    if (!active) return;
    const t = setInterval(async () => {
      const h = await load();
      const latest = h?.find((i) => i.id === current?.id);
      if (latest && latest.status !== "queued" && latest.status !== "running") onTimelineChange();
    }, 4000);
    return () => clearInterval(t);
  }, [active, current?.id, load, onTimelineChange]);

  // The evidence package (for the E-number chips) comes with the detail call.
  useEffect(() => {
    if (!done(current)) return setDetail(null);
    if (detail?.id === current.id) return;
    aiApi.get(current.id).then(setDetail).catch(() => setDetail(null));
  }, [current, detail?.id]);

  const items = useMemo(() => new Map((detail?.evidence?.items ?? []).map((e) => [e.id, e])), [detail]);
  const toggle = (id: string) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  function replace(inv: AIInvestigation) {
    setHistory((h) => (h ?? []).map((x) => (x.id === inv.id ? inv : x)));
  }

  async function start() {
    setBusy("start");
    setError(null);
    try {
      const inv = await aiApi.start(incidentId);
      setSelected(inv.id);
      setHistory((h) => [inv, ...(h ?? [])]);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't start the investigation");
    } finally {
      setBusy(null);
    }
  }

  async function prepare(index: number) {
    if (!current) return;
    setBusy(`prep-${index}`);
    setError(null);
    try {
      const r = await aiApi.prepare(current.id, index);
      replace(r.investigation);
      onTimelineChange();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't prepare the fix");
    } finally {
      setBusy(null);
    }
  }

  async function sendComment() {
    if (!current || !comment.trim()) return;
    setBusy("comment");
    try {
      replace(await aiApi.feedback(current.id, "overall", current.feedback.mine.overall?.rating ?? "partly", comment));
      setComment("");
    } finally {
      setBusy(null);
    }
  }

  const res = done(current) ? current.result : null;

  return (
    <Card className="overflow-hidden">
      <CardHeader
        title={<span className="inline-flex items-center gap-2"><Sparkles className="size-4 text-brand-600" /> AI investigation</span>}
        description="Claude reads this incident's evidence and suggests probable causes and next steps. Suggestions only: a fix becomes a plan you approve."
        action={
          <Button size="sm" variant={res ? "secondary" : "primary"} loading={busy === "start"} disabled={!!active} onClick={start}>
            <Bot className="size-4" /> {history?.length ? "Investigate again" : "Investigate"}
          </Button>
        }
      />
      <div className="space-y-5 p-6">
        {error && <Alert tone="error">{error}</Alert>}
        {history === null && <p className="text-sm text-slate-500">Loading…</p>}
        {history?.length === 0 && (
          <p className="text-sm text-slate-600">
            No investigation yet. Masked evidence (metrics, timeline, Frappe health, backups, recent runs and log excerpts) is sent to the
            AI provider configured in Settings. Secrets are masked first.
            {resolved && " This incident is resolved; an investigation can still help the write-up."}
          </p>
        )}
        {active && (
          <div className="flex items-center gap-3 rounded-xl bg-brand-50 px-4 py-3 text-sm text-brand-800 ring-1 ring-brand-200">
            <Bot className="size-4 animate-pulse" /> {current?.status === "queued" ? "Queued…" : "Reading the evidence…"} This usually takes under a minute.
          </div>
        )}
        {current?.status === "failed" && <Alert tone="error" title="The investigation didn't finish">{current.error}</Alert>}

        {res && current && (
          <>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={CONF[res.overall_confidence]} dot>{res.overall_confidence} confidence</Badge>
                <Badge tone={res.grounding.supported === res.grounding.claims ? "green" : "amber"}>
                  {res.grounding.supported} of {res.grounding.claims} claims backed by evidence
                </Badge>
                <span className="text-xs text-slate-500">
                  {current.model} · {current.trigger === "auto" ? "automatic" : current.requested_by ?? "engineer"} · {ago(current.finished_at)} · {current.evidence_count} evidence items
                </span>
              </div>
              <p className="mt-3 text-sm leading-relaxed text-slate-800">{res.summary}</p>
              {res.impact && <p className="mt-2 text-sm text-slate-600"><span className="font-medium text-slate-700">Impact: </span>{res.impact}</p>}
              <div className="mt-3 flex items-center gap-2 text-xs text-slate-500">Was this right overall? <Rate inv={current} target="overall" onChange={replace} /></div>
            </div>

            <div>
              <h4 className="text-sm font-semibold text-slate-900">Probable causes</h4>
              {res.probable_causes.length === 0 && <p className="mt-1 text-sm text-slate-500">None the evidence supports.</p>}
              <ol className="mt-2 space-y-3">
                {res.probable_causes.map((c, i) => {
                  const ids = [...c.evidence_ids, ...c.counter_evidence_ids];
                  return (
                    <li key={i} className="rounded-xl p-4 ring-1 ring-slate-200">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-semibold text-slate-900">{i + 1}. {c.title}</span>
                        <Badge tone={CONF[c.confidence]}>{c.confidence}</Badge>
                        {!c.supported && <Badge tone="red">not backed by evidence</Badge>}
                        <span className="ml-auto"><Rate inv={current} target={`cause:${i}`} onChange={replace} /></span>
                      </div>
                      <p className="mt-1.5 text-sm text-slate-700">{c.explanation}</p>
                      <EvidenceChips ids={c.evidence_ids} items={items} open={open} toggle={toggle} />
                      <EvidenceChips ids={c.counter_evidence_ids} items={items} open={open} toggle={toggle} counter />
                      <EvidencePanel ids={ids.filter((id) => open.has(id))} items={items} />
                    </li>
                  );
                })}
              </ol>
            </div>

            <div>
              <h4 className="text-sm font-semibold text-slate-900">Recommendations</h4>
              <ol className="mt-2 space-y-3">
                {res.recommendations.map((r, i) => (
                  <li key={i} className="rounded-xl p-4 ring-1 ring-slate-200">
                    <div className="flex flex-wrap items-center gap-2">
                      {r.kind === "fix" ? <Wrench className="size-4 text-slate-500" /> : <ShieldCheck className="size-4 text-slate-500" />}
                      <span className="text-sm font-semibold text-slate-900">{r.title}</span>
                      <Badge tone={r.kind === "fix" ? "violet" : "sky"}>{r.kind}</Badge>
                      <Badge tone={URGENCY[r.urgency]}>{r.urgency}</Badge>
                      {!r.supported && <Badge tone="red">not backed by evidence</Badge>}
                      <span className="ml-auto"><Rate inv={current} target={`rec:${i}`} onChange={replace} /></span>
                    </div>
                    <p className="mt-1.5 text-sm text-slate-700">{r.detail}</p>
                    <EvidenceChips ids={r.evidence_ids} items={items} open={open} toggle={toggle} />
                    <EvidencePanel ids={r.evidence_ids.filter((id) => open.has(id))} items={items} />
                    {r.remediation !== "none" && (
                      <div className="mt-3 flex flex-wrap items-center gap-3 rounded-lg bg-slate-50 px-3 py-2 text-sm">
                        <span className="text-slate-700">{r.remediation_label}</span>
                        {r.prepared_run_id ? (
                          <Link href={`/runs/${r.prepared_run_id}`} className="inline-flex items-center gap-1 font-medium text-brand-700 hover:underline">
                            Open the run to review and approve <ArrowRight className="size-3.5" />
                          </Link>
                        ) : (
                          <Button size="sm" variant="secondary" loading={busy === `prep-${i}`} onClick={() => prepare(i)}>
                            {r.remediation === "verify" ? "Start verification" : "Prepare plan"}
                          </Button>
                        )}
                      </div>
                    )}
                  </li>
                ))}
              </ol>
              <p className="mt-2 text-xs text-slate-500">
                A prepared plan is a dry run. Nothing changes on a server until someone approves it on the run page; production needs an admin.
              </p>
            </div>

            {(res.uncertainties.length > 0 || res.missing_evidence.length > 0) && (
              <div className="grid gap-4 sm:grid-cols-2">
                {res.uncertainties.length > 0 && (
                  <div>
                    <h4 className="text-sm font-semibold text-slate-900">What&apos;s uncertain</h4>
                    <ul className="mt-1 list-disc space-y-1 pl-5 text-sm text-slate-600">{res.uncertainties.map((u, i) => <li key={i}>{u}</li>)}</ul>
                  </div>
                )}
                {res.missing_evidence.length > 0 && (
                  <div>
                    <h4 className="text-sm font-semibold text-slate-900">Evidence that would settle it</h4>
                    <ul className="mt-1 list-disc space-y-1 pl-5 text-sm text-slate-600">{res.missing_evidence.map((u, i) => <li key={i}>{u}</li>)}</ul>
                  </div>
                )}
              </div>
            )}

            <div>
              <h4 className="text-sm font-semibold text-slate-900">Your feedback</h4>
              <Textarea className="mt-2" rows={2} maxLength={2000} placeholder="What did the AI get right or wrong? This is kept with the investigation."
                value={comment} onChange={(e) => setComment(e.target.value)} />
              <Button size="sm" variant="ghost" className="mt-2" disabled={!comment.trim()} loading={busy === "comment"} onClick={sendComment}>Save comment</Button>
              {current.feedback.comments.length > 0 && (
                <ul className="mt-2 space-y-1 text-xs text-slate-600">
                  {current.feedback.comments.map((c, i) => <li key={i}><span className="font-medium">{c.by}</span> ({c.target}, {c.rating}): {c.comment}</li>)}
                </ul>
              )}
            </div>
          </>
        )}

        {history && history.length > 1 && (
          <div className="border-t border-slate-100 pt-4">
            <button className="inline-flex items-center gap-1 text-xs font-medium text-slate-600 hover:text-slate-900" onClick={() => setShowHistory((v) => !v)}>
              {showHistory ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />} History ({history.length})
            </button>
            {showHistory && (
              <ul className="mt-2 space-y-1 text-xs">
                {history.map((h) => (
                  <li key={h.id}>
                    <button onClick={() => setSelected(h.id)} className={cx("flex w-full items-center gap-2 rounded-md px-2 py-1 text-left hover:bg-slate-50", h.id === current?.id && "bg-slate-100")}>
                      <span className="text-slate-500">{formatDate(h.created_at)}</span>
                      <Badge tone={h.status === "succeeded" ? "green" : h.status === "failed" ? "red" : "amber"}>{h.status}</Badge>
                      {done(h) && <Badge tone={CONF[h.result.overall_confidence]}>{h.result.overall_confidence}</Badge>}
                      <span className="truncate text-slate-600">{done(h) ? h.result.probable_causes[0]?.title : h.error}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}
