"use client";

import {
  ArrowLeft,
  ArrowRight,
  Check,
  CloudUpload,
  Database,
  Download,
  FileUp,
  Globe,
  Layers,
  Lock,
  Plus,
  RotateCcw,
  Save,
  Server as ServerIcon,
  Trash2,
} from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { TIER_INFO, TierDiagram } from "@/components/TierDiagram";
import { Alert, Badge, Button, Card, Field, Input, Kbd, Select, Spinner, Toggle, cx } from "@/components/ui";
import { ApiError, clientsApi, deploymentsApi, iacApi, intakesApi, inventoryApi } from "@/lib/api";
import type { BackupFrequency, Client, Environment, Issue, Meta, ServerRole, Tier, ValidationResult } from "@/lib/types";

/* ------------------------------------------------------------------ form model */

type ServerForm = {
  key: string;
  hostname: string;
  public_ip: string;
  private_ip: string;
  ssh_port: string;
  ssh_user: string;
  roles: ServerRole[];
  vcpu: string;
  ram_gb: string;
  disk_gb: string;
  environment: Environment;
};

type CustomApp = { key: string; name: string; repo: string; branch: string };

type Form = {
  client_id: string;
  name: string;
  site_name: string;
  frappe_version: string;
  erpnext: boolean;
  payments: boolean;
  hrms: boolean;
  custom: CustomApp[];
  ssl_enabled: boolean;
  ssl_email: string;
  backup_enabled: boolean;
  frequency: BackupFrequency;
  retention_days: string;
  local_retention_days: string;
  s3_bucket: string;
  s3_region: string;
  s3_endpoint_url: string;
  s3_prefix: string;
  s3_access_key_id: string;
  s3_secret_access_key: string;
  tier: Tier | null;
  environment: Environment;
  servers: ServerForm[];
};

const ROLES: { role: ServerRole; label: string; icon: React.ComponentType<{ className?: string }> }[] = [
  { role: "web", label: "Web", icon: Lock },
  { role: "app", label: "App", icon: Layers },
  { role: "db", label: "DB", icon: Database },
];

const LAYOUT: Record<Tier, ServerRole[][]> = {
  1: [["web", "app", "db"]],
  2: [["web", "app"], ["db"]],
  3: [["web"], ["app"], ["db"]],
};

let keySeq = 0;
const newKey = () => `k${++keySeq}`;

function blankServer(roles: ServerRole[], environment: Environment, sshUser = "ubuntu"): ServerForm {
  return { key: newKey(), hostname: "", public_ip: "", private_ip: "", ssh_port: "22", ssh_user: sshUser, roles, vcpu: "", ram_gb: "", disk_gb: "", environment };
}

const emptyForm = (clientId: string): Form => ({
  client_id: clientId,
  name: "",
  site_name: "",
  frappe_version: "version-15",
  erpnext: true,
  payments: false,
  hrms: false,
  custom: [],
  ssl_enabled: true,
  ssl_email: "",
  backup_enabled: true,
  frequency: "daily",
  retention_days: "30",
  local_retention_days: "7",
  s3_bucket: "",
  s3_region: "",
  s3_endpoint_url: "",
  s3_prefix: "",
  s3_access_key_id: "",
  s3_secret_access_key: "",
  tier: null,
  environment: "staging",
  servers: [],
});

const num = (s: string) => (s.trim() === "" ? undefined : Number(s));
const opt = (s: string) => (s.trim() === "" ? null : s.trim());

function toPayload(f: Form) {
  return {
    client_id: f.client_id,
    name: f.name,
    site_name: f.site_name,
    frappe_version: f.frappe_version,
    apps: [
      ...(f.erpnext ? [{ name: "erpnext" }] : []),
      ...(f.payments ? [{ name: "payments" }] : []),
      ...(f.hrms ? [{ name: "hrms" }] : []),
      ...f.custom.map((c) => ({ name: c.name, repo: opt(c.repo), branch: opt(c.branch) })),
    ],
    ssl_enabled: f.ssl_enabled,
    ssl_email: opt(f.ssl_email),
    backup: {
      enabled: f.backup_enabled,
      frequency: f.frequency,
      retention_days: num(f.retention_days),
      local_retention_days: num(f.local_retention_days),
      s3_bucket: opt(f.s3_bucket),
      s3_region: opt(f.s3_region),
      s3_endpoint_url: opt(f.s3_endpoint_url),
      s3_prefix: opt(f.s3_prefix),
    },
    tier: f.tier,
    servers: f.servers.map((s) => ({
      hostname: s.hostname,
      public_ip: opt(s.public_ip),
      private_ip: opt(s.private_ip),
      ssh_port: num(s.ssh_port),
      ssh_user: s.ssh_user,
      roles: s.roles,
      vcpu: num(s.vcpu),
      ram_gb: num(s.ram_gb),
      disk_gb: num(s.disk_gb),
      environment: s.environment,
    })),
    backup_credentials:
      f.backup_enabled && (f.s3_access_key_id || f.s3_secret_access_key)
        ? { access_key_id: f.s3_access_key_id, secret_access_key: f.s3_secret_access_key }
        : undefined,
  };
}

/** Merge a parsed YAML/CSV upload into the form. */
function fromUpload(f: Form, data: Record<string, unknown>): Form {
  const out = { ...f };
  const str = (v: unknown) => (v === undefined || v === null ? "" : String(v));
  if (typeof data.name === "string") out.name = data.name;
  if (typeof data.site_name === "string") out.site_name = data.site_name;
  if (typeof data.frappe_version === "string") out.frappe_version = data.frappe_version;
  if (typeof data.ssl_enabled === "boolean") out.ssl_enabled = data.ssl_enabled;
  if (typeof data.ssl_email === "string") out.ssl_email = data.ssl_email;
  if ([1, 2, 3].includes(Number(data.tier))) out.tier = Number(data.tier) as Tier;
  if (Array.isArray(data.apps)) {
    const apps = data.apps as { name?: string; repo?: string; branch?: string }[];
    const names = apps.map((a) => String(a?.name ?? "").toLowerCase());
    out.erpnext = names.includes("erpnext");
    out.payments = names.includes("payments");
    out.hrms = names.includes("hrms");
    out.custom = apps
      .filter((a) => !["erpnext", "payments", "hrms"].includes(String(a?.name ?? "").toLowerCase()))
      .map((a) => ({ key: newKey(), name: str(a?.name), repo: str(a?.repo), branch: str(a?.branch) }));
  }
  if (data.backup && typeof data.backup === "object") {
    const b = data.backup as Record<string, unknown>;
    if (typeof b.enabled === "boolean") out.backup_enabled = b.enabled;
    if (typeof b.frequency === "string") out.frequency = b.frequency as BackupFrequency;
    if (b.retention_days !== undefined) out.retention_days = str(b.retention_days);
    if (b.local_retention_days !== undefined) out.local_retention_days = str(b.local_retention_days);
    out.s3_bucket = str(b.s3_bucket) || out.s3_bucket;
    out.s3_region = str(b.s3_region) || out.s3_region;
    out.s3_endpoint_url = str(b.s3_endpoint_url) || out.s3_endpoint_url;
    out.s3_prefix = str(b.s3_prefix) || out.s3_prefix;
  }
  if (Array.isArray(data.servers)) {
    out.servers = (data.servers as Record<string, unknown>[]).map((s) => ({
      key: newKey(),
      hostname: str(s.hostname),
      public_ip: str(s.public_ip),
      private_ip: str(s.private_ip),
      ssh_port: str(s.ssh_port) || "22",
      ssh_user: str(s.ssh_user) || "ubuntu",
      roles: (Array.isArray(s.roles) ? s.roles : []).map((r) => String(r).toLowerCase()) as ServerRole[],
      vcpu: str(s.vcpu),
      ram_gb: str(s.ram_gb),
      disk_gb: str(s.disk_gb),
      environment: (str(s.environment) || f.environment) as Environment,
    }));
    const envs = new Set(out.servers.map((s) => s.environment));
    if (envs.size === 1) out.environment = [...envs][0];
  }
  return out;
}

/* ------------------------------------------------------------------ issues */

const STEPS = [
  { title: "Site & apps", match: (loc: string) => !loc.startsWith("servers") && loc !== "tier" },
  { title: "Tier", match: (loc: string) => loc === "tier" },
  { title: "Servers", match: (loc: string) => loc.startsWith("servers") },
  { title: "Review", match: () => false },
];

function friendly(msg: string) {
  if (msg === "Field required") return "Required";
  if (msg.startsWith("Input should be a valid integer")) return "Enter a whole number";
  if (msg.startsWith("Input should be greater than or equal to")) return `Must be at least ${msg.split(" ").pop()}`;
  return msg;
}

function useIssues(result: ValidationResult | null) {
  return useMemo(() => {
    const byLoc = new Map<string, string>();
    for (const e of result?.errors ?? []) if (!byLoc.has(e.loc)) byLoc.set(e.loc, friendly(e.message));
    return {
      get: (loc: string) => byLoc.get(loc),
      stepErrors: (step: number) => (result?.errors ?? []).filter((e) => STEPS[step].match(e.loc)),
    };
  }, [result]);
}

/* ------------------------------------------------------------------ small pieces */

function Stepper({ step, onJump, errorSteps }: { step: number; onJump: (s: number) => void; errorSteps: Set<number> }) {
  return (
    <ol className="flex items-center gap-2">
      {STEPS.map((s, i) => {
        const done = i < step;
        const current = i === step;
        return (
          <li key={s.title} className="flex flex-1 items-center gap-2 last:flex-none">
            <button
              type="button"
              onClick={() => i < step && onJump(i)}
              className={cx("flex items-center gap-2.5", i < step ? "cursor-pointer" : "cursor-default")}
            >
              <span
                className={cx(
                  "grid size-8 shrink-0 place-items-center rounded-full text-sm font-semibold transition",
                  current && "bg-brand-600 text-white shadow-lg shadow-brand-600/30 ring-4 ring-brand-100",
                  done && !errorSteps.has(i) && "bg-brand-100 text-brand-700",
                  done && errorSteps.has(i) && "bg-red-100 text-red-700",
                  !current && !done && "bg-slate-100 text-slate-400",
                )}
              >
                {done && !errorSteps.has(i) ? <Check className="size-4" /> : i + 1}
              </span>
              <span className={cx("hidden text-sm font-medium sm:block", current ? "text-slate-900" : "text-slate-500")}>{s.title}</span>
            </button>
            {i < STEPS.length - 1 && <span className={cx("h-px flex-1", done ? "bg-brand-200" : "bg-slate-200")} />}
          </li>
        );
      })}
    </ol>
  );
}

function Section({ title, description, children, aside }: { title: string; description?: string; children: React.ReactNode; aside?: React.ReactNode }) {
  return (
    <Card className="p-6">
      <div className="mb-5 flex items-start justify-between gap-4">
        <div>
          <h2 className="font-semibold text-slate-900">{title}</h2>
          {description && <p className="mt-0.5 text-sm text-slate-500">{description}</p>}
        </div>
        {aside}
      </div>
      {children}
    </Card>
  );
}

function AppTile({ checked, onChange, title, subtitle, disabled }: { checked: boolean; onChange: (v: boolean) => void; title: string; subtitle: string; disabled?: boolean }) {
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cx(
        "flex items-start gap-3 rounded-xl p-4 text-left ring-1 transition",
        checked ? "bg-brand-50/60 ring-2 ring-brand-500" : "bg-white ring-slate-200 hover:ring-slate-300",
        disabled && "opacity-50",
      )}
    >
      <span className={cx("mt-0.5 grid size-5 shrink-0 place-items-center rounded-md ring-1", checked ? "bg-brand-600 text-white ring-brand-600" : "ring-slate-300")}>
        {checked && <Check className="size-3.5" />}
      </span>
      <span>
        <span className="block text-sm font-semibold text-slate-900">{title}</span>
        <span className="block text-xs text-slate-500">{subtitle}</span>
      </span>
    </button>
  );
}

/* ------------------------------------------------------------------ the wizard */

function Wizard() {
  const router = useRouter();
  const params = useSearchParams();
  const [meta, setMeta] = useState<Meta | null>(null);
  const [clients, setClients] = useState<Client[] | null>(null);
  const [form, setForm] = useState<Form>(() => emptyForm(params.get("client") ?? ""));
  const [step, setStep] = useState(0);
  const [visited, setVisited] = useState<Set<number>>(new Set([0]));
  const [showErrors, setShowErrors] = useState<Set<number>>(new Set());
  const [result, setResult] = useState<ValidationResult | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [uploadMsg, setUploadMsg] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    inventoryApi.meta().then(setMeta);
    clientsApi.list().then(setClients);
  }, []);

  // Pre-fill from a sizing intake (Phase 7): /deployments/new?intake=<id>&tier=<n>
  const intakeId = params.get("intake");
  const intakeTier = params.get("tier");
  useEffect(() => {
    if (!intakeId) return;
    intakesApi
      .prefill(intakeId, intakeTier ? Number(intakeTier) : undefined)
      .then((p) => {
        setForm((f) => ({ ...fromUpload(f, p.data), client_id: p.client_id, name: f.name || p.name }));
        setUploadMsg({ tone: "success", text: `Pre-filled from the sizing intake "${p.name}": tier, apps and server sizes. Add hostnames and IPs.` });
      })
      .catch(() => setUploadMsg({ tone: "error", text: "Couldn't load the sizing intake." }));
  }, [intakeId, intakeTier]);

  // Pre-fill from a built infrastructure stack (Phase 13): /deployments/new?stack=<id>. Servers come with IPs.
  const stackId = params.get("stack");
  const [infraStackId, setInfraStackId] = useState<string | null>(null);
  useEffect(() => {
    if (!stackId) return;
    iacApi
      .deploymentPrefill(stackId)
      .then((p) => {
        setForm((f) => ({ ...fromUpload(f, p.data), client_id: p.client_id, name: f.name || p.name }));
        setInfraStackId(p.infra_stack_id);
        setUploadMsg({ tone: "success", text: `Pre-filled from the infrastructure stack "${p.name}": tier and the servers Terraform built, with their IPs.` });
      })
      .catch((e) => setUploadMsg({ tone: "error", text: e instanceof ApiError ? e.message : "Couldn't load the infrastructure stack." }));
  }, [stackId]);

  // Live validation, debounced.
  const payload = useMemo(() => toPayload(form), [form]);
  useEffect(() => {
    const t = setTimeout(() => {
      inventoryApi.validate(payload).then(setResult).catch(() => undefined);
    }, 350);
    return () => clearTimeout(t);
  }, [payload]);

  const issues = useIssues(result);
  const err = (loc: string, step: number) => (showErrors.has(step) ? issues.get(loc) : undefined);
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setForm((f) => ({ ...f, [k]: v }));
  const setServer = (key: string, patch: Partial<ServerForm>) =>
    setForm((f) => ({ ...f, servers: f.servers.map((s) => (s.key === key ? { ...s, ...patch } : s)) }));

  const sshUser = meta?.default_ssh_user ?? "ubuntu";

  function chooseTier(tier: Tier) {
    setForm((f) => {
      const pristine = f.servers.every((s) => !s.hostname && !s.public_ip && !s.vcpu);
      return { ...f, tier, servers: pristine ? LAYOUT[tier].map((r) => blankServer(r, f.environment, sshUser)) : f.servers };
    });
  }

  const validateNow = useCallback(async () => {
    const r = await inventoryApi.validate(toPayload(form));
    setResult(r);
    return r;
  }, [form]);

  async function goTo(next: number) {
    if (next > step) {
      const r = await validateNow();
      const blocking = r.errors.filter((e) => STEPS[step].match(e.loc));
      const clientMissing = step === 0 && !form.client_id;
      if (blocking.length || clientMissing) {
        setShowErrors((s) => new Set(s).add(step));
        return;
      }
    }
    setStep(next);
    setVisited((v) => new Set(v).add(next));
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  async function onUpload(file: File) {
    setUploadMsg(null);
    try {
      const { data } = await inventoryApi.parse(file);
      setForm((f) => fromUpload(f, data));
      const n = Array.isArray(data.servers) ? data.servers.length : 0;
      const full = Object.keys(data).length > 1;
      setUploadMsg({ tone: "success", text: `Loaded ${n} server${n === 1 ? "" : "s"}${full ? " and deployment settings" : ""} from ${file.name}.` });
      setShowErrors((s) => new Set(s).add(2));
    } catch (e) {
      setUploadMsg({ tone: "error", text: e instanceof ApiError ? e.message : "Could not read the file" });
    }
  }

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      const dep = await deploymentsApi.create({ ...toPayload(form), ...(infraStackId ? { infra_stack_id: infraStackId } : {}) });
      router.push(`/deployments/${dep.id}?created=1`);
    } catch (e) {
      if (e instanceof ApiError) {
        setSaveError(e.message);
        if (e.errors.length) {
          setResult({ valid: false, errors: e.errors, warnings: e.warnings });
          setShowErrors(new Set([0, 1, 2]));
        }
      } else setSaveError("Could not save the deployment");
      setSaving(false);
    }
  }

  if (!meta || !clients) return <Spinner />;

  const errorSteps = new Set([0, 1, 2].filter((s) => visited.has(s) && s !== step && issues.stepErrors(s).length > 0));
  const stepIssues = showErrors.has(step) ? issues.stepErrors(step) : [];
  const generalServerIssues = stepIssues.filter((e) => e.loc === "servers" || /^servers\[\d+\]$/.test(e.loc));
  const warnings = result?.warnings ?? [];
  const client = clients.find((c) => c.id === form.client_id);

  return (
    <div className="mx-auto max-w-4xl">
      <Link href="/deployments" className="mb-4 inline-flex items-center gap-1.5 text-sm text-slate-500 hover:text-slate-900">
        <ArrowLeft className="size-4" /> Deployments
      </Link>
      <h1 className="text-2xl font-semibold tracking-tight">New deployment</h1>
      <p className="mt-1 text-slate-500">Nothing runs on any server yet. This only describes and validates the deployment.</p>

      <div className="my-8">
        <Stepper step={step} onJump={(s) => setStep(s)} errorSteps={errorSteps} />
      </div>

      {(intakeId || stackId) && uploadMsg && step !== 2 && (
        <Alert tone={uploadMsg.tone} className="mb-6">
          {uploadMsg.text}
        </Alert>
      )}

      {stepIssues.length > 0 && step !== 2 && (
        <Alert tone="error" title={`Fix ${stepIssues.length} issue${stepIssues.length === 1 ? "" : "s"} to continue`} className="mb-6">
          <ul className="list-disc pl-4">
            {stepIssues.slice(0, 6).map((e) => (
              <li key={e.loc + e.message}>{friendly(e.message)}</li>
            ))}
          </ul>
        </Alert>
      )}

      <div className="space-y-6 animate-fade-in" key={step}>
        {/* ---------------- Step A: site & apps */}
        {step === 0 && (
          <>
            <Section title="Client & site" description="Who this is for and where it will live.">
              <div className="grid gap-5 sm:grid-cols-2">
                <Field label="Client" error={showErrors.has(0) && !form.client_id ? "Pick a client" : undefined}>
                  <Select value={form.client_id} onChange={(e) => set("client_id", e.target.value)} invalid={showErrors.has(0) && !form.client_id}>
                    <option value="">Select a client…</option>
                    {clients.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name}
                      </option>
                    ))}
                  </Select>
                  {clients.length === 0 && (
                    <p className="mt-1.5 text-xs text-slate-500">
                      No clients yet. <Link href="/clients" className="text-brand-600 underline">Create one first</Link>.
                    </p>
                  )}
                </Field>
                <Field label="Deployment name" error={err("name", 0)} hint="For your team, e.g. “Production” or “UAT”.">
                  <Input value={form.name} onChange={(e) => set("name", e.target.value)} placeholder="Production" invalid={!!err("name", 0)} />
                </Field>
                <Field label="Site name" error={err("site_name", 0)} hint="The domain users will open. Its DNS A record must point at the web server.">
                  <Input value={form.site_name} onChange={(e) => set("site_name", e.target.value)} placeholder="erp.client.com" className="font-mono" invalid={!!err("site_name", 0)} />
                </Field>
                <Field label="Frappe version" error={err("frappe_version", 0)}>
                  <Select value={form.frappe_version} onChange={(e) => set("frappe_version", e.target.value)}>
                    {meta.frappe_versions.map((v) => (
                      <option key={v.value} value={v.value}>
                        {v.label}
                      </option>
                    ))}
                  </Select>
                  {(() => {
                    const pre = meta.prerequisites.find((p) => p.value === form.frappe_version);
                    if (!pre) return null;
                    return (
                      <div className="mt-2 space-y-1 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600 ring-1 ring-slate-200">
                        {pre.platforms.map((p) => (
                          <div key={p.os}>
                            <span className="font-medium text-slate-800">{p.os}</span>: Python {p.python} · Node {p.node} · MariaDB {p.mariadb} · Redis {p.redis}
                          </div>
                        ))}
                        <div className="text-slate-500">Servers must run {pre.platforms.map((p) => p.os).join(" or ")}. Preflight checks this.</div>
                      </div>
                    );
                  })()}
                </Field>
              </div>
            </Section>

            <Section title="Apps" description="Frappe Framework is always installed.">
              <div className="grid gap-3 sm:grid-cols-3">
                <AppTile checked={form.erpnext} onChange={(v) => setForm((f) => ({ ...f, erpnext: v, hrms: v ? f.hrms : false }))} title="ERPNext" subtitle="Accounting, inventory, sales, manufacturing" />
                <AppTile checked={form.hrms} onChange={(v) => setForm((f) => ({ ...f, hrms: v, erpnext: v ? true : f.erpnext }))} title="Frappe HR" subtitle="HR & payroll (needs ERPNext)" />
                <AppTile checked={form.payments} onChange={(v) => set("payments", v)} title="Payments" subtitle="Payment gateway integrations (optional)" />
              </div>
              {form.custom.map((c, i) => (
                <div key={c.key} className="mt-4 grid gap-3 rounded-xl bg-slate-50 p-4 ring-1 ring-slate-200 sm:grid-cols-[1fr_2fr_1fr_auto]">
                  {(() => {
                    const idx = (form.erpnext ? 1 : 0) + (form.payments ? 1 : 0) + (form.hrms ? 1 : 0) + i;
                    const e = (f: string) => err(`apps[${idx}].${f}`, 0) ?? (f === "name" ? err(`apps[${idx}]`, 0) : undefined);
                    const upd = (patch: Partial<CustomApp>) => set("custom", form.custom.map((x) => (x.key === c.key ? { ...x, ...patch } : x)));
                    return (
                      <>
                        <Field label="App name" error={e("name")}>
                          <Input value={c.name} onChange={(ev) => upd({ name: ev.target.value })} placeholder="client_custom" className="font-mono" invalid={!!e("name")} />
                        </Field>
                        <Field label="Git repo" error={e("repo")}>
                          <Input value={c.repo} onChange={(ev) => upd({ repo: ev.target.value })} placeholder="https://github.com/org/repo" className="font-mono" invalid={!!e("repo")} />
                        </Field>
                        <Field label="Branch" error={e("branch")}>
                          <Input value={c.branch} onChange={(ev) => upd({ branch: ev.target.value })} placeholder="main" className="font-mono" invalid={!!e("branch")} />
                        </Field>
                        <button type="button" onClick={() => set("custom", form.custom.filter((x) => x.key !== c.key))} className="self-end rounded-lg p-2.5 text-slate-400 hover:bg-white hover:text-red-600" title="Remove app">
                          <Trash2 className="size-4" />
                        </button>
                      </>
                    );
                  })()}
                </div>
              ))}
              <Button type="button" variant="secondary" size="sm" className="mt-4" onClick={() => set("custom", [...form.custom, { key: newKey(), name: "", repo: "", branch: "" }])}>
                <Plus className="size-4" /> Add custom app
              </Button>
            </Section>

            <Section title="SSL" description="HTTPS certificate for the site.">
              <div className="grid items-start gap-5 sm:grid-cols-2">
                <Toggle checked={form.ssl_enabled} onChange={(v) => set("ssl_enabled", v)} label="Issue a Let's Encrypt certificate" description="Requires the site's DNS to point at the web server." />
                {form.ssl_enabled && (
                  <Field label="Notification email (optional)" error={err("ssl_email", 0)} hint="Let's Encrypt sends expiry notices here.">
                    <Input type="email" value={form.ssl_email} onChange={(e) => set("ssl_email", e.target.value)} placeholder="it@client.com" />
                  </Field>
                )}
              </div>
            </Section>

            <Section title="Backups" description="Database and files, backed up to S3." aside={<Toggle checked={form.backup_enabled} onChange={(v) => set("backup_enabled", v)} label="" />}>
              {form.backup_enabled ? (
                <div className="space-y-5">
                  <div className="grid gap-5 sm:grid-cols-3">
                    <Field label="Frequency">
                      <Select value={form.frequency} onChange={(e) => set("frequency", e.target.value as BackupFrequency)}>
                        <option value="daily">Daily</option>
                        <option value="twice_daily">Twice a day</option>
                        <option value="weekly">Weekly</option>
                      </Select>
                    </Field>
                    <Field label="Keep in S3 (days)" error={err("backup.retention_days", 0)} hint="Runs at 02:00 server time.">
                      <Input type="number" min={1} max={365} value={form.retention_days} onChange={(e) => set("retention_days", e.target.value)} invalid={!!err("backup.retention_days", 0)} />
                    </Field>
                    <Field label="Keep on server (days)" error={err("backup.local_retention_days", 0)}>
                      <Input type="number" min={1} max={90} value={form.local_retention_days} onChange={(e) => set("local_retention_days", e.target.value)} invalid={!!err("backup.local_retention_days", 0)} />
                    </Field>
                    <Field label="S3 region">
                      <Input value={form.s3_region} onChange={(e) => set("s3_region", e.target.value)} placeholder="ap-south-1" className="font-mono" />
                    </Field>
                    <Field label="S3 bucket" error={err("backup.s3_bucket", 0)}>
                      <Input value={form.s3_bucket} onChange={(e) => set("s3_bucket", e.target.value)} placeholder="client-erp-backups" className="font-mono" invalid={!!err("backup.s3_bucket", 0)} />
                    </Field>
                    <Field label="Prefix (optional)">
                      <Input value={form.s3_prefix} onChange={(e) => set("s3_prefix", e.target.value)} placeholder="production" className="font-mono" />
                    </Field>
                    <Field label="Endpoint (optional)" error={err("backup.s3_endpoint_url", 0)} hint="Only for S3-compatible storage.">
                      <Input value={form.s3_endpoint_url} onChange={(e) => set("s3_endpoint_url", e.target.value)} placeholder="https://…" className="font-mono" invalid={!!err("backup.s3_endpoint_url", 0)} />
                    </Field>
                  </div>
                  <div className="rounded-xl bg-slate-50 p-4 ring-1 ring-slate-200">
                    <div className="mb-3 flex items-center gap-2 text-sm font-medium text-slate-800">
                      <Lock className="size-4 text-slate-500" /> S3 credentials
                      <Badge tone="green">Encrypted, never shown again</Badge>
                    </div>
                    <div className="grid gap-4 sm:grid-cols-2">
                      <Field label="Access key ID" error={err("backup_credentials.access_key_id", 0)}>
                        <Input value={form.s3_access_key_id} onChange={(e) => set("s3_access_key_id", e.target.value)} autoComplete="off" className="font-mono" />
                      </Field>
                      <Field label="Secret access key" error={err("backup_credentials.secret_access_key", 0)}>
                        <Input type="password" value={form.s3_secret_access_key} onChange={(e) => set("s3_secret_access_key", e.target.value)} autoComplete="new-password" className="font-mono" />
                      </Field>
                    </div>
                    <p className="mt-2 text-xs text-slate-500">Optional now. You can add them before running the backups role.</p>
                  </div>
                </div>
              ) : (
                <Alert tone="warning">Backups are off. Not recommended for production.</Alert>
              )}
            </Section>
          </>
        )}

        {/* ---------------- Step B: tier */}
        {step === 1 && (
          <>
            <div className="grid gap-4 md:grid-cols-3">
              {([1, 2, 3] as Tier[]).map((t) => {
                const info = TIER_INFO[t];
                const selected = form.tier === t;
                return (
                  <button
                    key={t}
                    type="button"
                    onClick={() => chooseTier(t)}
                    className={cx(
                      "group relative flex flex-col rounded-2xl bg-white p-5 text-left ring-1 transition",
                      selected ? "shadow-lg shadow-brand-100 ring-2 ring-brand-500" : "ring-slate-200 hover:-translate-y-0.5 hover:shadow-md hover:ring-slate-300",
                    )}
                  >
                    {selected && (
                      <span className="absolute top-4 right-4 grid size-6 place-items-center rounded-full bg-brand-600 text-white">
                        <Check className="size-3.5" />
                      </span>
                    )}
                    <div className={cx("grid size-10 place-items-center rounded-xl", selected ? "bg-brand-600 text-white" : "bg-slate-100 text-slate-600")}>
                      <info.icon className="size-5" />
                    </div>
                    <div className="mt-4 text-xs font-semibold tracking-wide text-brand-600 uppercase">Tier {t}</div>
                    <div className="mt-0.5 font-semibold text-slate-900">{info.name}</div>
                    <div className="mt-1 text-sm text-slate-500">{meta.tiers[String(t)]}</div>
                    <div className="mt-4 border-t border-slate-100 pt-3 text-xs text-slate-500">
                      <span className="font-medium text-slate-700">Best for:</span> {info.bestFor}
                    </div>
                  </button>
                );
              })}
            </div>
            {form.tier && (
              <Card className="overflow-x-auto p-8">
                <div className="mb-6 text-center text-sm font-medium text-slate-500">How Tier {form.tier} is laid out</div>
                <TierDiagram tier={form.tier} />
              </Card>
            )}
            {showErrors.has(1) && !form.tier && <Alert tone="error">Pick a tier to continue.</Alert>}
          </>
        )}

        {/* ---------------- Step C: servers */}
        {step === 2 && form.tier && (
          <>
            <Card className="p-5">
              <div className="flex flex-wrap items-center gap-4">
                <div className="grid size-10 place-items-center rounded-xl bg-brand-50 text-brand-600">
                  <CloudUpload className="size-5" />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="font-medium text-slate-900">Have a server list already?</div>
                  <div className="text-sm text-slate-500">Upload a YAML or CSV inventory, or start from a template.</div>
                </div>
                <div className="flex flex-wrap gap-2">
                  <a href={inventoryApi.templateUrl(form.tier, "yaml")} download className="inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-sm text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50">
                    <Download className="size-3.5" /> Tier {form.tier} YAML
                  </a>
                  <a href={inventoryApi.templateUrl(form.tier, "csv")} download className="inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-sm text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50">
                    <Download className="size-3.5" /> CSV
                  </a>
                  <Button size="sm" onClick={() => fileRef.current?.click()}>
                    <FileUp className="size-4" /> Upload
                  </Button>
                  <input
                    ref={fileRef}
                    type="file"
                    accept=".yaml,.yml,.csv"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) onUpload(f);
                      e.target.value = "";
                    }}
                  />
                </div>
              </div>
              {uploadMsg && (
                <Alert tone={uploadMsg.tone} className="mt-4">
                  {uploadMsg.text}
                </Alert>
              )}
            </Card>

            <div className="flex flex-wrap items-end justify-between gap-4">
              <div>
                <h2 className="font-semibold">Servers</h2>
                <p className="text-sm text-slate-500">
                  Tier {form.tier}: {meta.tiers[String(form.tier)]}. Minimum per server: {meta.minimums.vcpu} vCPU, {meta.minimums.ram_gb} GB RAM, {meta.minimums.disk_gb} GB disk.
                </p>
              </div>
              <div className="flex items-end gap-2">
                <Field label="Environment">
                  <Select
                    value={form.environment}
                    onChange={(e) => {
                      const env = e.target.value as Environment;
                      setForm((f) => ({ ...f, environment: env, servers: f.servers.map((s) => ({ ...s, environment: env })) }));
                    }}
                    className="w-40"
                  >
                    <option value="production">Production</option>
                    <option value="staging">Staging</option>
                    <option value="development">Development</option>
                  </Select>
                </Field>
                <Button variant="ghost" size="md" title="Reset to the tier's layout" onClick={() => set("servers", LAYOUT[form.tier!].map((r) => blankServer(r, form.environment, sshUser)))}>
                  <RotateCcw className="size-4" />
                </Button>
              </div>
            </div>

            {form.environment === "production" && (
              <Alert tone="info">Production servers: only an admin can approve runs against them.</Alert>
            )}
            {generalServerIssues.length > 0 && (
              <Alert tone="error" title="This server list doesn't match the tier">
                <ul className="list-disc pl-4">
                  {generalServerIssues.map((e) => (
                    <li key={e.message}>{e.message}</li>
                  ))}
                </ul>
              </Alert>
            )}

            <div className="space-y-4">
              {form.servers.map((s, i) => {
                const e = (f: string) => err(`servers[${i}].${f}`, 2);
                const rowErr = err(`servers[${i}]`, 2);
                return (
                  <Card key={s.key} className={cx("p-5", rowErr && "ring-1 ring-red-200")}>
                    <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                      <div className="flex items-center gap-3">
                        <div className="grid size-9 place-items-center rounded-lg bg-slate-900 text-white">
                          <ServerIcon className="size-4" />
                        </div>
                        <div>
                          <div className="font-medium text-slate-900">{s.hostname || `Server ${i + 1}`}</div>
                          <div className="text-xs text-slate-500">{s.roles.length ? s.roles.join(" · ") : "no roles yet"}</div>
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <div className="flex rounded-lg bg-slate-100 p-0.5">
                          {ROLES.map(({ role, label, icon: Icon }) => {
                            const on = s.roles.includes(role);
                            return (
                              <button
                                key={role}
                                type="button"
                                onClick={() => setServer(s.key, { roles: on ? s.roles.filter((r) => r !== role) : [...s.roles, role] })}
                                className={cx("flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition", on ? "bg-white text-brand-700 shadow-sm" : "text-slate-500 hover:text-slate-800")}
                              >
                                <Icon className="size-3.5" /> {label}
                              </button>
                            );
                          })}
                        </div>
                        <button type="button" onClick={() => set("servers", form.servers.filter((x) => x.key !== s.key))} className="rounded-lg p-2 text-slate-400 hover:bg-red-50 hover:text-red-600" title="Remove server">
                          <Trash2 className="size-4" />
                        </button>
                      </div>
                    </div>
                    {(rowErr || e("roles")) && <p className="mb-3 text-xs text-red-600">{rowErr ?? e("roles")}</p>}
                    <div className="grid gap-4 sm:grid-cols-3">
                      <Field label="Hostname" error={e("hostname")}>
                        <Input value={s.hostname} onChange={(ev) => setServer(s.key, { hostname: ev.target.value })} placeholder="client-erp-01" className="font-mono" invalid={!!e("hostname")} />
                      </Field>
                      <Field label="Public IP" error={e("public_ip")}>
                        <Input value={s.public_ip} onChange={(ev) => setServer(s.key, { public_ip: ev.target.value })} placeholder="203.0.113.10" className="font-mono" invalid={!!e("public_ip")} />
                      </Field>
                      <Field label={form.tier === 1 ? "Private IP (optional)" : "Private IP"} error={e("private_ip")}>
                        <Input value={s.private_ip} onChange={(ev) => setServer(s.key, { private_ip: ev.target.value })} placeholder="10.0.1.10" className="font-mono" invalid={!!e("private_ip")} />
                      </Field>
                    </div>
                    <div className="mt-4 grid gap-4 grid-cols-2 sm:grid-cols-5">
                      <Field label="vCPU" error={e("vcpu")}>
                        <Input type="number" min={1} value={s.vcpu} onChange={(ev) => setServer(s.key, { vcpu: ev.target.value })} placeholder="2" invalid={!!e("vcpu")} />
                      </Field>
                      <Field label="RAM (GB)" error={e("ram_gb")}>
                        <Input type="number" min={1} value={s.ram_gb} onChange={(ev) => setServer(s.key, { ram_gb: ev.target.value })} placeholder="8" invalid={!!e("ram_gb")} />
                      </Field>
                      <Field label="Disk (GB)" error={e("disk_gb")}>
                        <Input type="number" min={1} value={s.disk_gb} onChange={(ev) => setServer(s.key, { disk_gb: ev.target.value })} placeholder="80" invalid={!!e("disk_gb")} />
                      </Field>
                      <Field label="SSH user" error={e("ssh_user")}>
                        <Input value={s.ssh_user} onChange={(ev) => setServer(s.key, { ssh_user: ev.target.value })} className="font-mono" invalid={!!e("ssh_user")} />
                      </Field>
                      <Field label="SSH port" error={e("ssh_port")}>
                        <Input type="number" value={s.ssh_port} onChange={(ev) => setServer(s.key, { ssh_port: ev.target.value })} invalid={!!e("ssh_port")} />
                      </Field>
                    </div>
                    {warnings
                      .filter((w) => w.loc.startsWith(`servers[${i}]`))
                      .map((w) => (
                        <Alert key={w.message} tone="warning" className="mt-4">
                          {w.message}
                        </Alert>
                      ))}
                  </Card>
                );
              })}
            </div>
            <Button variant="secondary" onClick={() => set("servers", [...form.servers, blankServer([], form.environment, sshUser)])}>
              <Plus className="size-4" /> Add server
            </Button>
          </>
        )}

        {/* ---------------- Step D: review */}
        {step === 3 && form.tier && (
          <>
            {result && !result.valid && (
              <Alert tone="error" title="There are still errors">
                Go back to the highlighted step to fix them.
              </Alert>
            )}
            <Card className="overflow-hidden">
              <div className="bg-gradient-to-br from-slate-900 to-slate-800 p-6 text-white">
                <div className="flex flex-wrap items-center gap-2 text-sm text-slate-300">
                  {client?.name} <span className="text-slate-600">/</span> {form.name || "Untitled"}
                </div>
                <div className="mt-1 flex items-center gap-2 font-mono text-xl">
                  <Globe className="size-5 text-brand-300" /> {form.site_name || "—"}
                </div>
                <div className="mt-4 flex flex-wrap gap-2">
                  <Badge tone="brand">Tier {form.tier}</Badge>
                  <Badge tone="slate">{form.frappe_version}</Badge>
                  <Badge tone={form.environment === "production" ? "red" : "amber"}>{form.environment}</Badge>
                  {form.ssl_enabled && <Badge tone="green">SSL</Badge>}
                  {form.backup_enabled && <Badge tone="sky">S3 backups · {form.frequency.replace("_", " ")}</Badge>}
                </div>
              </div>
              <div className="overflow-x-auto border-b border-slate-100 p-8">
                <TierDiagram tier={form.tier} />
              </div>
              <div className="grid gap-6 p-6 sm:grid-cols-2">
                <div>
                  <div className="text-xs font-medium tracking-wide text-slate-500 uppercase">Apps</div>
                  <div className="mt-2 flex flex-wrap gap-2">
                    <Badge>frappe</Badge>
                    {payload.apps.map((a) => (
                      <Badge key={a.name} tone="brand">
                        {a.name}
                      </Badge>
                    ))}
                  </div>
                </div>
                <div>
                  <div className="text-xs font-medium tracking-wide text-slate-500 uppercase">Backups</div>
                  <div className="mt-2 text-sm text-slate-700">
                    {form.backup_enabled ? (
                      <>
                        {form.s3_bucket ? <Kbd>s3://{form.s3_bucket}/{form.s3_prefix}</Kbd> : "No bucket yet"} · keep {form.retention_days} days in S3, {form.local_retention_days} on the server
                        {form.s3_access_key_id && <> · credentials provided</>}
                      </>
                    ) : (
                      "Off"
                    )}
                  </div>
                </div>
              </div>
              <table className="min-w-full border-t border-slate-100 text-sm">
                <thead className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
                  <tr>
                    <th className="px-6 py-2.5">Server</th>
                    <th className="px-6 py-2.5">Roles</th>
                    <th className="px-6 py-2.5">Address</th>
                    <th className="px-6 py-2.5">Size</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {form.servers.map((s) => (
                    <tr key={s.key}>
                      <td className="px-6 py-3 font-mono">{s.hostname}</td>
                      <td className="px-6 py-3">{s.roles.join(", ")}</td>
                      <td className="px-6 py-3 font-mono text-xs">
                        {s.ssh_user}@{s.public_ip || s.private_ip}:{s.ssh_port}
                        {s.private_ip && s.public_ip && <div className="text-slate-400">private {s.private_ip}</div>}
                      </td>
                      <td className="px-6 py-3 text-slate-600">
                        {s.vcpu} vCPU · {s.ram_gb} GB · {s.disk_gb} GB
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
            {warnings.length > 0 && (
              <Alert tone="warning" title={`${warnings.length} warning${warnings.length === 1 ? "" : "s"}`}>
                <ul className="list-disc pl-4">
                  {warnings.map((w: Issue) => (
                    <li key={w.loc + w.message}>{w.message}</li>
                  ))}
                </ul>
              </Alert>
            )}
            {saveError && <Alert tone="error">{saveError}</Alert>}
          </>
        )}
      </div>

      {/* Footer nav */}
      <div className="sticky bottom-0 mt-8 -mx-4 flex items-center justify-between border-t border-slate-200 bg-slate-50/90 px-4 py-4 backdrop-blur sm:mx-0 sm:rounded-2xl sm:border sm:bg-white/90 sm:px-6">
        <Button variant="ghost" onClick={() => setStep((s) => s - 1)} disabled={step === 0}>
          <ArrowLeft className="size-4" /> Back
        </Button>
        <div className="flex items-center gap-3 text-sm">
          {result && (
            <span className={cx("hidden items-center gap-1.5 sm:flex", result.valid ? "text-emerald-600" : "text-slate-500")}>
              <span className={cx("size-2 rounded-full", result.valid ? "bg-emerald-500" : "bg-amber-400")} />
              {result.valid ? "Inventory valid" : `${result.errors.length} issue${result.errors.length === 1 ? "" : "s"} left`}
            </span>
          )}
          {step < 3 ? (
            <Button onClick={() => goTo(step + 1)}>
              Continue <ArrowRight className="size-4" />
            </Button>
          ) : (
            <Button onClick={save} loading={saving} disabled={!result?.valid || !form.client_id}>
              <Save className="size-4" /> Save deployment
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

export default function NewDeploymentPage() {
  return (
    <Suspense fallback={<Spinner />}>
      <Wizard />
    </Suspense>
  );
}
