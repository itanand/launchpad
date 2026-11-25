"use client";

import { CalendarClock, Plus, Trash2 } from "lucide-react";
import { useState } from "react";

import { Alert, Button, Card, Input } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, clientsApi } from "@/lib/api";
import type { Client, MaintenanceWindow } from "@/lib/types";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

/** The client's agreed maintenance windows (Phase 16). Admins edit them; production changes start only inside one. */
export function MaintenanceWindowsCard({ client, onChange }: { client: Client; onChange: (c: Client) => void }) {
  const user = useUser();
  const isAdmin = user?.role === "admin";
  const [tz, setTz] = useState(client.timezone || "UTC");
  const [rows, setRows] = useState<MaintenanceWindow[]>(client.maintenance_windows ?? []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  async function save() {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const c = await clientsApi.setWindows(client.id, tz, rows);
      onChange(c);
      setSaved(true);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
    } finally {
      setBusy(false);
    }
  }

  const update = (i: number, patch: Partial<MaintenanceWindow>) => setRows((r) => r.map((w, n) => (n === i ? { ...w, ...patch } : w)));

  return (
    <Card className="p-6">
      <h3 className="flex items-center gap-2 font-semibold"><CalendarClock className="size-4" /> Maintenance windows</h3>
      <p className="mt-1 text-sm text-slate-500">
        Approved changes on production (installs, day-2 changes, migrations, hardening) start only inside a window, unless an admin
        overrides. No windows: no restriction. Patches keep their own downtime window.
      </p>
      <div className="mt-4 space-y-3">
        <label className="grid gap-1 text-sm"><span className="text-slate-500">Time zone</span>
          <Input value={tz} disabled={!isAdmin} onChange={(e) => setTz(e.target.value)} placeholder="Asia/Kolkata" /></label>
        {rows.map((w, i) => (
          <div key={i} className="space-y-2 rounded-xl p-3 ring-1 ring-slate-200">
            <div className="flex flex-wrap gap-1.5">
              {DAYS.map((d, n) => (
                <button key={d} type="button" disabled={!isAdmin}
                  onClick={() => update(i, { days: w.days.includes(n) ? w.days.filter((x) => x !== n) : [...w.days, n].sort() })}
                  className={`rounded-md px-2 py-1 text-xs ring-1 ${w.days.includes(n) ? "bg-slate-900 text-white ring-slate-900" : "text-slate-600 ring-slate-200"}`}>{d}</button>
              ))}
            </div>
            <div className="flex items-center gap-2 text-sm">
              <Input type="time" className="w-28" value={w.start} disabled={!isAdmin} onChange={(e) => update(i, { start: e.target.value })} />
              <span className="text-slate-500">for</span>
              <Input type="number" className="w-24" min={30} max={720} step={30} value={w.minutes} disabled={!isAdmin}
                onChange={(e) => update(i, { minutes: Number(e.target.value) })} />
              <span className="text-slate-500">min</span>
              {isAdmin && <button type="button" onClick={() => setRows((r) => r.filter((_, n) => n !== i))} className="ml-auto text-slate-400 hover:text-red-600" aria-label="Remove window"><Trash2 className="size-4" /></button>}
            </div>
          </div>
        ))}
        {rows.length === 0 && <p className="text-sm text-slate-500">No windows.</p>}
        {error && <Alert tone="error">{error}</Alert>}
        {saved && <Alert tone="success">Saved.</Alert>}
        {isAdmin ? (
          <div className="flex gap-2">
            <Button size="sm" variant="secondary" onClick={() => setRows((r) => [...r, { days: [5], start: "22:00", minutes: 240 }])}><Plus className="size-4" /> Add window</Button>
            <Button size="sm" onClick={save} loading={busy}>Save</Button>
          </div>
        ) : <p className="text-xs text-slate-500">Only an admin can change them.</p>}
      </div>
    </Card>
  );
}
