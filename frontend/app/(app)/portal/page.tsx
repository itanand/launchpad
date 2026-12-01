"use client";

import { AppWindow, Archive, Download, ExternalLink, Globe, Lock, Plus, Trash2, Users } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { RequestStatus } from "@/components/portal";
import { Alert, Badge, Button, Card, CardHeader, EmptyState, Input, LinkButton, PageHeader, Select, Spinner, formatDate } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { bytes, portalApi, type PortalDashboard, type PortalSite } from "@/lib/portal";

function StatusDot({ site }: { site: PortalSite }) {
  const tone = site.status === "up" ? "green" : site.status === "down" ? "red" : "slate";
  const label = site.status === "up" ? "Up" : site.status === "down" ? "Down" : "Checking";
  return <Badge tone={tone} dot>{label}</Badge>;
}

function SslBadge({ ssl }: { ssl: PortalSite["ssl"] }) {
  if (!ssl) return <span className="text-slate-400">–</span>;
  if (ssl.error || ssl.days_left == null) return <Badge tone="amber">Check failed</Badge>;
  const d = Math.floor(ssl.days_left);
  return <Badge tone={d <= 14 ? "amber" : "green"}><Lock className="size-3" /> {d} days</Badge>;
}

function SiteActions({ site, admin, onChange }: { site: PortalSite; admin: boolean; onChange: () => void }) {
  const [mode, setMode] = useState<"app" | "delete" | null>(null);
  const [app, setApp] = useState(site.addable_apps[0] ?? "");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setMode(null);
      onChange();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  if (site.pending) return <RequestStatus req={site.pending} compact />;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        <a href={site.url} target="_blank" rel="noreferrer" className="inline-flex h-8 items-center gap-1.5 rounded-md px-3 text-[13px] font-medium text-slate-700 ring-1 ring-inset ring-slate-200 hover:bg-slate-50">
          <ExternalLink className="size-3.5" /> Open
        </a>
        <a href={site.backups_url} target="_blank" rel="noreferrer" title="Download backups from the site itself (sign in as a System Manager)"
           className="inline-flex h-8 items-center gap-1.5 rounded-md px-3 text-[13px] font-medium text-slate-700 ring-1 ring-inset ring-slate-200 hover:bg-slate-50">
          <Download className="size-3.5" /> Backups
        </a>
        {admin && site.can_backup && (
          <Button size="sm" variant="secondary" loading={busy && mode === null} onClick={() => run(() => portalApi.backup(site.site_name))}>
            <Archive className="size-3.5" /> Back up now
          </Button>
        )}
        {admin && site.addable_apps.length > 0 && (
          <Button size="sm" variant="secondary" onClick={() => setMode(mode === "app" ? null : "app")}><Plus className="size-3.5" /> Add app</Button>
        )}
        {admin && site.can_delete && (
          <Button size="sm" variant="danger" onClick={() => setMode(mode === "delete" ? null : "delete")}><Trash2 className="size-3.5" /> Delete</Button>
        )}
      </div>
      {mode === "app" && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg bg-slate-50 p-3 ring-1 ring-slate-200">
          <Select className="w-48" value={app} onChange={(e) => setApp(e.target.value)}>
            {site.addable_apps.map((a) => <option key={a}>{a}</option>)}
          </Select>
          <Button size="sm" loading={busy} onClick={() => run(() => portalApi.addApp(site.site_name, app))}>Add to {site.site_name}</Button>
          <span className="text-xs text-slate-500">A backup is taken first. The site is briefly in maintenance mode.</span>
        </div>
      )}
      {mode === "delete" && (
        <div className="space-y-2 rounded-lg bg-red-50 p-3 ring-1 ring-red-200">
          <p className="text-sm text-red-800">
            This deletes <b>{site.site_name}</b> and its data. A final backup is kept on the server. Type the address to confirm.
          </p>
          <div className="flex flex-wrap gap-2">
            <Input className="w-72" value={confirm} onChange={(e) => setConfirm(e.target.value)} placeholder={site.site_name} />
            <Button size="sm" variant="danger" loading={busy} disabled={confirm.trim().toLowerCase() !== site.site_name}
                    onClick={() => run(() => portalApi.deleteSite(site.site_name, confirm))}>
              Delete website
            </Button>
          </div>
        </div>
      )}
      {error && <Alert tone="error">{error}</Alert>}
    </div>
  );
}

export default function PortalHome() {
  const [data, setData] = useState<PortalDashboard | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    portalApi.dashboard().then(setData).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load your websites"));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Refresh while something is in progress.
  const busy = data?.sites.some((s) => s.pending) || data?.requests.some((r) => ["queued", "planning", "running"].includes(r.status));
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [busy, load]);

  if (error) return <Alert tone="error">{error}</Alert>;
  if (!data) return <Spinner />;
  const admin = data.role === "client_admin";
  const canLaunch = admin && data.benches.some((b) => b.available && b.sites_used < b.max_sites);

  return (
    <>
      <PageHeader
        eyebrow={data.client.name}
        title="Your websites"
        description="Your Frappe sites, their health and backups. Launch a new website in a few minutes."
        actions={admin && data.benches.length > 0 ? (
          <LinkButton href="/portal/launch" className={canLaunch ? "" : "pointer-events-none opacity-50"}><Plus className="size-4" /> Launch a website</LinkButton>
        ) : undefined}
      />

      {data.benches.length > 0 && (
        <div className="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {data.benches.map((b) => (
            <Card key={b.policy_id} className="p-5">
              <div className="flex items-start justify-between gap-2">
                <div className="font-medium">{b.label}</div>
                {b.production && <Badge tone="violet">Production</Badge>}
              </div>
              <div className="mt-3 flex items-baseline gap-1">
                <span className="text-2xl font-semibold">{b.sites_used}</span>
                <span className="text-sm text-slate-500">of {b.max_sites} added websites</span>
              </div>
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-100">
                <div className="h-full rounded-full bg-slate-900" style={{ width: `${Math.min(100, (100 * b.sites_used) / Math.max(1, b.max_sites))}%` }} />
              </div>
              {b.disk && <div className="mt-3 text-xs text-slate-500">Server storage {Math.round(b.disk.used_pct)}% used{b.disk.total_gb ? ` of ${Math.round(b.disk.total_gb)} GB` : ""}</div>}
              {b.waits_for_window && <div className="mt-1 text-xs text-slate-500">Changes run in your agreed maintenance window</div>}
              {b.problem && <Alert tone="warning" className="mt-3">{b.problem}</Alert>}
            </Card>
          ))}
        </div>
      )}

      <Card>
        <CardHeader title="Websites" description={`${data.sites.length} website${data.sites.length === 1 ? "" : "s"}`} />
        {data.sites.length === 0 ? (
          <EmptyState icon={AppWindow} title="No websites yet" description={data.benches.length ? "Launch your first website." : "Your 8848 Digital team hasn't set up a server for you yet."}
                      action={canLaunch ? <LinkButton href="/portal/launch"><Plus className="size-4" /> Launch a website</LinkButton> : undefined} />
        ) : (
          <ul className="divide-y divide-slate-100">
            {data.sites.map((s) => (
              <li key={s.site_name} className="space-y-3 px-6 py-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <Globe className="size-4 text-slate-400" />
                      <a href={s.url} target="_blank" rel="noreferrer" className="font-medium hover:underline">{s.site_name}</a>
                      <StatusDot site={s} />
                      {s.main && <Badge>Main site</Badge>}
                    </div>
                    <div className="mt-1 text-xs text-slate-500">
                      {s.bench}
                      {s.launched_at && <> · launched {formatDate(s.launched_at)}</>}
                    </div>
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {s.apps.map((a) => <Badge key={a.app} tone="brand">{a.app}{a.version ? ` ${a.version}` : ""}</Badge>)}
                    </div>
                  </div>
                  <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-5">
                    <div><dt className="text-xs text-slate-500">Uptime 30d</dt><dd>{s.uptime_30d != null ? `${s.uptime_30d}%` : "–"}</dd></div>
                    <div><dt className="text-xs text-slate-500">SSL</dt><dd><SslBadge ssl={s.ssl} /></dd></div>
                    <div><dt className="text-xs text-slate-500">Last backup</dt><dd>{s.backup ? formatDate(s.backup.at) : "–"}</dd></div>
                    <div><dt className="text-xs text-slate-500">Users</dt><dd>{s.usage?.users != null ? <>{s.usage.users}<span className="text-xs text-slate-500"> ({s.usage.active_users_30d ?? 0} active)</span></> : "–"}</dd></div>
                    <div><dt className="text-xs text-slate-500">Storage</dt><dd>{s.usage?.db_bytes != null ? bytes((s.usage.db_bytes ?? 0) + (s.usage.files_bytes ?? 0)) : "–"}</dd></div>
                  </dl>
                </div>
                <SiteActions site={s} admin={admin} onChange={load} />
              </li>
            ))}
          </ul>
        )}
      </Card>

      {data.requests.length > 0 && (
        <Card className="mt-6">
          <CardHeader title="Recent requests" description="What you asked for, and how it went" />
          <ul className="divide-y divide-slate-100">
            {data.requests.map((r) => (
              <li key={r.id} className="flex flex-wrap items-center justify-between gap-3 px-6 py-3 text-sm">
                <div className="min-w-0">
                  <Link href={`/portal/requests/${r.id}`} className="font-medium hover:underline">{r.label}: {r.site_name}</Link>
                  <div className="text-xs text-slate-500">{formatDate(r.created_at)}{r.requested_by ? ` · ${r.requested_by}` : ""}</div>
                </div>
                <RequestStatus req={r} compact />
              </li>
            ))}
          </ul>
        </Card>
      )}

      <div className="mt-6 flex flex-wrap gap-2 text-sm">
        <a href={portalApi.monthlyUrl} className="inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 ring-1 ring-slate-200 hover:bg-slate-50"><Download className="size-3.5" /> Monthly report (PDF)</a>
        <a href={portalApi.securityUrl} className="inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 ring-1 ring-slate-200 hover:bg-slate-50"><Download className="size-3.5" /> Security report (PDF)</a>
        <Link href="/portal/users" className="inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 ring-1 ring-slate-200 hover:bg-slate-50"><Users className="size-3.5" /> People</Link>
      </div>
    </>
  );
}
