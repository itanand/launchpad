"use client";

import { ArrowLeft, ArrowRight, Check, Globe, Rocket } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useState } from "react";

import { Alert, Button, Card, Field, Input, Kbd, PageHeader, Select, Spinner, cx } from "@/components/ui";
import { useUser } from "@/components/UserProvider";
import { ApiError } from "@/lib/api";
import { portalApi, type PortalBench } from "@/lib/portal";

const STEPS = ["Address", "Apps", "First user"];
const LABEL = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/;
const DOMAIN = /^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$/;
const EMAIL = /^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/;

function guessZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  } catch {
    return "";
  }
}

export default function LaunchPage() {
  const router = useRouter();
  const user = useUser();
  const [benches, setBenches] = useState<PortalBench[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [step, setStep] = useState(0);
  const [policyId, setPolicyId] = useState("");
  const [kind, setKind] = useState<"subdomain" | "custom">("subdomain");
  const [sub, setSub] = useState("");
  const [parent, setParent] = useState("");
  const [custom, setCustom] = useState("");
  const [apps, setApps] = useState<string[]>([]);
  const [first, setFirst] = useState({ first_name: "", last_name: "", email: user.email, time_zone: guessZone(), country: "" });
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    portalApi.dashboard().then((d) => {
      const open = d.benches.filter((b) => b.available && b.sites_used < b.max_sites);
      setBenches(open);
      if (open[0]) {
        setPolicyId(open[0].policy_id);
        setParent(open[0].parent_domains[0] ?? "");
        setKind(open[0].parent_domains.length ? "subdomain" : "custom");
        setApps(open[0].allowed_apps.filter((a) => a === "erpnext"));
      }
    }).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load your servers"));
  }, []);

  const bench = useMemo(() => benches?.find((b) => b.policy_id === policyId), [benches, policyId]);
  const address = kind === "subdomain" ? (sub && parent ? `${sub}.${parent}` : "") : custom;
  const addressOk = kind === "subdomain" ? LABEL.test(sub) && !!parent : DOMAIN.test(custom);
  const userOk = EMAIL.test(first.email) && first.first_name.trim().length > 0;

  if (user.role !== "client_admin") return <Alert tone="warning">Only your organisation's portal admins can launch websites.</Alert>;
  if (error) return <Alert tone="error">{error}</Alert>;
  if (!benches) return <Spinner />;
  if (!benches.length) {
    return <Alert tone="warning" title="No server is available for a new website">Your servers have reached their website limit, or self-service isn't set up yet. Ask your 8848 Digital team.</Alert>;
  }

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const req = await portalApi.launch({
        policy_id: policyId, domain_kind: kind, apps,
        ...(kind === "subdomain" ? { subdomain: sub, parent_domain: parent } : { custom_domain: custom }),
        first_user: { ...first, email: first.email.trim(), time_zone: first.time_zone || undefined, country: first.country || undefined },
      });
      router.push(`/portal/requests/${req.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start the launch");
      setBusy(false);
    }
  }

  const toggle = (a: string, on: boolean) => {
    setApps((cur) => {
      let next = on ? [...cur, a] : cur.filter((x) => x !== a);
      if (on && a === "hrms" && bench?.allowed_apps.includes("erpnext") && !next.includes("erpnext")) next = ["erpnext", ...next];
      if (!on && a === "erpnext") next = next.filter((x) => x !== "hrms");
      return next;
    });
  };

  return (
    <>
      <PageHeader title="Launch a website" description="Three short steps. Your website is usually ready in 5 to 10 minutes." />
      <ol className="mb-6 flex flex-wrap gap-2">
        {STEPS.map((s, i) => (
          <li key={s} className={cx("flex items-center gap-2 rounded-full px-3 py-1 text-sm ring-1",
            i === step ? "bg-slate-950 text-white ring-slate-950" : i < step ? "bg-emerald-50 text-emerald-700 ring-emerald-200" : "text-slate-500 ring-slate-200")}>
            {i < step ? <Check className="size-3.5" /> : <span className="text-xs">{i + 1}</span>} {s}
          </li>
        ))}
      </ol>

      <Card className="max-w-2xl space-y-5 p-6">
        {step === 0 && (
          <>
            {benches.length > 1 && (
              <Field label="Server">
                <Select value={policyId} onChange={(e) => {
                  const b = benches.find((x) => x.policy_id === e.target.value);
                  setPolicyId(e.target.value);
                  setParent(b?.parent_domains[0] ?? "");
                  setApps((b?.allowed_apps ?? []).filter((a) => a === "erpnext"));
                }}>
                  {benches.map((b) => <option key={b.policy_id} value={b.policy_id}>{b.label} ({b.sites_used}/{b.max_sites})</option>)}
                </Select>
              </Field>
            )}
            {bench && bench.parent_domains.length > 0 && bench.allow_custom_domains && (
              <div className="flex gap-2">
                {(["subdomain", "custom"] as const).map((k) => (
                  <Button key={k} size="sm" variant={kind === k ? "primary" : "secondary"} onClick={() => setKind(k)}>
                    {k === "subdomain" ? "A name on our domain" : "My own domain"}
                  </Button>
                ))}
              </div>
            )}
            {kind === "subdomain" ? (
              <Field label="Website address" hint="Lowercase letters, digits and dashes." error={sub && !LABEL.test(sub) ? "Use lowercase letters, digits and dashes" : undefined}>
                <div className="flex items-center gap-2">
                  <Input value={sub} onChange={(e) => setSub(e.target.value.trim().toLowerCase())} placeholder="hr" className="w-48" autoFocus />
                  {bench && bench.parent_domains.length > 1 ? (
                    <Select className="w-auto" value={parent} onChange={(e) => setParent(e.target.value)}>
                      {bench.parent_domains.map((p) => <option key={p} value={p}>.{p}</option>)}
                    </Select>
                  ) : <span className="text-sm text-slate-600">.{parent}</span>}
                </div>
              </Field>
            ) : (
              <>
                <Field label="Your domain" error={custom && !DOMAIN.test(custom) ? "Enter a domain like erp.yourcompany.com" : undefined}>
                  <Input value={custom} onChange={(e) => setCustom(e.target.value.trim().toLowerCase())} placeholder="erp.yourcompany.com" autoFocus />
                </Field>
                <Alert tone="info" title="Point it to your server first">
                  At your DNS provider, add an <b>A record</b> for {custom || "your domain"} pointing to{" "}
                  {bench?.entry_ips.map((ip) => <Kbd key={ip}>{ip}</Kbd>)}. It can take a few minutes to take effect.
                </Alert>
              </>
            )}
            {address && addressOk && <p className="flex items-center gap-2 text-sm text-slate-600"><Globe className="size-4" /> https://{address}</p>}
          </>
        )}

        {step === 1 && bench && (
          <Field label="Apps" hint="Frappe is always included. You can add more apps later.">
            <div className="space-y-2">
              {bench.allowed_apps.length === 0 && <p className="text-sm text-slate-500">Only the Frappe framework is available on this server.</p>}
              {bench.allowed_apps.map((a) => (
                <label key={a} className="flex items-center gap-3 rounded-lg px-3 py-2 ring-1 ring-slate-200 hover:bg-slate-50">
                  <input type="checkbox" checked={apps.includes(a)} onChange={(e) => toggle(a, e.target.checked)} />
                  <span className="text-sm font-medium">{bench.app_titles[a] ?? a}</span>
                  <span className="text-xs text-slate-500">{a}</span>
                </label>
              ))}
            </div>
          </Field>
        )}

        {step === 2 && (
          <>
            <p className="text-sm text-slate-600">This person becomes the website's first administrator. They get an email to choose their password.</p>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="First name"><Input value={first.first_name} onChange={(e) => setFirst({ ...first, first_name: e.target.value })} autoFocus /></Field>
              <Field label="Last name"><Input value={first.last_name} onChange={(e) => setFirst({ ...first, last_name: e.target.value })} /></Field>
            </div>
            <Field label="Email" error={first.email && !EMAIL.test(first.email) ? "Enter an email address" : undefined}>
              <Input type="email" value={first.email} onChange={(e) => setFirst({ ...first, email: e.target.value })} />
            </Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Time zone" hint="Optional, e.g. Asia/Kolkata"><Input value={first.time_zone} onChange={(e) => setFirst({ ...first, time_zone: e.target.value.trim() })} /></Field>
              <Field label="Country" hint="Optional, e.g. India"><Input value={first.country} onChange={(e) => setFirst({ ...first, country: e.target.value })} /></Field>
            </div>
            <div className="rounded-lg bg-slate-50 p-4 text-sm ring-1 ring-slate-200">
              <div className="font-medium">Summary</div>
              <div className="mt-1 text-slate-600">https://{address} with {["frappe", ...apps].join(", ")}, on {bench?.label}.</div>
              {bench?.waits_for_window && <div className="mt-1 text-slate-600">It will be created in your next maintenance window.</div>}
            </div>
          </>
        )}

        {error && <Alert tone="error">{error}</Alert>}

        <div className="flex justify-between border-t border-slate-100 pt-4">
          <Button variant="ghost" onClick={() => (step ? setStep(step - 1) : router.push("/portal"))}>
            <ArrowLeft className="size-4" /> {step ? "Back" : "Cancel"}
          </Button>
          {step < 2 ? (
            <Button onClick={() => setStep(step + 1)} disabled={step === 0 && !addressOk}>Next <ArrowRight className="size-4" /></Button>
          ) : (
            <Button onClick={submit} loading={busy} disabled={!userOk}><Rocket className="size-4" /> Launch website</Button>
          )}
        </div>
      </Card>
    </>
  );
}
