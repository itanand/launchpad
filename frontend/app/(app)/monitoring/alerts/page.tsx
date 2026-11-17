"use client";

import { ArrowLeft, RotateCcw, Save, Send } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import { useUser } from "@/components/UserProvider";
import { Alert, Badge, Button, Card, CardHeader, Input, PageHeader, Select, Spinner, cx } from "@/components/ui";
import { ApiError, alertsApi, clientsApi } from "@/lib/api";
import type { AlertRule, Client, NotifyResult, RuleValues } from "@/lib/types";

const SOURCE: Record<AlertRule["source"], string> = { client: "this client", "all clients": "all clients", default: "default" };

function num(v: number | null) {
  return v === null || v === undefined ? "" : String(v);
}

export default function AlertRulesPage() {
  const user = useUser();
  const admin = user.role === "admin";
  const [clients, setClients] = useState<Client[]>([]);
  const [scope, setScope] = useState<string>("");
  const [rules, setRules] = useState<AlertRule[] | null>(null);
  const [draft, setDraft] = useState<Record<string, Partial<RuleValues> | null>>({});
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [msg, setMsg] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [test, setTest] = useState<NotifyResult[] | null>(null);

  useEffect(() => {
    clientsApi.list().then((c) => {
      setClients(c);
      if (!admin && c.length) setScope(c[0].id);
    }).catch(() => setClients([]));
  }, [admin]);

  const load = useCallback(() => {
    if (!admin && !scope) return;
    setRules(null);
    alertsApi.rules(scope || undefined).then((r) => setRules(r.rules)).catch((e) => setMsg({ tone: "error", text: e instanceof ApiError ? e.message : "Couldn't load rules" }));
  }, [scope, admin]);
  useEffect(() => {
    load();
    setDraft({});
    setTest(null);
  }, [load]);

  const canEdit = admin || !!scope;
  const groups = useMemo(() => Array.from(new Set((rules ?? []).map((r) => r.group))), [rules]);
  const dirty = Object.keys(draft).length > 0;

  function value(r: AlertRule): RuleValues {
    const d = draft[r.key];
    if (d === null) return r.defaults; // reset pending: show what it falls back to (approx.)
    return { ...r.effective, ...(d ?? {}) };
  }
  function set(r: AlertRule, patch: Partial<RuleValues>) {
    setDraft((s) => ({ ...s, [r.key]: { ...value(r), ...patch } }));
  }

  async function save() {
    setSaving(true);
    setMsg(null);
    try {
      const res = await alertsApi.putRules(draft, scope || undefined);
      setRules(res.rules);
      setDraft({});
      setMsg({ tone: "success", text: res.changed.length ? `Saved: ${res.changed.length} rule${res.changed.length === 1 ? "" : "s"} changed. Applies at the next evaluation (within a minute).` : "No changes" });
    } catch (e) {
      setMsg({ tone: "error", text: e instanceof ApiError ? e.message : "Couldn't save" });
    } finally {
      setSaving(false);
    }
  }

  async function sendTest() {
    setTesting(true);
    setTest(null);
    try {
      setTest((await alertsApi.test(scope || undefined)).results);
    } catch (e) {
      setMsg({ tone: "error", text: e instanceof ApiError ? e.message : "Couldn't send" });
    } finally {
      setTesting(false);
    }
  }

  return (
    <>
      <Link href="/monitoring" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Monitoring
      </Link>
      <PageHeader
        title="Alert rules"
        description="Thresholds that open incidents. Set them for all clients (admins), or override them for one client. Every change is in the audit log."
      />
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Select value={scope} onChange={(e) => setScope(e.target.value)} className="w-auto min-w-56" aria-label="Scope">
          {admin && <option value="">All clients</option>}
          {clients.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </Select>
        {scope && <span className="text-xs text-slate-500">Rules not set for this client use the all-clients value, then the default.</span>}
      </div>
      {msg && <Alert tone={msg.tone} className="mb-6">{msg.text}</Alert>}

      {!rules ? <Spinner /> : (
        <div className="space-y-6">
          {groups.map((g) => (
            <Card key={g} className="overflow-hidden">
              <CardHeader title={g} action={g === groups[0] && canEdit && (
                <Button size="sm" onClick={save} loading={saving} disabled={!dirty}><Save className="size-4" /> Save</Button>
              )} />
              <div className="overflow-x-auto">
                <table className="min-w-full text-sm">
                  <thead>
                    <tr className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                      <th className="px-6 py-2">Rule</th>
                      <th className="px-3 py-2">On</th>
                      <th className="px-3 py-2">Warnings</th>
                      <th className="px-3 py-2">Warning at</th>
                      <th className="px-3 py-2">Critical at</th>
                      <th className="px-3 py-2">Window</th>
                      <th className="px-3 py-2">From</th>
                      <th className="px-3 py-2" />
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {rules.filter((r) => r.group === g).map((r) => {
                      const v = value(r);
                      const pending = r.key in draft;
                      return (
                        <tr key={r.key} className={cx("align-top", pending && "bg-brand-50/40", !v.enabled && "text-slate-400")}>
                          <td className="max-w-md px-6 py-3">
                            <div className="font-medium text-slate-900">{r.label}</div>
                            <div className="text-xs text-slate-500">{r.help}</div>
                          </td>
                          <td className="px-3 py-3">
                            <input type="checkbox" className="size-4 accent-brand-600" checked={v.enabled} disabled={!canEdit} onChange={(e) => set(r, { enabled: e.target.checked })} aria-label={`${r.label} on`} />
                          </td>
                          <td className="px-3 py-3">
                            <input type="checkbox" className="size-4 accent-brand-600" checked={v.warn_enabled} disabled={!canEdit || !v.enabled || (r.thresholds && v.warn === null)}
                              onChange={(e) => set(r, { warn_enabled: e.target.checked })} aria-label={`${r.label} warnings`} />
                          </td>
                          {r.thresholds ? (
                            <>
                              <td className="px-3 py-3">
                                <div className="flex items-center gap-1">
                                  <Input className="w-20" type="number" step="any" min={0} value={num(v.warn)} disabled={!canEdit || !v.enabled} placeholder="off"
                                    onChange={(e) => set(r, { warn: e.target.value === "" ? null : Number(e.target.value) })} aria-label={`${r.label} warning threshold`} />
                                  <span className="text-xs text-slate-500">{r.unit}</span>
                                </div>
                              </td>
                              <td className="px-3 py-3">
                                <div className="flex items-center gap-1">
                                  <Input className="w-20" type="number" step="any" min={0} value={num(v.crit)} disabled={!canEdit || !v.enabled} placeholder="off"
                                    onChange={(e) => set(r, { crit: e.target.value === "" ? null : Number(e.target.value) })} aria-label={`${r.label} critical threshold`} />
                                  <span className="text-xs text-slate-500">{r.unit}</span>
                                </div>
                              </td>
                            </>
                          ) : <td colSpan={2} className="px-3 py-3 text-xs text-slate-500">state rule, no thresholds</td>}
                          <td className="px-3 py-3">
                            {r.has_window ? (
                              <div className="flex items-center gap-1">
                                <Input className="w-16" type="number" step={1} min={1} value={num(v.window_minutes)} disabled={!canEdit || !v.enabled}
                                  onChange={(e) => set(r, { window_minutes: e.target.value === "" ? null : Number(e.target.value) })} aria-label={`${r.label} window`} />
                                <span className="text-xs text-slate-500">min</span>
                              </div>
                            ) : <span className="text-xs text-slate-400">—</span>}
                          </td>
                          <td className="px-3 py-3"><Badge tone={r.source === "client" ? "brand" : r.source === "all clients" ? "violet" : "slate"}>{SOURCE[r.source]}</Badge></td>
                          <td className="px-3 py-3">
                            {canEdit && (r.set_here || pending) && (
                              <Button size="sm" variant="ghost" title={r.set_here ? `Reset to ${scope ? "the all-clients value" : "the default"}` : "Discard"}
                                onClick={() => setDraft((s) => {
                                  const n = { ...s };
                                  if (r.set_here && n[r.key] !== null) n[r.key] = null;
                                  else delete n[r.key];
                                  return n;
                                })}>
                                <RotateCcw className="size-4" />
                              </Button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </Card>
          ))}

          <Card className="p-6">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div>
                <h3 className="font-semibold">Notifications</h3>
                <p className="mt-1 max-w-2xl text-sm text-slate-500">
                  Email (SMTP) and Slack are set under <b>Alert notifications</b> in {scope
                    ? <Link className="text-brand-700 hover:underline" href={`/clients/${scope}`}>this client&apos;s settings</Link>
                    : admin ? <Link className="text-brand-700 hover:underline" href="/settings">Settings</Link> : "Settings"}.
                  New, escalated and reopened incidents are sent from the chosen severity up (default: critical), and resolutions for anything that was sent.
                </p>
              </div>
              <Button variant="secondary" size="sm" onClick={sendTest} loading={testing}><Send className="size-4" /> Send a test</Button>
            </div>
            {test && (
              test.length === 0 ? <Alert tone="warning" className="mt-4">No channel is configured for {scope ? "this client" : "all clients"}: set recipients + SMTP host, or a Slack webhook.</Alert> : (
                <ul className="mt-4 space-y-1 text-sm">
                  {test.map((r) => (
                    <li key={r.channel} className="flex items-start gap-2">
                      <Badge tone={r.ok ? "green" : "red"}>{r.channel}</Badge>
                      <span className={cx(r.ok ? "text-slate-600" : "text-red-700")}>{r.ok ? `Sent (${r.detail})` : r.detail}</span>
                    </li>
                  ))}
                </ul>
              )
            )}
          </Card>
        </div>
      )}
    </>
  );
}
