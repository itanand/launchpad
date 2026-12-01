/** Client portal (Phase 21): types and API calls, for client users (/portal) and staff (launch policies). */

import { api } from "./api";

const json = (method: string, data: unknown): RequestInit => ({ method, body: JSON.stringify(data) });

export type PortalOp = "site_add" | "app_install" | "site_delete" | "backup";
export type PortalStatus = "queued" | "planning" | "waiting_window" | "running" | "succeeded" | "failed" | "refused";

export interface PortalRequest {
  id: string;
  op: PortalOp;
  label: string;
  site_name: string;
  status: PortalStatus;
  message: string | null;
  created_at: string;
  finished_at: string | null;
  requested_by: string | null;
  apps: string[] | null;
  app: string | null;
  stage: number;
  stages: string[] | null;
  email: { sent?: boolean; detail?: string; at?: string } | null;
  retried: boolean;
  closed: boolean;
  // staff only
  plan_run_id?: string | null;
  run_id?: string | null;
  deployment_id?: string;
  requested_by_email?: string | null;
  policy_revision?: number | null;
  first_user?: string | null;
}

export interface PortalSite {
  site_name: string;
  url: string;
  bench: string;
  policy_id: string | null;
  main: boolean;
  apps: { app: string; version: string | null }[];
  ssl: { days_left: number | null; error: boolean } | null;
  backup: { at: string; bytes: number; offsite: string } | null;
  usage: { users?: number; active_users_30d?: number; db_bytes?: number; files_bytes?: number } | null;
  status: "up" | "down" | "unknown";
  checked_at: string | null;
  uptime_30d: number | null;
  can_backup: boolean;
  can_delete: boolean;
  addable_apps: string[];
  backups_url: string;
  pending: PortalRequest | null;
  launched_at: string | null;
}

export interface PortalBench {
  policy_id: string;
  label: string;
  sites_used: number;
  max_sites: number;
  allowed_apps: string[];
  app_titles: Record<string, string>;
  parent_domains: string[];
  allow_custom_domains: boolean;
  entry_ips: string[];
  allow_app_install: boolean;
  allow_site_delete: boolean;
  production: boolean;
  waits_for_window: boolean;
  disk: { used_pct: number; total_gb: number | null } | null;
  available: boolean;
  problem: string | null;
}

export interface PortalDashboard {
  client: { id: string; name: string };
  role: "client_admin" | "client_viewer";
  sites: PortalSite[];
  benches: PortalBench[];
  requests: PortalRequest[];
}

export interface PortalUser {
  id: string;
  email: string;
  full_name: string;
  role: "client_admin" | "client_viewer";
  is_active: boolean;
  last_login_at: string | null;
  totp_enabled: boolean;
  created_at: string;
}

export interface LaunchBody {
  policy_id: string;
  domain_kind: "subdomain" | "custom";
  subdomain?: string;
  parent_domain?: string;
  custom_domain?: string;
  apps: string[];
  first_user: { email: string; first_name: string; last_name: string; time_zone?: string; country?: string };
}

export const portalApi = {
  dashboard: () => api<PortalDashboard>("/portal/dashboard"),
  launch: (body: LaunchBody) => api<PortalRequest>("/portal/sites", json("POST", body)),
  request: (id: string) => api<PortalRequest>(`/portal/requests/${id}`),
  addApp: (site: string, app: string) => api<PortalRequest>(`/portal/sites/${encodeURIComponent(site)}/apps`, json("POST", { app })),
  deleteSite: (site: string, confirm: string) =>
    api<PortalRequest>(`/portal/sites/${encodeURIComponent(site)}/delete`, json("POST", { confirm })),
  backup: (site: string) => api<PortalRequest>(`/portal/sites/${encodeURIComponent(site)}/backup`, { method: "POST" }),
  users: () => api<PortalUser[]>("/portal/users"),
  invite: (body: { email: string; full_name: string; password: string }) => api<PortalUser>("/portal/users", json("POST", body)),
  setActive: (id: string, is_active: boolean) => api<PortalUser>(`/portal/users/${id}`, json("PATCH", { is_active })),
  monthlyUrl: "/api/portal/reports/monthly.pdf",
  securityUrl: "/api/portal/reports/security.pdf",
};

// --------------------------------------------------------------------------- staff side

export interface LaunchPolicy {
  id: string;
  enabled: boolean;
  label: string;
  allowed_apps: string[];
  max_sites: number;
  min_free_disk_gb: number;
  parent_domains: string[];
  allow_custom_domains: boolean;
  allow_app_install: boolean;
  allow_site_delete: boolean;
  run_anytime: boolean;
  revision: number;
  approved_by: string | null;
  approved_at: string;
  dns_check: Record<string, { ok: boolean; resolved: string[]; expected: string[]; checked_at: string }>;
  sites_used: number;
  problem: string | null;
}

export interface LaunchPolicyView {
  eligible: boolean;
  why_not: string | null;
  production: boolean;
  bench_apps: string[];
  entry_ips: string[];
  policy: LaunchPolicy | null;
  requests: PortalRequest[];
  warnings?: string[];
}

export type LaunchPolicyIn = Omit<LaunchPolicy, "id" | "revision" | "approved_by" | "approved_at" | "dns_check" | "sites_used" | "problem">;

export const launchPolicyApi = {
  get: (deploymentId: string) => api<LaunchPolicyView>(`/deployments/${deploymentId}/launch-policy`),
  save: (deploymentId: string, body: LaunchPolicyIn) => api<LaunchPolicyView>(`/deployments/${deploymentId}/launch-policy`, json("PUT", body)),
  retry: (requestId: string) => api<PortalRequest>(`/launch-requests/${requestId}/retry`, { method: "POST" }),
  close: (requestId: string, note: string) => api<PortalRequest>(`/launch-requests/${requestId}/close`, json("POST", { note })),
  users: (clientId: string) => api<PortalUser[]>(`/clients/${clientId}/portal-users`),
  invite: (clientId: string, body: { email: string; full_name: string; password: string; role: string }) =>
    api<PortalUser>(`/clients/${clientId}/portal-users`, json("POST", body)),
  setActive: (clientId: string, userId: string, is_active: boolean) =>
    api<PortalUser>(`/clients/${clientId}/portal-users/${userId}`, json("PATCH", { is_active })),
};

export function bytes(n: number | null | undefined): string {
  if (n == null) return "–";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}
