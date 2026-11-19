"use client";

import { KeyRound, UserPlus, Users } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Alert, Badge, Button, Card, CardHeader, EmptyState, Field, Input, PageHeader, Select, Spinner, formatDate } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError, usersApi } from "@/lib/api";
import type { User, UserRole } from "@/lib/types";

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
        description="Share the password with them directly (not by email). They can't change it themselves yet, so an admin resets it when needed."
      />
      <form onSubmit={submit} className="grid gap-4 px-6 py-5 md:grid-cols-2">
        <Field label="Full name" htmlFor="u-name">
          <Input id="u-name" value={fullName} onChange={(e) => setFullName(e.target.value)} required maxLength={255} />
        </Field>
        <Field label="Email" htmlFor="u-email">
          <Input id="u-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoComplete="off" />
        </Field>
        <Field label="Password" htmlFor="u-pass" hint={`At least ${MIN_PASSWORD} characters.`} error={tooShort ? `At least ${MIN_PASSWORD} characters` : undefined}>
          <Input id="u-pass" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required minLength={MIN_PASSWORD} autoComplete="new-password" invalid={tooShort} />
        </Field>
        <Field label="Role" htmlFor="u-role" hint={role === "admin" ? "Admins manage users and settings, see the audit log and approve production runs." : "Engineers create clients and deployments and run preflight, plan and install."}>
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

function UserRow({ user, isMe, onChanged }: { user: User; isMe: boolean; onChanged: (u: User) => void }) {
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

  async function resetPassword(e: React.FormEvent) {
    e.preventDefault();
    if (await update({ password }, "Password changed")) {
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
          <option value="engineer">Engineer</option>
          <option value="admin">Admin</option>
        </Select>
        <Button variant="secondary" size="sm" disabled={busy} onClick={() => { setResetting(!resetting); setDone(null); }}>
          <KeyRound className="size-4" /> Reset password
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
      {error && <Alert tone="error" className="mt-3">{error}</Alert>}
      {done && <p className="mt-2 text-sm text-green-700">{done}.</p>}
    </li>
  );
}

export default function UsersPage() {
  const me = useUser();
  const [users, setUsers] = useState<User[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    usersApi
      .list()
      .then(setUsers)
      .catch((e) => setError(message(e, "Could not load users")));
  }, []);
  useEffect(() => {
    if (me.role === "admin") load();
  }, [me.role, load]);

  if (me.role !== "admin") return <Alert tone="error" title="Admins only">Only admins can manage users.</Alert>;
  if (error) return <Alert tone="error">{error}</Alert>;

  const replace = (u: User) => setUsers((list) => (list ?? []).map((x) => (x.id === u.id ? u : x)));

  return (
    <>
      <PageHeader title="Users" description="Who can sign in to Launchpad, and with which role. Every change is recorded in the audit log." />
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
              <UserRow key={u.id} user={u} isMe={u.id === me.id} onChanged={replace} />
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}
