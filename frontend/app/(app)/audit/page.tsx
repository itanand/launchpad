"use client";

import { ChevronDown, ShieldAlert } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Alert, Badge, Button, Card, EmptyState, Input, PageHeader, Select, Spinner, cx, formatDate, type BadgeTone } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, auditApi } from "@/lib/api";
import type { AuditPage } from "@/lib/types";

const PAGE = 50;

function tone(action: string): BadgeTone {
  if (action.includes("failed")) return "red";
  if (action.startsWith("secret.")) return "amber";
  if (action === "run.approved" || action === "run.resumed") return "green";
  if (action.startsWith("run.")) return "brand";
  if (action.startsWith("auth.")) return "slate";
  return "violet";
}

export default function AuditPageView() {
  const user = useUser();
  const [data, setData] = useState<AuditPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [action, setAction] = useState("");
  const [actor, setActor] = useState("");
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(() => {
    auditApi
      .list({ action, actor, limit: PAGE, offset })
      .then(setData)
      .catch((e) => setError(e instanceof ApiError ? e.message : "Could not load the audit log"));
  }, [action, actor, offset]);
  useEffect(load, [load]);

  if (user.role !== "admin") return <Alert tone="error" title="Admins only">The audit log is visible to admins.</Alert>;
  if (error) return <Alert tone="error">{error}</Alert>;

  const groups = Array.from(new Set((data?.actions ?? []).map((a) => a.split(".")[0] + ".")));

  return (
    <>
      <PageHeader title="Audit log" description="Logins, runs, approvals, secret access and downloads. Append-only; never contains secret values." />
      <div className="mb-4 flex flex-wrap gap-3">
        <Select value={action} onChange={(e) => { setOffset(0); setAction(e.target.value); }} className="w-auto">
          <option value="">All actions</option>
          {groups.map((g) => (
            <option key={g} value={g}>{g}*</option>
          ))}
          {(data?.actions ?? []).map((a) => (
            <option key={a} value={a}>{a}</option>
          ))}
        </Select>
        <Input value={actor} onChange={(e) => { setOffset(0); setActor(e.target.value); }} placeholder="Filter by email" className="max-w-xs" />
        {data && <span className="self-center text-sm text-slate-500">{data.total} entries</span>}
      </div>
      {!data ? (
        <Spinner />
      ) : data.items.length === 0 ? (
        <Card>
          <EmptyState icon={ShieldAlert} title="Nothing found" description="No audit entries match these filters." />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-slate-100">
            {data.items.map((e) => (
              <li key={e.id}>
                <button onClick={() => setOpen(open === e.id ? null : e.id)} className="flex w-full flex-wrap items-center gap-4 px-6 py-3 text-left text-sm hover:bg-slate-50">
                  <span className="w-40 shrink-0 text-slate-500 tabular-nums">{formatDate(e.created_at)}</span>
                  <Badge tone={tone(e.action)}>{e.action}</Badge>
                  <span className="min-w-0 flex-1 truncate text-slate-700">{e.actor_email ?? <span className="text-slate-400">system</span>}</span>
                  <span className="hidden truncate font-mono text-xs text-slate-400 md:block">
                    {e.target_type && `${e.target_type}:${(e.target_id ?? "").slice(0, 8)}`}
                  </span>
                  <span className="hidden w-28 truncate text-xs text-slate-400 lg:block">{e.ip_address}</span>
                  <ChevronDown className={cx("size-4 text-slate-300 transition", open === e.id && "rotate-180")} />
                </button>
                {open === e.id && (
                  <pre className="mx-6 mb-3 overflow-auto rounded-lg bg-slate-950 p-3 font-mono text-xs text-slate-300">
                    {JSON.stringify({ target: `${e.target_type}:${e.target_id}`, details: e.details, ip: e.ip_address, user_agent: e.user_agent }, null, 2)}
                  </pre>
                )}
              </li>
            ))}
          </ul>
          <div className="flex items-center justify-between border-t border-slate-100 px-6 py-3 text-sm">
            <Button variant="secondary" size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Newer</Button>
            <span className="text-slate-500">{offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}</span>
            <Button variant="secondary" size="sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Older</Button>
          </div>
        </Card>
      )}
    </>
  );
}
