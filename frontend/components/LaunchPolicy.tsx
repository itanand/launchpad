"use client";

import { AppWindow, KeyRound, RotateCcw, UserPlus, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";

import { RequestStatus } from "@/components/portal";
import { Alert, Badge, Button, Card, CardHeader, Field, Input, Select, Toggle, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError } from "@/lib/api";
import { launchPolicyApi, type LaunchPolicyIn, type LaunchPolicyView, type PortalUser } from "@/lib/portal";
import type { Deployment } from "@/lib/types";

/** Phase 21: what the client's own admins may do on this bench. Saving it is the recorded approval. */
export function LaunchPolicyCard({ dep }: { dep: Deployment }) {
  const user = useUser();
  const [view, setView] = useState<LaunchPolicyView | null>(null);
  const [form, setForm] = useState<LaunchPolicyIn | null>(null);
  const [domains, setDomains] = useState("");
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);

  const load = () => launchPolicyApi.get(dep.id).then((v) => {
    setView(v);
    const p = v.policy;
    setForm({
      enabled: p?.enabled ?? true, label: p?.label ?? dep.name, allowed_apps: p?.allowed_apps ?? v.bench_apps,
      max_sites: p?.max_sites ?? 5, min_free_disk_gb: p?.min_free_disk_gb ?? 10, parent_domains: p?.parent_domains ?? [],
      allow_custom_domains: p?.allow_custom_domains ?? false, allow_app_install: p?.allow_app_install ?? true,
      allow_site_delete: p?.allow_site_delete ?? true, run_anytime: p?.run_anytime ?? false,
    });
    setDomains((p?.parent_domains ?? []).join(", "));
  }).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load the launch policy"));

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dep.id]);

  if (!view || !form) return null;
  if (!view.eligible && !view.policy) return null;
  const p = view.policy;
  const mayApprove = !view.production || user.role === "admin";

  async function save() {
    if (!form) return;
    setBusy(true);
    setError(null);
    try {
      const v = await launchPolicyApi.save(dep.id, { ...form, parent_domains: domains.split(/[\s,]+/).filter(Boolean) });
      setWarnings(v.warnings ?? []);
      setEditing(false);
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
    } finally {
      setBusy(false);
    }
  }

  async function act(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Failed");
    }
  }

  return (
    <Card>
      <CardHeader
        title={<span className="flex items-center gap-2"><AppWindow className="size-4" /> Client portal</span>}
        description="Let the client's portal admins launch websites on this bench themselves. Saving is your recorded approval."
        action={p && !editing ? <Button size="sm" variant="secondary" onClick={() => setEditing(true)} disabled={!mayApprove}>Change</Button> : undefined}
      />
      <div className="space-y-4 px-6 pb-6">
        {p && !editing && (
          <div className="space-y-2 text-sm">
            <div className="flex flex-wrap gap-2">
              {p.enabled ? <Badge tone="green">Launch-ready</Badge> : <Badge>Turned off</Badge>}
              <Badge tone="brand">{p.sites_used}/{p.max_sites} sites</Badge>
              {p.allow_custom_domains && <Badge>Custom domains</Badge>}
              {p.allow_app_install && <Badge>Add apps</Badge>}
              {p.allow_site_delete && <Badge>Delete sites</Badge>}
              {view.production && <Badge tone="violet">{p.run_anytime ? "Production: any time" : "Production: maintenance window"}</Badge>}
            </div>
            <div className="text-slate-600">Shown as <b>{p.label}</b>. Apps: {p.allowed_apps.join(", ") || "Frappe only"}. Keep {p.min_free_disk_gb} GB free.</div>
            <div className="space-y-1">
              {p.parent_domains.map((d) => (
                <div key={d} className="flex items-center gap-2 text-xs">
                  <code>*.{d}</code>
                  {p.dns_check?.[d]?.ok ? <Badge tone="green">DNS OK</Badge> : <Badge tone="amber">DNS not pointing here ({view.entry_ips.join(", ")})</Badge>}
                </div>
              ))}
            </div>
            <div className="text-xs text-slate-500">Approved by {p.approved_by ?? "?"} on {formatDate(p.approved_at)} (revision {p.revision})</div>
            {p.problem && <Alert tone="warning">{p.problem}</Alert>}
          </div>
        )}
        {(!p || editing) && (
          <div className="space-y-4">
            {!mayApprove && <Alert tone="warning">This bench is production: only an admin can approve its launch policy.</Alert>}
            <Toggle checked={form.enabled} onChange={(v) => setForm({ ...form, enabled: v })} label="Self-service on" />
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Name the client sees"><Input value={form.label} onChange={(e) => setForm({ ...form, label: e.target.value })} /></Field>
              <Field label="Parent domains" hint="Subdomains go under these. Needs a wildcard DNS record (*.domain) to this bench.">
                <Input value={domains} onChange={(e) => setDomains(e.target.value)} placeholder="sites.acme.com" />
              </Field>
              <Field label="Most added sites"><Input type="number" min={0} value={form.max_sites} onChange={(e) => setForm({ ...form, max_sites: Number(e.target.value) })} /></Field>
              <Field label="Keep free on disk (GB)"><Input type="number" min={3} value={form.min_free_disk_gb} onChange={(e) => setForm({ ...form, min_free_disk_gb: Number(e.target.value) })} /></Field>
            </div>
            <Field label="Apps the client may choose" hint="Only apps already on this bench.">
              <div className="flex flex-wrap gap-3 text-sm">
                {view.bench_apps.map((a) => (
                  <label key={a} className="flex items-center gap-1.5">
                    <input type="checkbox" checked={form.allowed_apps.includes(a)}
                           onChange={(e) => setForm({ ...form, allowed_apps: e.target.checked ? [...form.allowed_apps, a] : form.allowed_apps.filter((x) => x !== a) })} /> {a}
                  </label>
                ))}
              </div>
            </Field>
            <Toggle checked={form.allow_custom_domains} onChange={(v) => setForm({ ...form, allow_custom_domains: v })} label="Custom domains" description="The client points their own domain here; Launchpad checks DNS first." />
            <Toggle checked={form.allow_app_install} onChange={(v) => setForm({ ...form, allow_app_install: v })} label="Add apps to launched sites" />
            <Toggle checked={form.allow_site_delete} onChange={(v) => setForm({ ...form, allow_site_delete: v })} label="Delete launched sites" description="Backup first; the folder is kept on the server." />
            {view.production && (
              <Toggle checked={form.run_anytime} onChange={(v) => setForm({ ...form, run_anytime: v })} label="Run any time on production"
                      description="Off: changes wait for the client's maintenance window (bench restart affects every site)." />
            )}
            <div className="flex gap-2">
              <Button onClick={save} loading={busy} disabled={!mayApprove}><KeyRound className="size-4" /> {p ? "Approve changes" : "Approve launch policy"}</Button>
              {editing && <Button variant="ghost" onClick={() => setEditing(false)}>Cancel</Button>}
            </div>
          </div>
        )}
        {warnings.map((w) => <Alert key={w} tone="warning">{w}</Alert>)}
        {error && <Alert tone="error">{error}</Alert>}

        {view.requests.length > 0 && (
          <div>
            <div className="mb-2 text-sm font-medium">Client requests</div>
            <ul className="divide-y divide-slate-100 rounded-lg ring-1 ring-slate-200">
              {view.requests.map((r) => (
                <li key={r.id} className="space-y-1 px-3 py-2 text-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-medium">{r.label}: {r.site_name}</span>
                    <RequestStatus req={r} compact />
                  </div>
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-500">
                    <span>{formatDate(r.created_at)} · {r.requested_by_email}</span>
                    {r.plan_run_id && <Link className="underline" href={`/runs/${r.plan_run_id}`}>plan</Link>}
                    {r.run_id && <Link className="underline" href={`/runs/${r.run_id}`}>run</Link>}
                    {r.email && r.op === "site_add" && r.status === "succeeded" && <span>email: {r.email.sent ? "sent" : r.email.detail}</span>}
                    {r.closed && <span>closed</span>}
                  </div>
                  {(r.status === "failed" || r.status === "refused") && !r.closed && (
                    <div className="flex gap-2 pt-1">
                      <span className="text-xs text-slate-600">{r.message}</span>
                      <Button size="sm" variant="secondary" onClick={() => act(() => launchPolicyApi.retry(r.id))}><RotateCcw className="size-3.5" /> Retry</Button>
                      <Button size="sm" variant="ghost" onClick={() => act(() => launchPolicyApi.close(r.id, "closed from the deployment page"))}><X className="size-3.5" /> Close</Button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Card>
  );
}

/** Phase 21: the client's portal accounts (client admins and viewers), added by staff. */
export function PortalUsersCard({ clientId }: { clientId: string }) {
  const [users, setUsers] = useState<PortalUser[] | null>(null);
  const [form, setForm] = useState({ email: "", full_name: "", password: "", role: "client_admin" });
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = () => launchPolicyApi.users(clientId).then(setUsers).catch(() => setUsers([]));
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clientId]);

  async function invite() {
    setBusy(true);
    setError(null);
    try {
      await launchPolicyApi.invite(clientId, form);
      setForm({ email: "", full_name: "", password: "", role: "client_admin" });
      setOpen(false);
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not add the account");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader title="Client portal accounts" description="The client's own people. They see only this client's websites."
                  action={<Button size="sm" variant="secondary" onClick={() => setOpen(!open)}><UserPlus className="size-3.5" /> Add</Button>} />
      <div className="space-y-3 px-6 pb-6">
        {users?.length === 0 && <p className="text-sm text-slate-500">No portal accounts yet.</p>}
        {users?.map((u) => (
          <div key={u.id} className="flex items-center justify-between gap-2 text-sm">
            <div className="min-w-0">
              <div className="truncate font-medium">{u.full_name}</div>
              <div className="truncate text-xs text-slate-500">{u.email}</div>
            </div>
            <div className="flex items-center gap-1.5">
              <Badge tone={u.role === "client_admin" ? "violet" : "slate"}>{u.role === "client_admin" ? "Admin" : "Viewer"}</Badge>
              {!u.is_active && <Badge tone="red">Off</Badge>}
              <Button size="sm" variant="ghost" onClick={() => launchPolicyApi.setActive(clientId, u.id, !u.is_active).then(load)}>
                {u.is_active ? "Disable" : "Enable"}
              </Button>
            </div>
          </div>
        ))}
        {open && (
          <div className="space-y-3 rounded-lg bg-slate-50 p-3 ring-1 ring-slate-200">
            <Field label="Name"><Input value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} /></Field>
            <Field label="Email"><Input type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></Field>
            <Field label="Role">
              <Select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
                <option value="client_admin">Portal admin (launches websites)</option>
                <option value="client_viewer">Viewer</option>
              </Select>
            </Field>
            <Field label="First password" hint="12+ characters; they change it at first sign-in and set up 2FA (portal admins).">
              <Input type="password" autoComplete="new-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
            </Field>
            <Button size="sm" onClick={invite} loading={busy} disabled={!form.email || !form.full_name || form.password.length < 12}>Add account</Button>
          </div>
        )}
        {error && <Alert tone="error">{error}</Alert>}
      </div>
    </Card>
  );
}
