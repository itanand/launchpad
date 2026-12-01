"use client";

import { UserPlus } from "lucide-react";
import { useEffect, useState } from "react";

import { Alert, Badge, Button, Card, CardHeader, Field, Input, PageHeader, Spinner, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError } from "@/lib/api";
import { portalApi, type PortalUser } from "@/lib/portal";

export default function PortalUsers() {
  const me = useUser();
  const admin = me.role === "client_admin";
  const [users, setUsers] = useState<PortalUser[] | null>(null);
  const [form, setForm] = useState({ email: "", full_name: "", password: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = () => portalApi.users().then(setUsers).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load people"));
  useEffect(() => {
    load();
  }, []);

  async function invite() {
    setBusy(true);
    setError(null);
    try {
      await portalApi.invite(form);
      setForm({ email: "", full_name: "", password: "" });
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not add the person");
    } finally {
      setBusy(false);
    }
  }

  async function toggle(u: PortalUser) {
    try {
      await portalApi.setActive(u.id, !u.is_active);
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not change the account");
    }
  }

  return (
    <>
      <PageHeader title="People" description="Who in your organisation can see this portal. Viewers see the dashboard; portal admins can also launch and change websites." />
      {error && <Alert tone="error" className="mb-4">{error}</Alert>}
      <Card>
        <CardHeader title="Portal accounts" />
        {!users ? <div className="p-6"><Spinner /></div> : (
          <ul className="divide-y divide-slate-100">
            {users.map((u) => (
              <li key={u.id} className="flex flex-wrap items-center justify-between gap-3 px-6 py-3 text-sm">
                <div>
                  <div className="font-medium">{u.full_name} {u.id === me.id && <span className="text-xs text-slate-500">(you)</span>}</div>
                  <div className="text-xs text-slate-500">{u.email}{u.last_login_at ? ` · last signed in ${formatDate(u.last_login_at)}` : " · never signed in"}</div>
                </div>
                <div className="flex items-center gap-2">
                  <Badge tone={u.role === "client_admin" ? "violet" : "slate"}>{u.role === "client_admin" ? "Portal admin" : "Viewer"}</Badge>
                  {u.totp_enabled && <Badge tone="green">2FA</Badge>}
                  {!u.is_active && <Badge tone="red">Disabled</Badge>}
                  {admin && u.role === "client_viewer" && (
                    <Button size="sm" variant="secondary" onClick={() => toggle(u)}>{u.is_active ? "Disable" : "Enable"}</Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      {admin && (
        <Card className="mt-6 max-w-2xl space-y-4 p-6">
          <h3 className="font-semibold">Add a viewer</h3>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Name"><Input value={form.full_name} onChange={(e) => setForm({ ...form, full_name: e.target.value })} /></Field>
            <Field label="Email"><Input type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></Field>
          </div>
          <Field label="First password" hint="At least 12 characters. Share it with them safely; they choose a new one at first sign-in.">
            <Input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} autoComplete="new-password" />
          </Field>
          <Button onClick={invite} loading={busy} disabled={!form.email || !form.full_name || form.password.length < 12}><UserPlus className="size-4" /> Add viewer</Button>
          <p className="text-xs text-slate-500">To add another portal admin, ask your 8848 Digital team.</p>
        </Card>
      )}
    </>
  );
}
