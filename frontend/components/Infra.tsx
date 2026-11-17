"use client";

import { Plus, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { Alert, Badge, Button, Field, Input, Select, Textarea, cx, type BadgeTone } from "@/components/ui";
import { ApiError, iacApi } from "@/lib/api";
import type { CloudAccount, CloudProvider, Environment, IacMeta, Issue, PlanChanges, ServerRole, StackServer, StackSpecIn, StackStatus } from "@/lib/types";

/* ------------------------------------------------------------------ badges */

const STATUS: Record<StackStatus, { label: string; tone: BadgeTone }> = {
  draft: { label: "Not built", tone: "slate" },
  planned: { label: "Plan ready", tone: "sky" },
  applying: { label: "Building", tone: "brand" },
  applied: { label: "Built", tone: "green" },
  failed: { label: "Failed", tone: "red" },
  destroying: { label: "Destroying", tone: "amber" },
  destroyed: { label: "Destroyed", tone: "slate" },
};

export function StackStatusBadge({ status }: { status: StackStatus }) {
  return <Badge tone={STATUS[status].tone} dot>{STATUS[status].label}</Badge>;
}

export function RunStatusBadge({ status }: { status: string }) {
  const tone: BadgeTone = status === "succeeded" ? "green" : status === "failed" ? "red" : status === "running" ? "brand" : "slate";
  return <Badge tone={tone} dot>{status}</Badge>;
}

/* ------------------------------------------------------------------ cloud accounts */

const FIELD_LABELS: Record<string, { label: string; hint?: string; placeholder?: string }> = {
  access_key_id: { label: "Access key ID", hint: "Of an IAM user that has only the Launchpad Terraform policy", placeholder: "AKIA…" },
  tenant_id: { label: "Tenant ID" },
  subscription_id: { label: "Subscription ID" },
  client_id: { label: "Client (application) ID", hint: "The service principal Terraform uses" },
  project_id: { label: "Project ID", placeholder: "acme-erp-prod" },
  bucket: { label: "State bucket", hint: "Created beforehand in the client's account, versioning on" },
  region: { label: "Bucket region" },
  key_prefix: { label: "State key prefix", placeholder: "launchpad" },
  resource_group: { label: "State resource group" },
  storage_account: { label: "State storage account" },
  container: { label: "State container", placeholder: "tfstate" },
};

export const SETUP: Record<CloudProvider, string> = {
  aws: `# State bucket (once per client account), versioned
aws s3api create-bucket --bucket <bucket> --region <region> \\
  --create-bucket-configuration LocationConstraint=<region>
aws s3api put-bucket-versioning --bucket <bucket> --versioning-configuration Status=Enabled
aws s3api put-public-access-block --bucket <bucket> --public-access-block-configuration \\
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true

# A dedicated IAM user with the policy in docs/cloud-accounts.md, then its key
aws iam create-user --user-name launchpad-terraform
aws iam put-user-policy --user-name launchpad-terraform --policy-name launchpad-terraform \\
  --policy-document file://launchpad-terraform-policy.json
aws iam create-access-key --user-name launchpad-terraform`,
  azure: `# State storage (once per client subscription)
az group create -n tfstate-rg -l <region>
az storage account create -n <storageaccount> -g tfstate-rg --sku Standard_LRS \\
  --allow-blob-public-access false --min-tls-version TLS1_2
az storage container create -n tfstate --account-name <storageaccount> --auth-mode login

# A service principal for Terraform (Contributor on the subscription, data access to the state)
az ad sp create-for-rbac -n launchpad-terraform --role Contributor --scopes /subscriptions/<subscription-id>
az role assignment create --assignee <appId> --role "Storage Blob Data Contributor" \\
  --scope $(az storage account show -n <storageaccount> -g tfstate-rg --query id -o tsv)`,
  gcp: `# State bucket (once per client project), versioned
gcloud storage buckets create gs://<bucket> --location=<region> --uniform-bucket-level-access
gcloud storage buckets update gs://<bucket> --versioning

# A service account for Terraform and its key
gcloud iam service-accounts create launchpad-terraform --project <project>
SA=launchpad-terraform@<project>.iam.gserviceaccount.com
gcloud projects add-iam-policy-binding <project> --member=serviceAccount:$SA --role=roles/compute.admin
gcloud projects add-iam-policy-binding <project> --member=serviceAccount:$SA --role=roles/dns.admin   # only for DNS records
gcloud storage buckets add-iam-policy-binding gs://<bucket> --member=serviceAccount:$SA --role=roles/storage.objectAdmin
gcloud iam service-accounts keys create key.json --iam-account=$SA   # paste its contents below, then delete the file`,
};

export function AccountForm({ meta, clientId, account, onSaved, onCancel }: {
  meta: IacMeta; clientId: string; account?: CloudAccount; onSaved: (a: CloudAccount) => void; onCancel: () => void;
}) {
  const [provider, setProvider] = useState<CloudProvider>(account?.provider ?? "aws");
  const p = meta.providers.find((x) => x.key === provider)!;
  const [name, setName] = useState(account?.name ?? "");
  const [region, setRegion] = useState(account?.default_region ?? "");
  const [auth, setAuth] = useState<Record<string, string>>(account?.auth ?? {});
  const [state, setState] = useState<Record<string, string>>(account?.state ?? {});
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [help, setHelp] = useState(!account);

  async function save() {
    setBusy(true);
    setError(null);
    const body = {
      provider, name, default_region: region, secret: secret.trim() || null,
      auth: Object.fromEntries(p.auth_fields.map((f) => [f, (auth[f] ?? "").trim()])),
      state: Object.fromEntries(p.state_fields.filter((f) => (state[f] ?? "").trim()).map((f) => [f, state[f].trim()])),
    };
    try {
      onSaved(account ? await iacApi.updateAccount(account.id, body) : await iacApi.createAccount(clientId, body));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't save");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Cloud">
          <Select value={provider} disabled={!!account} onChange={(e) => { setProvider(e.target.value as CloudProvider); setAuth({}); setState({}); }}>
            {meta.providers.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}
          </Select>
        </Field>
        <Field label="Name" hint="e.g. acme-prod"><Input value={name} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Default region" hint={provider === "aws" ? "ap-south-1" : provider === "azure" ? "centralindia" : "asia-south1"}>
          <Input value={region} onChange={(e) => setRegion(e.target.value)} />
        </Field>
      </div>
      <div className="grid gap-4 sm:grid-cols-3">
        {p.auth_fields.map((f) => (
          <Field key={f} label={FIELD_LABELS[f]?.label ?? f} hint={FIELD_LABELS[f]?.hint}>
            <Input value={auth[f] ?? ""} placeholder={FIELD_LABELS[f]?.placeholder} onChange={(e) => setAuth({ ...auth, [f]: e.target.value })} />
          </Field>
        ))}
      </div>
      <div className="grid gap-4 sm:grid-cols-3">
        {p.state_fields.map((f) => (
          <Field key={f} label={FIELD_LABELS[f]?.label ?? f} hint={FIELD_LABELS[f]?.hint}>
            <Input value={state[f] ?? ""} placeholder={FIELD_LABELS[f]?.placeholder} onChange={(e) => setState({ ...state, [f]: e.target.value })} />
          </Field>
        ))}
      </div>
      <Field label={`${p.secret_label[0].toUpperCase()}${p.secret_label.slice(1)}`}
        hint={account?.secret_set ? "Stored encrypted. Leave empty to keep it; it's never shown again." : "Stored encrypted and never shown again. Use a key scoped to this job, and rotate it here."}>
        <Textarea value={secret} onChange={(e) => setSecret(e.target.value)} className={cx("font-mono text-xs", provider === "gcp" && "min-h-28")}
          placeholder={provider === "gcp" ? '{"type": "service_account", ...}' : ""} autoComplete="off" spellCheck={false} />
      </Field>
      <div>
        <button type="button" className="text-xs font-medium text-brand-700 hover:underline" onClick={() => setHelp(!help)}>
          {help ? "Hide" : "Show"} how to create the state bucket and credential
        </button>
        {help && <pre className="mt-2 overflow-x-auto rounded-lg bg-slate-950 p-4 font-mono text-[11px] leading-relaxed text-slate-100">{SETUP[provider]}</pre>}
      </div>
      {error && <Alert tone="error">{error}</Alert>}
      <div className="flex gap-2">
        <Button onClick={save} loading={busy} disabled={!name || !region}>{account ? "Save account" : "Add account"}</Button>
        <Button variant="ghost" onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ stack form */

const ROLES: ServerRole[] = ["web", "app", "db"];

export function serversForTier(tier: number, prefix = "erp"): StackServer[] {
  const base = { instance_type: "", vcpu: 2, ram_gb: 8, disk_gb: 60 };
  if (tier === 1) return [{ ...base, hostname: `${prefix}-01`, roles: ["web", "app", "db"] }];
  if (tier === 2) return [{ ...base, hostname: `${prefix}-app-01`, roles: ["web", "app"] }, { ...base, hostname: `${prefix}-db-01`, roles: ["db"], disk_gb: 100 }];
  return [
    { ...base, hostname: `${prefix}-web-01`, roles: ["web"], ram_gb: 4, disk_gb: 40 },
    { ...base, hostname: `${prefix}-app-01`, roles: ["app"] },
    { ...base, hostname: `${prefix}-db-01`, roles: ["db"], disk_gb: 100 },
  ];
}

export function emptySpec(account?: CloudAccount, meta?: IacMeta): StackSpecIn {
  return {
    name: "", cloud_account_id: account?.id ?? "", tier: 1, region: account?.default_region ?? "", environment: "staging",
    site_name: "", network_cidr: meta?.default_network ?? "10.40.0.0/16", ssh_cidrs: [], dns: null, servers: serversForTier(1),
  };
}

const INSTANCE_HINT: Record<CloudProvider, string> = { aws: "t3.large", azure: "Standard_D2s_v5", gcp: "e2-standard-2" };

export function StackForm({ clientId, accounts, meta, spec, setSpec, stackId, built }: {
  clientId: string; accounts: CloudAccount[]; meta: IacMeta; spec: StackSpecIn; setSpec: (s: StackSpecIn) => void;
  stackId?: string; built?: boolean;
}) {
  const [errors, setErrors] = useState<Issue[]>([]);
  const [sshText, setSshText] = useState(spec.ssh_cidrs.join("\n"));
  const account = accounts.find((a) => a.id === spec.cloud_account_id);
  const provider = account?.provider;

  useEffect(() => setSshText(spec.ssh_cidrs.join("\n")), [spec.ssh_cidrs]);
  const payload = useMemo(() => JSON.stringify(spec), [spec]);
  useEffect(() => {
    if (!clientId || !spec.cloud_account_id) return;
    const t = setTimeout(() => {
      iacApi.validate(clientId, JSON.parse(payload), stackId).then((r) => setErrors(r.errors)).catch(() => undefined);
    }, 400);
    return () => clearTimeout(t);
  }, [payload, clientId, stackId, spec.cloud_account_id]);

  const set = (patch: Partial<StackSpecIn>) => setSpec({ ...spec, ...patch });
  const setServer = (i: number, patch: Partial<StackServer>) => set({ servers: spec.servers.map((s, j) => (j === i ? { ...s, ...patch } : s)) });
  const errFor = (loc: string) => errors.filter((e) => e.loc === loc || e.loc.startsWith(loc + ".") || e.loc.startsWith(loc + "[")).map((e) => e.message).join("; ") || undefined;
  const numberIn = (v: string) => (v === "" ? 0 : Number(v));

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Stack name" hint="Prefix of every cloud resource (lp-<name>)" error={errFor("name")}>
          <Input value={spec.name} disabled={built} onChange={(e) => set({ name: e.target.value.toLowerCase() })} placeholder="erp-prod" />
        </Field>
        <Field label="Cloud account" error={errFor("cloud_account_id")}>
          <Select value={spec.cloud_account_id} disabled={built} onChange={(e) => {
            const a = accounts.find((x) => x.id === e.target.value);
            set({ cloud_account_id: e.target.value, region: spec.region || a?.default_region || "" });
          }}>
            <option value="">Pick an account</option>
            {accounts.map((a) => <option key={a.id} value={a.id}>{a.label} · {a.name}</option>)}
          </Select>
        </Field>
        <Field label="Region" error={errFor("region")}>
          <Input value={spec.region} disabled={built} onChange={(e) => set({ region: e.target.value })} />
        </Field>
      </div>
      <div className="grid gap-4 sm:grid-cols-4">
        <Field label="Tier" error={errFor("tier")}>
          <Select value={spec.tier} onChange={(e) => {
            const tier = Number(e.target.value);
            set({ tier, servers: serversForTier(tier, spec.name || "erp") });
          }}>
            {[1, 2, 3].map((t) => <option key={t} value={t}>Tier {t}</option>)}
          </Select>
        </Field>
        <Field label="Environment" hint="Production: only admins approve">
          <Select value={spec.environment} onChange={(e) => set({ environment: e.target.value as Environment })}>
            <option value="production">production</option><option value="staging">staging</option><option value="development">development</option>
          </Select>
        </Field>
        <Field label="Site name" hint="For the DNS record and the deployment" error={errFor("site_name")}>
          <Input value={spec.site_name ?? ""} onChange={(e) => set({ site_name: e.target.value })} placeholder="erp.acme.com" />
        </Field>
        <Field label="Private network" error={errFor("network_cidr")}>
          <Input value={spec.network_cidr} disabled={built} onChange={(e) => set({ network_cidr: e.target.value })} />
        </Field>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="SSH allowed from" error={errFor("ssh_cidrs")}
          hint={<>One address or CIDR per line: engineers&apos; offices or VPN.{meta.always_ssh_cidrs.length > 0 && <> Launchpad&apos;s own ({meta.always_ssh_cidrs.join(", ")}) is always added.</>} Never 0.0.0.0/0.</>}>
          <Textarea value={sshText} onChange={(e) => setSshText(e.target.value)}
            onBlur={() => set({ ssh_cidrs: sshText.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean) })} className="font-mono text-xs" placeholder="203.0.113.10/32" />
        </Field>
        <div className="space-y-3">
          <label className="flex items-center gap-2 text-sm font-medium text-slate-700">
            <input type="checkbox" className="size-4 accent-brand-600" checked={!!spec.dns} onChange={(e) => set({ dns: e.target.checked ? { zone: "", zone_ref: "" } : null })} />
            Create the site&apos;s DNS A record
          </label>
          {spec.dns && (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="DNS zone" error={errFor("dns.zone")}><Input value={spec.dns.zone} onChange={(e) => set({ dns: { ...spec.dns!, zone: e.target.value } })} placeholder="acme.com" /></Field>
              {provider !== "aws" && (
                <Field label={provider === "azure" ? "Zone's resource group" : "Managed zone name"} error={errFor("dns.zone_ref")}>
                  <Input value={spec.dns.zone_ref ?? ""} onChange={(e) => set({ dns: { ...spec.dns!, zone_ref: e.target.value } })} />
                </Field>
              )}
            </div>
          )}
        </div>
      </div>

      <div>
        <div className="mb-2 flex items-center justify-between">
          <h3 className="text-sm font-semibold text-slate-900">Servers</h3>
          <Button size="sm" variant="ghost" onClick={() => set({ servers: [...spec.servers, { hostname: "", roles: ["app"], instance_type: "", vcpu: 2, ram_gb: 8, disk_gb: 60 }] })}>
            <Plus className="size-4" /> Add server
          </Button>
        </div>
        {errFor("servers") && <Alert tone="error" className="mb-3">{errFor("servers")}</Alert>}
        <div className="overflow-x-auto rounded-xl ring-1 ring-slate-200">
          <table className="min-w-full text-sm">
            <thead className="bg-slate-50 text-left text-xs font-medium tracking-wide text-slate-500 uppercase">
              <tr><th className="px-3 py-2">Hostname</th><th className="px-3 py-2">Roles</th><th className="px-3 py-2">Instance type</th>
                <th className="px-3 py-2">vCPU</th><th className="px-3 py-2">RAM GB</th><th className="px-3 py-2">Disk GB</th><th /></tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {spec.servers.map((s, i) => (
                <tr key={i} className="align-top">
                  <td className="px-3 py-2"><Input className="w-40 font-mono" value={s.hostname} onChange={(e) => setServer(i, { hostname: e.target.value.toLowerCase() })} invalid={!!errFor(`servers[${i}].hostname`)} /></td>
                  <td className="px-3 py-2">
                    <div className="flex gap-2 pt-2">
                      {ROLES.map((r) => (
                        <label key={r} className="flex items-center gap-1 text-xs">
                          <input type="checkbox" className="accent-brand-600" checked={s.roles.includes(r)}
                            onChange={(e) => setServer(i, { roles: e.target.checked ? [...s.roles, r] : s.roles.filter((x) => x !== r) })} />{r}
                        </label>
                      ))}
                    </div>
                  </td>
                  <td className="px-3 py-2"><Input className="w-40 font-mono" value={s.instance_type} placeholder={provider ? INSTANCE_HINT[provider] : ""} onChange={(e) => setServer(i, { instance_type: e.target.value.trim() })} invalid={!!errFor(`servers[${i}].instance_type`)} /></td>
                  <td className="px-3 py-2"><Input className="w-16" type="number" min={1} value={s.vcpu || ""} onChange={(e) => setServer(i, { vcpu: numberIn(e.target.value) })} /></td>
                  <td className="px-3 py-2"><Input className="w-20" type="number" min={2} value={s.ram_gb || ""} onChange={(e) => setServer(i, { ram_gb: numberIn(e.target.value) })} invalid={!!errFor(`servers[${i}].ram_gb`)} /></td>
                  <td className="px-3 py-2"><Input className="w-20" type="number" min={24} value={s.disk_gb || ""} onChange={(e) => setServer(i, { disk_gb: numberIn(e.target.value) })} invalid={!!errFor(`servers[${i}].disk_gb`)} /></td>
                  <td className="px-3 py-2">
                    <Button size="sm" variant="ghost" onClick={() => set({ servers: spec.servers.filter((_, j) => j !== i) })} title="Remove"><Trash2 className="size-4" /></Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-xs text-slate-500">vCPU and RAM are what the instance type provides; the Frappe install and preflight check them. Root disks are encrypted SSDs.</p>
        {errors.filter((e) => e.loc.startsWith("servers[")).length > 0 && (
          <ul className="mt-2 list-inside list-disc text-xs text-red-600">{errors.filter((e) => e.loc.startsWith("servers[")).map((e, k) => <li key={k}>{e.message}</li>)}</ul>
        )}
      </div>
      {errors.length === 0 && spec.cloud_account_id && <Alert tone="success">Valid. Saving doesn&apos;t touch the cloud: the plan shows exactly what Terraform would create, and nothing is built until it&apos;s approved.</Alert>}
    </div>
  );
}

/* ------------------------------------------------------------------ plan changes */

const ACTION: Record<string, { label: string; tone: BadgeTone }> = {
  add: { label: "create", tone: "green" }, change: { label: "update", tone: "sky" }, replace: { label: "replace", tone: "amber" }, destroy: { label: "destroy", tone: "red" },
};

export function ChangesSummary({ changes }: { changes: PlanChanges }) {
  const s = changes.summary;
  if (!s) return <span className="text-xs text-slate-400">—</span>;
  if (!s.total) return <span className="text-xs text-slate-500">no changes</span>;
  return (
    <span className="flex flex-wrap gap-1">
      {s.add > 0 && <Badge tone="green">+{s.add} create</Badge>}
      {s.change > 0 && <Badge tone="sky">~{s.change} update</Badge>}
      {s.replace > 0 && <Badge tone="amber">±{s.replace} replace</Badge>}
      {s.destroy > 0 && <Badge tone="red">−{s.destroy} destroy</Badge>}
    </span>
  );
}

export function ChangesTable({ changes }: { changes: PlanChanges }) {
  const rows = changes.resources ?? [];
  if (!rows.length) return <p className="px-6 py-4 text-sm text-slate-500">No resource changes.</p>;
  const order = { destroy: 0, replace: 1, change: 2, add: 3 } as Record<string, number>;
  return (
    <table className="min-w-full text-sm">
      <tbody className="divide-y divide-slate-100">
        {[...rows].sort((a, b) => order[a.action] - order[b.action]).map((r) => (
          <tr key={r.address} className={cx((r.action === "destroy" || r.action === "replace") && "bg-red-50/40")}>
            <td className="w-28 px-6 py-2"><Badge tone={ACTION[r.action].tone}>{ACTION[r.action].label}</Badge></td>
            <td className="px-4 py-2 font-mono text-xs break-all text-slate-700">{r.address}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
