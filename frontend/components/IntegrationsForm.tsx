"use client";

import { KeyRound, Lock, Save } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Alert, Badge, Button, Card, CardHeader, Field, Input, Spinner, formatDate } from "@/components/ui";
import { ApiError, integrationsApi } from "@/lib/api";
import type { IntegrationSetting } from "@/lib/types";

const SOURCE_LABEL: Record<string, string> = { "all clients": "all-clients setting", env: ".env on the server", none: "not set" };

/** Integration settings for all clients (clientId undefined, admins) or for one client (any engineer). */
export function IntegrationsForm({ clientId, canEdit = true }: { clientId?: string; canEdit?: boolean }) {
  const [settings, setSettings] = useState<IntegrationSetting[] | null>(null);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [clear, setClear] = useState<Set<string>>(new Set());
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<{ tone: "success" | "error"; text: string } | null>(null);

  const load = useCallback(() => {
    integrationsApi.get(clientId).then((r) => setSettings(r.settings)).catch(() => setSettings([]));
  }, [clientId]);
  useEffect(load, [load]);

  async function save() {
    const values: Record<string, string | null> = {};
    for (const [k, v] of Object.entries(draft)) if (v.trim()) values[k] = v.trim();
    for (const k of clear) values[k] = null;
    if (!Object.keys(values).length) return;
    setSaving(true);
    setMsg(null);
    try {
      const r = await integrationsApi.put(values, clientId);
      setSettings(r.settings);
      setDraft({});
      setClear(new Set());
      setMsg({ tone: "success", text: `Saved: ${r.changed.join(", ") || "no changes"}` });
    } catch (e) {
      setMsg({ tone: "error", text: e instanceof ApiError ? e.message : "Couldn't save" });
    } finally {
      setSaving(false);
    }
  }

  if (!settings) return <Spinner />;
  const groups = Array.from(new Set(settings.map((s) => s.group)));
  const dirty = Object.values(draft).some((v) => v.trim()) || clear.size > 0;

  return (
    <Card className="overflow-hidden">
      <CardHeader
        title={<span className="inline-flex items-center gap-2"><KeyRound className="size-4 text-slate-500" /> Integrations</span>}
        description={clientId
          ? "This client's own keys and settings. Empty fields use the all-clients setting (Settings), then .env."
          : "Used for every client that doesn't set its own value on its client page. Then .env."}
        action={canEdit && <Button size="sm" onClick={save} loading={saving} disabled={!dirty}><Save className="size-4" /> Save</Button>}
      />
      <div className="space-y-6 p-6">
        {msg && <Alert tone={msg.tone}>{msg.text}</Alert>}
        {groups.map((g) => (
          <div key={g}>
            <div className="mb-3 text-xs font-semibold tracking-wide text-slate-500 uppercase">{g}</div>
            <div className="grid gap-4 md:grid-cols-2">
              {settings.filter((s) => s.group === g).map((s) => {
                const cleared = clear.has(s.key);
                const inherited = s.inherited_from !== "none"
                  ? `Otherwise uses the ${SOURCE_LABEL[s.inherited_from]}${!s.secret && s.inherited_value ? `: ${s.inherited_value}` : ""}.`
                  : "Not set anywhere else.";
                return (
                  <Field
                    key={s.key}
                    label={
                      <span className="flex items-center gap-2">
                        {s.secret && <Lock className="size-3.5 text-slate-400" />} {s.label}
                        {s.set_here && !cleared && <Badge tone="green">{clientId ? "set for this client" : "set"}</Badge>}
                        {cleared && <Badge tone="amber">will be cleared</Badge>}
                      </span>
                    }
                    hint={
                      <>
                        {s.help && <>{s.help} </>}
                        {s.set_here && s.updated_at ? `Updated ${formatDate(s.updated_at)}. ` : ""}
                        {!s.set_here && inherited}
                      </>
                    }
                  >
                    <div className="flex gap-2">
                      <Input
                        type={s.secret ? "password" : "text"}
                        autoComplete="off"
                        disabled={!canEdit}
                        placeholder={s.secret ? (s.set_here ? "•••••••• (stored, enter to replace)" : "Enter to set") : s.inherited_value ?? ""}
                        value={draft[s.key] ?? (s.secret ? "" : s.value ?? "")}
                        onChange={(e) => setDraft((d) => ({ ...d, [s.key]: e.target.value }))}
                        className={s.secret ? "" : "font-mono text-xs"}
                      />
                      {canEdit && s.set_here && (
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          onClick={() => setClear((c) => { const n = new Set(c); if (n.has(s.key)) n.delete(s.key); else n.add(s.key); return n; })}
                        >
                          {cleared ? "Keep" : "Clear"}
                        </Button>
                      )}
                    </div>
                  </Field>
                );
              })}
            </div>
          </div>
        ))}
        <p className="text-xs text-slate-500">Keys are encrypted at rest, never shown again after saving, and every use is recorded in the audit log.</p>
      </div>
    </Card>
  );
}
