"use client";

import { Building2, KeyRound, LogOut, Smartphone, UserPlus, Users } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Alert, Badge, Button, Card, CardHeader, EmptyState, Field, Input, PageHeader, Select, Spinner, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, clientsApi, usersApi } from "@/lib/api";
import { isClientRole, type Client, type User, type UserRole } from "@/lib/types";

const MIN_PASSWORD = 12;

function message(e: unknown, fallback: string) {
  return e instanceof ApiError ? e.message : fallback;
}

function NewUserForm({ onCreated }: { onCreated: (u: User) => void }) {
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<UserRole>("engineer");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const tooShort = password.length > 0 && password.length < MIN_PASSWORD;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      const user = await usersApi.create({ email: email.trim(), full_name: fullName.trim(), password, role });
      onCreated(user);
      setEmail("");
      setFullName("");
      setPassword("");
      setRole("engineer");
    } catch (err) {
      setError(message(err, "Could not create the user"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card className="mb-6">
      <CardHeader
        title="Add a user"
        description="Share the temporary password with them directly (not by email). They choose their own at first sign-in. With Google sign-in on, they can also sign in with their company Google account."
      />
      <form onSubmit={submit} className="grid gap-4 px-6 py-5 md:grid-cols-2">
        <Field label="Full name" htmlFor="u-name">
          <Input id="u-name" value={fullName} onChange={(e) => setFullName(e.target.value)} required maxLength={255} />
        </Field>
        <Field label="Email" htmlFor="u-email">
          <Input id="u-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoComplete="off" />
        </Field>
        <Field label="Temporary password" htmlFor="u-pass" hint={`At least ${MIN_PASSWORD} characters. They must change it at first sign-in.`} error={tooShort ? `At least ${MIN_PASSWORD} characters` : undefined}>
          <Input id="u-pass" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={MIN_PASSWORD} autoComplete="new-password" invalid={tooShort} />
        </Field>
        <Field label="Role" htmlFor="u-role" hint={role === "admin" ? "Admins see every client, manage users and settings, see the audit log and approve production runs. They must set up two-factor sign-in." : "Engineers see only the clients you assign them (Clients button, after adding) and the clients they create."}>
          <Select id="u-role" value={role} onChange={(e) => setRole(e.target.value as UserRole)}>
            <option value="engineer">Engineer</option>
            <option value="admin">Admin</option>
          </Select>
        </Field>
        {error && <Alert tone="error" className="md:col-span-2">{error}</Alert>}
        <div className="md:col-span-2">
          <Button type="submit" loading={saving} disabled={tooShort}>
            <UserPlus className="size-4" /> Add user
          </Button>
        </div>
      </form>
    </Card>
  );
}

function ClientAccessEditor({ user, clients, onClose }: { user: User; clients: Client[]; onClose: () => void }) {
  const [selected, setSelected] = useState<Set<string> | null>(null);
  const [filter, setFilter] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    usersApi.clientAccess(user.id).then((a) => setSelected(new Set(a.client_ids))).catch((e) => setError(message(e, "Could not load access")));
  }, [user.id]);

  if (user.role === "admin") {
    return <p className="mt-3 text-sm text-slate-500">Admins see every client. Change the role to engineer to limit access.</p>;
  }
  if (!selected) return error ? <Alert tone="error" className="mt-3">{error}</Alert> : <div className="mt-3"><Spinner /></div>;

  const q = filter.toLowerCase();
  const shown = clients.filter((c) => !q || c.name.toLowerCase().includes(q) || c.code.includes(q));
  const toggle = (id: string) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSelected(next);
    setSaved(false);
  };

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const res = await usersApi.setClientAccess(user.id, [...(selected ?? [])]);
      setSelected(new Set(res.client_ids));
      setSaved(true);
    } catch (e) {
      setError(message(e, "Could not save access"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="mt-3 rounded-lg border border-slate-200 p-4">
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <span className="text-sm font-medium text-slate-900">Clients {user.full_name} can see ({selected.size} of {clients.length})</span>
        <Input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Filter" className="ml-auto w-48" aria-label="Filter clients" />
        <Button variant="ghost" size="sm" onClick={() => { setSelected(new Set(clients.map((c) => c.id))); setSaved(false); }}>All</Button>
        <Button variant="ghost" size="sm" onClick={() => { setSelected(new Set()); setSaved(false); }}>None</Button>
      </div>
      {clients.length === 0 ? (
        <p className="text-sm text-slate-500">No clients yet.</p>
      ) : (
        <ul className="grid max-h-64 gap-1 overflow-y-auto sm:grid-cols-2 lg:grid-cols-3">
          {shown.map((c) => (
            <li key={c.id}>
              <label className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-sm hover:bg-slate-50">
                <input type="checkbox" checked={selected.has(c.id)} onChange={() => toggle(c.id)} className="size-4 rounded border-slate-300" />
                <span className="truncate">{c.name}</span>
              </label>
            </li>
          ))}
        </ul>
      )}
      {error && <Alert tone="error" className="mt-3">{error}</Alert>}
      <div className="mt-3 flex items-center gap-2">
        <Button size="sm" loading={saving} onClick={save}>Save access</Button>
        <Button variant="ghost" size="sm" onClick={onClose}>Close</Button>
        {saved && <span className="text-sm text-green-700">Saved. It applies from their next request.</span>}
      </div>
    </div>
  );
}

function UserRow({ user, isMe, clients, onChanged }: { user: User; isMe: boolean; clients: Client[]; onChanged: (u: User) => void }) {
  const [access, setAccess] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [resetting, setResetting] = useState(false);
  const [password, setPassword] = useState("");
  const [done, setDone] = useState<string | null>(null);

  async function update(data: Parameters<typeof usersApi.update>[1], ok: string) {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      onChanged(await usersApi.update(user.id, data));
      setDone(ok);
      return true;
    } catch (err) {
      setError(message(err, "Could not update the user"));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function resetTwoFactor() {
    const extra = user.role === "admin" ? " and must set it up again at next sign-in" : "";
    if (!confirm(`Turn off two-factor sign-in for ${user.email}? Use this when they lost their phone. They are signed out everywhere${extra}.`)) return;
    setBusy(true);
    setError(null);
    try {
      onChanged(await usersApi.resetTwoFactor(user.id));
      setDone("Two-factor sign-in reset");
    } catch (err) {
      setError(message(err, "Could not reset two-factor sign-in"));
    } finally {
      setBusy(false);
    }
  }

  async function signOutEverywhere() {
    if (!confirm(`Sign ${user.email} out on every device?`)) return;
    setBusy(true);
    setError(null);
    try {
      const res = await usersApi.revokeSessions(user.id);
      setDone(`Signed out of ${res.signed_out} session${res.signed_out === 1 ? "" : "s"}`);
    } catch (err) {
      setError(message(err, "Could not sign the user out"));
    } finally {
      setBusy(false);
    }
  }

  async function resetPassword(e: React.FormEvent) {
    e.preventDefault();
    if (await update({ password }, "Password set. They were signed out and must change it at next sign-in")) {
      setPassword("");
      setResetting(false);
    }
  }

  return (
    <li className="px-6 py-4">
      <div className="flex flex-wrap items-center gap-4">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="font-medium text-slate-900">{user.full_name}</span>
            {isMe && <Badge tone="slate">You</Badge>}
            {!user.is_active && <Badge tone="red">Disabled</Badge>}
            {user.totp_enabled ? <Badge tone="green">2FA</Badge> : user.role === "admin" ? <Badge tone="amber">2FA not set up</Badge> : null}
            {user.must_change_password && <Badge tone="amber">Must change password</Badge>}
          </div>
          <div className="truncate text-sm text-slate-500">{user.email}</div>
          <div className="text-xs text-slate-400">
            Last login: {user.last_login_at ? formatDate(user.last_login_at) : "never"} · Added {formatDate(user.created_at)}
          </div>
        </div>
        <Select
          value={user.role}
          disabled={busy}
          onChange={(e) => update({ role: e.target.value as UserRole }, "Role changed")}
          className="w-auto"
          aria-label={`Role for ${user.email}`}
        >
          {isClientRole(user.role) ? (
            <>
              <option value="client_admin">Portal admin</option>
              <option value="client_viewer">Portal viewer</option>
            </>
          ) : (
            <>
              <option value="engineer">Engineer</option>
              <option value="admin">Admin</option>
            </>
          )}
        </Select>
        {!isClientRole(user.role) && (
          <Button variant="secondary" size="sm" disabled={busy} onClick={() => setAccess(!access)} title="Which clients this user can see">
            <Building2 className="size-4" /> Clients
          </Button>
        )}
        <Button variant="secondary" size="sm" disabled={busy} onClick={() => { setResetting(!resetting); setDone(null); }}>
          <KeyRound className="size-4" /> Reset password
        </Button>
        {user.totp_enabled && (
          <Button variant="secondary" size="sm" disabled={busy} onClick={resetTwoFactor} title="For a lost phone">
            <Smartphone className="size-4" /> Reset 2FA
          </Button>
        )}
        <Button variant="secondary" size="sm" disabled={busy || isMe} onClick={signOutEverywhere}
          title={isMe ? "Use Your account to sign out your own devices" : "Sign out on every device"}>
          <LogOut className="size-4" /> Sign out
        </Button>
        {user.is_active ? (
          <Button
            variant="danger"
            size="sm"
            disabled={busy || isMe}
            title={isMe ? "You can't disable your own account" : undefined}
            onClick={() => {
              if (confirm(`Disable ${user.email}? They are signed out at once and can't log in until re-enabled.`)) {
                update({ is_active: false }, "User disabled");
              }
            }}
          >
            Disable
          </Button>
        ) : (
          <Button variant="secondary" size="sm" disabled={busy} onClick={() => update({ is_active: true }, "User enabled")}>
            Enable
          </Button>
        )}
      </div>
      {resetting && (
        <form onSubmit={resetPassword} className="mt-3 flex flex-wrap items-end gap-3">
          <Field label="New password" htmlFor={`pw-${user.id}`} hint={`At least ${MIN_PASSWORD} characters.`} className="w-72">
            <Input id={`pw-${user.id}`} type="password" value={password} onChange={(e) => setPassword(e.target.value)} minLength={MIN_PASSWORD} required autoComplete="new-password" />
          </Field>
          <Button type="submit" size="sm" loading={busy} disabled={password.length < MIN_PASSWORD} className="mb-6">
            Save password
          </Button>
        </form>
      )}
      {access && <ClientAccessEditor user={user} clients={clients} onClose={() => setAccess(false)} />}
      {error && <Alert tone="error" className="mt-3">{error}</Alert>}
      {done && <p className="mt-2 text-sm text-green-700">{done}.</p>}
    </li>
  );
}

export default function UsersPage() {
  const me = useUser();
  const [users, setUsers] = useState<User[] | null>(null);
  const [clients, setClients] = useState<Client[]>([]);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    usersApi
      .list()
      .then(setUsers)
      .catch((e) => setError(message(e, "Could not load users")));
    clientsApi.list().then(setClients).catch(() => undefined);
  }, []);
  useEffect(() => {
    if (me.role === "admin") load();
  }, [me.role, load]);

  if (me.role !== "admin") return <Alert tone="error" title="Admins only">Only admins can manage users.</Alert>;
  if (error) return <Alert tone="error">{error}</Alert>;

  const replace = (u: User) => setUsers((list) => (list ?? []).map((x) => (x.id === u.id ? u : x)));

  return (
    <>
      <PageHeader title="Users" description="Who can sign in to Launchpad, with which role, and which clients engineers can see. Every change is recorded in the audit log." />
      <NewUserForm onCreated={(u) => setUsers((list) => [...(list ?? []), u])} />
      {!users ? (
        <Spinner />
      ) : users.length === 0 ? (
        <Card>
          <EmptyState icon={Users} title="No users" description="Add the first one above." />
        </Card>
      ) : (
        <Card className="overflow-hidden">
          <CardHeader title={`${users.length} user${users.length === 1 ? "" : "s"}`} />
          <ul className="divide-y divide-slate-100">
            {users.map((u) => (
              <UserRow key={u.id} user={u} isMe={u.id === me.id} clients={clients} onChanged={replace} />
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}
