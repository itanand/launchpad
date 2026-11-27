"use client";

import { ArrowLeft, CheckCircle2, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState, type FormEvent } from "react";

import { Logo } from "@/components/brand";
import { Alert, Button, Field, Input } from "@/components/ui";
import { ApiError, auth } from "@/lib/api";

function safeNext(next: string | null) {
  // Only allow internal redirects.
  return next && next.startsWith("/") && !next.startsWith("//") ? next : "/dashboard";
}

function GoogleIcon() {
  return (
    <svg viewBox="0 0 24 24" className="size-4" aria-hidden>
      <path fill="#4285F4" d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.4h6.5a5.5 5.5 0 0 1-2.4 3.6v3h3.9c2.2-2.1 3.5-5.1 3.5-8.7Z" />
      <path fill="#34A853" d="M12 24c3.2 0 6-1.1 7.9-2.9l-3.9-3c-1 .7-2.4 1.1-4 1.1-3.1 0-5.7-2.1-6.6-4.9h-4v3.1A12 12 0 0 0 12 24Z" />
      <path fill="#FBBC05" d="M5.4 14.3a7.2 7.2 0 0 1 0-4.6V6.6h-4a12 12 0 0 0 0 10.8l4-3.1Z" />
      <path fill="#EA4335" d="M12 4.8c1.7 0 3.3.6 4.6 1.8l3.4-3.4A12 12 0 0 0 1.4 6.6l4 3.1C6.3 6.9 8.9 4.8 12 4.8Z" />
    </svg>
  );
}

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const next = safeNext(params.get("next"));
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  // Two-factor step: after a correct password (token in memory) or after Google sign-in (token in a cookie).
  const [mfa, setMfa] = useState<{ token: string | null } | null>(params.get("step") === "2fa" ? { token: null } : null);
  const [google, setGoogle] = useState(false);
  const [error, setError] = useState<string | null>(params.get("error"));
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    auth.providers().then((p) => setGoogle(p.google)).catch(() => undefined);
  }, []);

  function done() {
    router.replace(next);
    router.refresh();
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const res = await auth.login(email, password);
      if (res.mfa_required) {
        setMfa({ token: res.mfa_token });
        setSubmitting(false);
        return;
      }
      done();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the server");
      setSubmitting(false);
    }
  }

  async function onCode(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      await auth.secondFactor(code.trim(), mfa?.token);
      done();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not reach the server");
      setCode("");
      setSubmitting(false);
    }
  }

  if (mfa) {
    return (
      <form onSubmit={onCode} className="space-y-5">
        <div className="flex items-start gap-3 rounded-lg border border-slate-200 bg-slate-50 p-4 text-sm text-slate-600">
          <ShieldCheck className="mt-0.5 size-5 shrink-0 text-slate-900" />
          <p>Enter the 6-digit code from your authenticator app. Lost your phone? Use one of your recovery codes.</p>
        </div>
        <Field label="Code" htmlFor="code">
          <Input id="code" inputMode="numeric" autoComplete="one-time-code" autoFocus required value={code}
            onChange={(e) => setCode(e.target.value)} placeholder="123456" maxLength={32} />
        </Field>
        {error && <Alert tone="error">{error}</Alert>}
        <Button type="submit" size="lg" loading={submitting} className="w-full">
          {submitting ? "Checking…" : "Verify"}
        </Button>
        <button type="button" className="w-full text-sm text-slate-500 hover:text-slate-900"
          onClick={() => { setMfa(null); setCode(""); setError(null); router.replace("/login"); }}>
          Start again
        </button>
      </form>
    );
  }

  return (
    <div className="space-y-5">
      {google && (
        <>
          <a href={auth.googleStartUrl(next)}
            className="flex h-11 w-full items-center justify-center gap-2.5 rounded-md border border-slate-300 bg-white text-sm font-medium text-slate-900 transition hover:bg-slate-50">
            <GoogleIcon /> Sign in with Google
          </a>
          <div className="flex items-center gap-3 text-xs text-slate-400">
            <span className="h-px flex-1 bg-slate-200" /> or with email <span className="h-px flex-1 bg-slate-200" />
          </div>
        </>
      )}
      <form onSubmit={onSubmit} className="space-y-5">
        <Field label="Email" htmlFor="email">
          <Input id="email" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@8848digital.com" />
        </Field>
        <Field label="Password" htmlFor="password">
          <Input id="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        {error && <Alert tone="error">{error}</Alert>}
        <Button type="submit" size="lg" loading={submitting} className="w-full">
          {submitting ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </div>
  );
}

export default function LoginPage() {
  return (
    <main className="grid min-h-screen lg:grid-cols-2">
      <div className="relative hidden overflow-hidden bg-slate-950 p-12 lg:flex lg:flex-col">
        <div className="bg-grid-dark absolute inset-0 [mask-image:radial-gradient(ellipse_at_top_left,black,transparent_75%)]" />
        <div className="absolute -top-40 -left-40 size-[32rem] rounded-full bg-white/[0.05] blur-3xl" />
        <Link href="/" className="relative">
          <Logo dark />
        </Link>
        <div className="relative mt-auto max-w-md">
          <h2 className="text-3xl font-semibold tracking-tight text-white">From the first client call to a monitored production site.</h2>
          <ul className="mt-8 space-y-3 text-slate-300">
            {["Size, price and build the servers in the client’s cloud", "Install Frappe/ERPNext behind an approval gate", "Monitoring, backups, alerts and incidents", "A full audit trail for every action"].map((t) => (
              <li key={t} className="flex items-center gap-3">
                <CheckCircle2 className="size-5 text-white" /> {t}
              </li>
            ))}
          </ul>
        </div>
        <p className="relative mt-16 text-sm text-slate-500">8848 Digital LLP · Internal use only</p>
      </div>

      <div className="flex flex-col justify-center px-6 py-12 sm:px-16">
        <div className="mx-auto w-full max-w-sm animate-fade-in">
          <Link href="/" className="mb-10 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
            <ArrowLeft className="size-4" /> Back
          </Link>
          <div className="mb-8 lg:hidden">
            <Logo />
          </div>
          <h1 className="text-2xl font-semibold tracking-tight">Welcome back</h1>
          <p className="mt-1 mb-8 text-slate-500">Sign in with your 8848 Digital account</p>
          <Suspense>
            <LoginForm />
          </Suspense>
        </div>
      </div>
    </main>
  );
}
