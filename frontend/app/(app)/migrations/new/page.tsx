"use client";

import { ArrowRightLeft } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";

import { Alert, Button, Card, Field, Input, PageHeader, Select, Spinner, Textarea } from "@/components/ui";
import { ApiError, deploymentsApi, migrationsApi } from "@/lib/api";
import type { DeploymentSummary } from "@/lib/types";

function Form() {
  const router = useRouter();
  const params = useSearchParams();
  const [deps, setDeps] = useState<DeploymentSummary[] | null>(null);
  const [target, setTarget] = useState(params.get("target") ?? "");
  const [targetSite, setTargetSite] = useState("");
  const [sourceKind, setSourceKind] = useState<"setup" | "s3">("setup");
  const [source, setSource] = useState(params.get("source") ?? "");
  const [sourceSite, setSourceSite] = useState("");
  const [transfer, setTransfer] = useState<"direct" | "s3">("direct");
  const [sourceAddress, setSourceAddress] = useState("");
  const [bucket, setBucket] = useState("");
  const [region, setRegion] = useState("");
  const [endpoint, setEndpoint] = useState("");
  const [prefix, setPrefix] = useState("");
  const [names, setNames] = useState("");
  const [accessKey, setAccessKey] = useState("");
  const [secretKey, setSecretKey] = useState("");
  const [declaredVersion, setDeclaredVersion] = useState("");
  const [declaredApps, setDeclaredApps] = useState("erpnext");
  const [rootPw, setRootPw] = useState("");
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    deploymentsApi.list().then(setDeps).catch(() => setDeps([]));
  }, []);
  const targetDep = useMemo(() => deps?.find((d) => d.id === target), [deps, target]);
  const sources = useMemo(() => (deps ?? []).filter((d) => targetDep && d.client_id === targetDep.client_id), [deps, targetDep]);
  const usesS3 = sourceKind === "s3" || transfer === "s3";

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const body: Record<string, unknown> = {
        target_deployment_id: target, target_site: targetSite || null, source_kind: sourceKind, notes: notes || null,
        target_db_root_password: rootPw || null,
      };
      if (sourceKind === "setup") Object.assign(body, { source_deployment_id: source, source_site: sourceSite || null, transfer, source_address: sourceAddress || null });
      else Object.assign(body, { source_site: sourceSite || null, declared: { frappe_version: declaredVersion, apps: declaredApps.split(/[\s,]+/).filter(Boolean) } });
      if (usesS3) {
        Object.assign(body, {
          s3: { bucket: bucket || null, region: region || null, endpoint_url: endpoint || null, prefix: prefix || null, names: names.split(/[\s,]+/).filter(Boolean) },
          s3_access_key_id: accessKey || null, s3_secret_access_key: secretKey || null,
        });
      }
      const mig = await migrationsApi.create(body);
      router.push(`/migrations/${mig.id}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not create the migration");
      setBusy(false);
    }
  }

  if (!deps) return <Spinner />;
  return (
    <>
      <PageHeader title="New migration" description="Nothing runs yet. Next you run a read-only compatibility check, then approve the migration." />
      <div className="grid gap-6 lg:grid-cols-2">
        <Card className="space-y-4 p-6">
          <h3 className="font-semibold">Target: where the site moves to</h3>
          <Field label="Target setup" hint="A Launchpad install that has finished, or a scanned existing setup.">
            <Select value={target} onChange={(e) => { setTarget(e.target.value); setSource(""); }}>
              <option value="">Pick a setup…</option>
              {deps.map((d) => <option key={d.id} value={d.id}>{d.client_name} · {d.site_name} ({d.name})</option>)}
            </Select>
          </Field>
          <Field label="Target site" hint={`Default: ${targetDep?.site_name ?? "the setup's site"}. Its data is replaced (a backup of it is taken first).`}>
            <Input value={targetSite} onChange={(e) => setTargetSite(e.target.value)} placeholder={targetDep?.site_name ?? ""} />
          </Field>
          <Field label="Target MariaDB root password" hint="Only if Launchpad doesn't hold it (existing setups). Stored encrypted, never shown again.">
            <Input type="password" autoComplete="new-password" value={rootPw} onChange={(e) => setRootPw(e.target.value)} />
          </Field>
        </Card>

        <Card className="space-y-4 p-6">
          <h3 className="font-semibold">Source: where the site runs now</h3>
          <div className="flex gap-4 text-sm">
            <label className="flex items-center gap-2"><input type="radio" checked={sourceKind === "setup"} onChange={() => setSourceKind("setup")} /> A setup in Launchpad</label>
            <label className="flex items-center gap-2"><input type="radio" checked={sourceKind === "s3"} onChange={() => setSourceKind("s3")} /> Backup files in the client&apos;s S3</label>
          </div>
          {sourceKind === "setup" ? (
            <>
              <Field label="Source setup" hint="Same client. Add the client's current server as an existing setup and scan it first.">
                <Select value={source} onChange={(e) => setSource(e.target.value)} disabled={!target}>
                  <option value="">{target ? "Pick a setup…" : "Pick the target first"}</option>
                  {sources.map((d) => <option key={d.id} value={d.id}>{d.site_name} ({d.name}){d.kind === "existing" ? " · existing" : ""}</option>)}
                </Select>
              </Field>
              <Field label="Source site" hint="Default: the setup's site.">
                <Input value={sourceSite} onChange={(e) => setSourceSite(e.target.value)} />
              </Field>
              <Field label="Transfer">
                <Select value={transfer} onChange={(e) => setTransfer(e.target.value as "direct" | "s3")}>
                  <option value="direct">Server to server (the target pulls over SSH with a temporary key)</option>
                  <option value="s3">Through the client&apos;s S3 bucket</option>
                </Select>
              </Field>
              {transfer === "direct" && (
                <Field label="Source address the target connects to" hint="Optional. Default: the source's public IP. Port 22 on the source must accept the target.">
                  <Input value={sourceAddress} onChange={(e) => setSourceAddress(e.target.value)} placeholder="e.g. 10.0.1.15" />
                </Field>
              )}
            </>
          ) : (
            <>
              <Field label="Frappe version of the backup" hint="Launchpad reads the real versions only after the restore.">
                <Input value={declaredVersion} onChange={(e) => setDeclaredVersion(e.target.value)} placeholder="15.40.1" />
              </Field>
              <Field label="Apps installed on the site (besides frappe)">
                <Input value={declaredApps} onChange={(e) => setDeclaredApps(e.target.value)} placeholder="erpnext, hrms" />
              </Field>
              <Field label="Original site name (optional)">
                <Input value={sourceSite} onChange={(e) => setSourceSite(e.target.value)} />
              </Field>
            </>
          )}
        </Card>

        {usesS3 && (
          <Card className="space-y-4 p-6 lg:col-span-2">
            <h3 className="font-semibold">Client&apos;s S3 bucket</h3>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Bucket" hint="Blank: the target's backup bucket."><Input value={bucket} onChange={(e) => setBucket(e.target.value)} /></Field>
              <Field label="Region"><Input value={region} onChange={(e) => setRegion(e.target.value)} placeholder="ap-south-1" /></Field>
              <Field label="Endpoint URL (S3-compatible only)"><Input value={endpoint} onChange={(e) => setEndpoint(e.target.value)} /></Field>
              <Field label="Folder (prefix)" hint={sourceKind === "s3" ? "Where the backup files are." : "Blank: <client>/migrations/<id>."}>
                <Input value={prefix} onChange={(e) => setPrefix(e.target.value)} />
              </Field>
              {sourceKind === "s3" && (
                <Field label="File names (optional)" hint="Blank: the newest database, files, private files and config backups in the folder." className="sm:col-span-2">
                  <Input value={names} onChange={(e) => setNames(e.target.value)} />
                </Field>
              )}
              <Field label="Access key ID" hint="Blank: reuse the target's backup keys."><Input value={accessKey} onChange={(e) => setAccessKey(e.target.value)} autoComplete="off" /></Field>
              <Field label="Secret access key"><Input type="password" value={secretKey} onChange={(e) => setSecretKey(e.target.value)} autoComplete="new-password" /></Field>
            </div>
          </Card>
        )}

        <Card className="space-y-4 p-6 lg:col-span-2">
          <Field label="Notes"><Textarea rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
          {error && <Alert tone="error">{error}</Alert>}
          <div className="flex justify-end">
            <Button onClick={submit} loading={busy} disabled={!target || (sourceKind === "setup" && !source)}>
              <ArrowRightLeft className="size-4" /> Create migration
            </Button>
          </div>
        </Card>
      </div>
    </>
  );
}

export default function NewMigrationPage() {
  return (
    <Suspense fallback={<Spinner />}>
      <Form />
    </Suspense>
  );
}
