"use client";

import { KeyRound, LogOut, Monitor, ShieldCheck, Smartphone } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { Alert, Badge, Button, Card, CardHeader, Field, Input, PageHeader, Spinner, formatDate } from "@/components/ui";
import { useReloadUser, useUser } from "@/components/UserProvider";
import { ApiError, auth } from "@/lib/api";
import type { TotpSetup, UserSessionInfo } from "@/lib/types";

const MIN_PASSWORD = 12;

function message(e: unknown, fallback: string) {
  return e instanceof ApiError ? e.message : fallback;
}

function PasswordCard({ forced, onChanged }: { forced: boolean; onChanged: () => void }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  const tooShort = next.length > 0 && next.length < MIN_PASSWORD;
  const mismatch = confirm.length > 0 && confirm !== next;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      await auth.changePassword(current, next);
      setCurrent("");
      setNext("");
      setConfirm("");
      setDone(true);
      onChanged();
    } catch (err) {
      setError(message(err, "Could not change the password"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card className="mb-6">
      <CardHeader
        title={<span className="flex items-center gap-2"><KeyRound className="size-4" /> Password</span>}
        description={forced
          ? "An admin set your password. Choose your own before you continue."
          : "Changing it signs you out on every other device."}
      />
      <form onSubmit={submit} className="grid gap-4 px-6 py-5 md:grid-cols-3">
        <Field label="Current password" htmlFor="pw-current">
          <Input id="pw-current" type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} />
        </Field>
        <Field label="New password" htmlFor="pw-new" hint={`At least ${MIN_PASSWORD} characters.`} error={tooShort ? `At least ${MIN_PASSWORD} characters` : undefined}>
          <Input id="pw-new" type="password" autoComplete="new-password" required minLength={MIN_PASSWORD} value={next} onChange={(e) => setNext(e.target.value)} invalid={tooShort} />
        </Field>
        <Field label="Repeat new password" htmlFor="pw-confirm" error={mismatch ? "Doesn't match" : undefined}>
          <Input id="pw-confirm" type="password" autoComplete="new-password" required value={confirm} onChange={(e) => setConfirm(e.target.value)} invalid={mismatch} />
        </Field>
        {error && <Alert tone="error" className="md:col-span-3">{error}</Alert>}
        {done && <Alert tone="success" className="md:col-span-3">Password changed. Other devices were signed out.</Alert>}
        <div className="md:col-span-3">
          <Button type="submit" loading={saving} disabled={tooShort || mismatch || !next || next !== confirm}>Change password</Button>
        </div>
      </form>
    </Card>
  );
}

function RecoveryCodes({ codes, onDone }: { codes: string[]; onDone: () => void }) {
  return (
    <div className="space-y-3">
      <Alert tone="warning" title="Save your recovery codes now">
        Each code signs you in once if you lose your phone. They won&apos;t be shown again. Keep them in your password manager.
      </Alert>
      <ul className="grid grid-cols-2 gap-2 rounded-lg border border-slate-200 bg-slate-50 p-4 font-mono text-sm sm:grid-cols-5">
        {codes.map((c) => <li key={c}>{c}</li>)}
      </ul>
      <div className="flex gap-2">
        <Button variant="secondary" size="sm" onClick={() => navigator.clipboard?.writeText(codes.join("\n"))}>Copy</Button>
        <Button size="sm" onClick={onDone}>I&apos;ve saved them</Button>
      </div>
    </div>
  );
}

function TwoFactorCard({ onChanged }: { onChanged: () => void }) {
  const user = useUser();
  const [setup, setSetup] = useState<TotpSetup | null>(null);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [mode, setMode] = useState<"idle" | "disable" | "regen">("idle");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(fn: () => Promise<void>, fallback: string) {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(message(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  const start = () => run(async () => { setSetup(await auth.totpSetup()); setCode(""); }, "Could not start the setup");
  const enable = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      const res = await auth.totpEnable(code.trim());
      setCodes(res.recovery_codes);
      setSetup(null);
      setCode("");
    }, "Could not turn on two-factor sign-in");
  };
  const regen = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      const res = await auth.recoveryCodes(code.trim());
      setCodes(res.recovery_codes);
      setMode("idle");
      setCode("");
    }, "Could not create new recovery codes");
  };
  const disable = (e: React.FormEvent) => {
    e.preventDefault();
    run(async () => {
      await auth.totpDisable(password, code.trim());
      setMode("idle");
      setCode("");
      setPassword("");
      onChanged();
    }, "Could not turn off two-factor sign-in");
  };

  return (
    <Card className="mb-6">
      <CardHeader
        title={<span className="flex items-center gap-2"><Smartphone className="size-4" /> Two-factor sign-in</span>}
        description={user.two_factor_required
          ? "Required for admins: a 6-digit code from an authenticator app at every sign-in."
          : "A 6-digit code from an authenticator app at every sign-in (Google Authenticator, Microsoft Authenticator, 1Password…)."}
        action={user.totp_enabled ? <Badge tone="green" dot>On</Badge> : <Badge tone={user.two_factor_required ? "amber" : "slate"}>Off</Badge>}
      />
      <div className="space-y-4 px-6 py-5">
        {codes ? (
          <RecoveryCodes codes={codes} onDone={() => { setCodes(null); onChanged(); }} />
        ) : !user.totp_enabled ? (
          setup ? (
            <form onSubmit={enable} className="grid gap-6 md:grid-cols-[auto_1fr]">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={`data:image/svg+xml;utf8,${encodeURIComponent(setup.qr_svg)}`} alt="QR code for your authenticator app" className="size-48 rounded-lg border border-slate-200" />
              <div className="space-y-4">
                <ol className="list-decimal space-y-1 pl-5 text-sm text-slate-600">
                  <li>Open your authenticator app and scan the QR code.</li>
                  <li>Can&apos;t scan? Enter this key: <code className="break-all rounded bg-slate-100 px-1.5 py-0.5 font-mono text-xs text-slate-900">{setup.secret}</code></li>
                  <li>Type the 6-digit code the app shows.</li>
                </ol>
                <Field label="Code from the app" htmlFor="totp-code" className="max-w-xs">
                  <Input id="totp-code" inputMode="numeric" autoComplete="one-time-code" required value={code} onChange={(e) => setCode(e.target.value)} placeholder="123456" maxLength={8} />
                </Field>
                <div className="flex gap-2">
                  <Button type="submit" loading={busy}>Turn on</Button>
                  <Button type="button" variant="ghost" onClick={() => setSetup(null)}>Cancel</Button>
                </div>
              </div>
            </form>
          ) : (
            <Button onClick={start} loading={busy}><ShieldCheck className="size-4" /> Set up two-factor sign-in</Button>
          )
        ) : mode === "regen" ? (
          <form onSubmit={regen} className="flex flex-wrap items-end gap-3">
            <Field label="Current code from the app" htmlFor="regen-code" className="w-56">
              <Input id="regen-code" inputMode="numeric" required value={code} onChange={(e) => setCode(e.target.value)} maxLength={8} />
            </Field>
            <Button type="submit" loading={busy} className="mb-0.5">Create new codes</Button>
            <Button type="button" variant="ghost" onClick={() => setMode("idle")} className="mb-0.5">Cancel</Button>
          </form>
        ) : mode === "disable" ? (
          <form onSubmit={disable} className="flex flex-wrap items-end gap-3">
            <Field label="Password" htmlFor="dis-pw" className="w-56">
              <Input id="dis-pw" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
            <Field label="Code (or a recovery code)" htmlFor="dis-code" className="w-56">
              <Input id="dis-code" required value={code} onChange={(e) => setCode(e.target.value)} maxLength={32} />
            </Field>
            <Button type="submit" variant="danger" loading={busy} className="mb-0.5">Turn off</Button>
            <Button type="button" variant="ghost" onClick={() => setMode("idle")} className="mb-0.5">Cancel</Button>
          </form>
        ) : (
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" size="sm" onClick={() => { setMode("regen"); setCode(""); }}>New recovery codes</Button>
            {!user.two_factor_required && (
              <Button variant="danger" size="sm" onClick={() => { setMode("disable"); setCode(""); }}>Turn off</Button>
            )}
          </div>
        )}
        {error && <Alert tone="error">{error}</Alert>}
      </div>
    </Card>
  );
}

function describeAgent(ua: string | null) {
  if (!ua) return "Unknown device";
  const browser = /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome" : /Firefox\//.test(ua) ? "Firefox" : /Safari\//.test(ua) ? "Safari" : /curl|python|httpx/i.test(ua) ? "API client" : "Browser";
  const os = /Windows/.test(ua) ? "Windows" : /Mac OS X/.test(ua) ? "macOS" : /Android/.test(ua) ? "Android" : /iPhone|iPad/.test(ua) ? "iOS" : /Linux/.test(ua) ? "Linux" : "";
  return os ? `${browser} on ${os}` : browser;
}

function SessionsCard() {
  const router = useRouter();
  const [rows, setRows] = useState<UserSessionInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    auth.sessions().then(setRows).catch((e) => setError(message(e, "Could not load sessions")));
  }, []);
  useEffect(load, [load]);

  async function revoke(id: string) {
    setBusy(true);
    try {
      await auth.revokeSession(id);
      load();
    } catch (e) {
      setError(message(e, "Could not sign out that session"));
    } finally {
      setBusy(false);
    }
  }

  async function everywhere(includeCurrent: boolean) {
    const text = includeCurrent ? "Sign out on every device, including this one?" : "Sign out on every other device?";
    if (!confirm(text)) return;
    setBusy(true);
    try {
      await auth.revokeAll(includeCurrent);
      if (includeCurrent) {
        router.replace("/login");
        return;
      }
      load();
    } catch (e) {
      setError(message(e, "Could not sign out"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card className="overflow-hidden">
      <CardHeader
        title={<span className="flex items-center gap-2"><Monitor className="size-4" /> Where you&apos;re signed in</span>}
        description="Sign out a device you don't recognise, then change your password."
        action={
          <div className="flex gap-2">
            <Button variant="secondary" size="sm" disabled={busy || !rows || rows.length < 2} onClick={() => everywhere(false)}>Sign out other devices</Button>
            <Button variant="danger" size="sm" disabled={busy} onClick={() => everywhere(true)}><LogOut className="size-4" /> Sign out everywhere</Button>
          </div>
        }
      />
      {error && <Alert tone="error" className="mx-6 my-3">{error}</Alert>}
      {!rows ? (
        <div className="px-6 py-5"><Spinner /></div>
      ) : (
        <ul className="divide-y divide-slate-100">
          {rows.map((s) => (
            <li key={s.id} className="flex flex-wrap items-center gap-4 px-6 py-3.5">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2 text-sm font-medium text-slate-900">
                  {describeAgent(s.user_agent)}
                  {s.current && <Badge tone="green">This device</Badge>}
                  <Badge tone="slate">{s.auth_method === "google" ? "Google" : "Password"}{s.mfa ? " + 2FA" : ""}</Badge>
                </div>
                <div className="text-xs text-slate-500">
                  {s.ip_address ?? "unknown IP"} · signed in {formatDate(s.created_at)} · last active {formatDate(s.last_seen_at)}
                </div>
              </div>
              {!s.current && <Button variant="ghost" size="sm" disabled={busy} onClick={() => revoke(s.id)}>Sign out</Button>}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export default function AccountPage() {
  const user = useUser();
  const reload = useReloadUser();
  const router = useRouter();
  const step = user.setup_required;

  async function changed() {
    await reload();
  }

  return (
    <>
      <PageHeader title="Your account" description={`${user.full_name} · ${user.email} · ${user.role}`} />
      {step && (
        <Alert tone="warning" title="Finish setting up your account" className="mb-6">
          {step === "password"
            ? "Choose your own password to continue."
            : "Admins must use two-factor sign-in. Set it up below to continue."}
        </Alert>
      )}
      <PasswordCard forced={step === "password"} onChanged={changed} />
      {step !== "password" && <TwoFactorCard onChanged={changed} />}
      {!step && <SessionsCard />}
      {!step && user.client_ids !== null && (
        <p className="mt-6 text-sm text-slate-500">
          You can see {user.client_ids.length} client{user.client_ids.length === 1 ? "" : "s"}. Ask an admin to change your access.
        </p>
      )}
      {!step && (
        <div className="mt-6">
          <Button variant="ghost" size="sm" onClick={() => router.push("/dashboard")}>Back to the overview</Button>
        </div>
      )}
    </>
  );
}
