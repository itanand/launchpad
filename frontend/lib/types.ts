export type UserRole = "admin" | "engineer" | "client_admin" | "client_viewer";

/** Phase 21: client portal accounts belong to one client and use only /portal. */
export const isClientRole = (role: UserRole) => role === "client_admin" || role === "client_viewer";

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: UserRole;
  is_active: boolean;
  last_login_at: string | null;
  created_at: string;
  must_change_password: boolean;
  totp_enabled: boolean;
  client_id?: string | null;
}

/** The signed-in user (Phase 17): what they still have to set up, and which clients they can see. */
export interface Me extends User {
  setup_required: "password" | "2fa" | null;
  two_factor_required: boolean;
  client_ids: string[] | null;
  client_name?: string | null;
  session_ip: string | null;
  // Phase 20A: the corner badge
  session_place: string | null;
  session_geo: GeoInfo | null;
  previous_sign_in: { at: string; ip: string | null; place: string | null; method: string } | null;
}

/** Local DB-IP Lite lookup (Phase 20A): never sent to a third party. */
export interface GeoInfo {
  private?: boolean;
  label?: string;
  country_code?: string;
  country?: string;
  region?: string;
  city?: string;
  asn?: number;
  org?: string;
}

export interface LoginResponse {
  user: User | null;
  access_token: string | null;
  token_type: string;
  mfa_required: boolean;
  mfa_token: string | null;
}

export interface AuthProviders {
  google: boolean;
  password: boolean;
}

export interface TotpSetup {
  secret: string;
  otpauth_uri: string;
  qr_svg: string;
}

export interface UserSessionInfo {
  id: string;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  auth_method: string;
  mfa: boolean;
  ip_address: string | null;
  user_agent: string | null;
  current: boolean;
}

export interface ClientAccess {
  user_id: string;
  all_clients: boolean;
  client_ids: string[];
}

export interface Client {
  id: string;
  name: string;
  code: string;
  contact_name: string | null;
  contact_email: string | null;
  notes: string | null;
  created_at: string;
  deployment_count: number;
  has_ssh_key: boolean;
  /** Phase 16: agreed maintenance windows (production changes start only inside one). */
  timezone: string;
  maintenance_windows: MaintenanceWindow[];
}

export interface MaintenanceWindow { days: number[]; start: string; minutes: number }

export interface SshKey {
  exists: boolean;
  public_key: string | null;
  fingerprint: string | null;
  comment: string | null;
  created_at: string | null;
}

export type ServerRole = "web" | "app" | "db";
export type Environment = "production" | "staging" | "development";
export type Tier = 1 | 2 | 3;
export type DeploymentStatus =
  | "draft"
  | "validated"
  | "preflight_passed"
  | "planned"
  | "approved"
  | "running"
  | "succeeded"
  | "failed";

export interface AppSpec {
  name: string;
  repo?: string | null;
  branch?: string | null;
}

export type BackupFrequency = "daily" | "twice_daily" | "weekly";

export interface BackupSettings {
  enabled: boolean;
  frequency: BackupFrequency;
  retention_days: number;
  local_retention_days: number;
  s3_bucket: string | null;
  s3_region: string | null;
  s3_endpoint_url: string | null;
  s3_prefix: string | null;
}

export interface Server {
  id: string;
  hostname: string;
  public_ip: string | null;
  private_ip: string | null;
  ssh_port: number;
  ssh_user: string;
  roles: ServerRole[];
  vcpu: number | null;
  ram_gb: number | null;
  disk_gb: number | null;
  environment: Environment;
  os_name: string | null;
  os_version: string | null;
}

export interface DeploymentSummary {
  id: string;
  client_id: string;
  client_name: string;
  name: string;
  site_name: string;
  frappe_version: string;
  tier: Tier;
  status: DeploymentStatus;
  server_count: number;
  is_production: boolean;
  created_at: string;
  /** install = set up by Launchpad; existing = a client's running setup that Launchpad only monitors. */
  kind: "install" | "existing";
  project_id: string | null;
  project_name: string | null;
  stage_id: string | null;
  stage_name: string | null;
}

export interface Deployment extends DeploymentSummary {
  apps: AppSpec[];
  ssl_enabled: boolean;
  ssl_email: string | null;
  backup: BackupSettings;
  has_backup_credentials: boolean;
  servers: Server[];
  bench_user: string | null;
  bench_path: string | null;
  discovery: Discovery | null;
  /** Phase 16: set when this is a second bench on another deployment's server. */
  host_deployment_id: string | null;
  extra_sites: ExtraSite[];
}

export interface ExtraSite {
  site_name: string;
  apps: string[];
  ssl: boolean;
  created_at: string;
  cert?: { days_left: number | null; error: string | null; checked_at: string };
}

export interface ProjectStage {
  id: string;
  name: string;
  position: number;
  is_production: boolean;
  setup_count: number;
}

export interface Project {
  id: string;
  client_id: string;
  name: string;
  description: string | null;
  created_at: string;
  stages: ProjectStage[];
  setup_count: number;
}

export interface FoundBench {
  path: string;
  name: string;
  user: string;
  sites: string[];
  apps: { app: string; version: string }[];
  frappe_version: string;
  python: string;
  ports: Record<string, number | null>;
  supervisor_conf: boolean;
  nginx_conf: boolean;
}

export interface ScannedServer {
  os: string;
  python3: string | null;
  benches: FoundBench[];
  services: Record<string, boolean>;
  listening: number[];
  new_bench: { name: string; path: string; ports: Record<string, number> } | null;
  monitored_bench: string | null;
}

export interface Discovery {
  scanned_at: string | null;
  servers: Record<string, ScannedServer>;
}

export interface ExistingServerInput {
  hostname: string;
  public_ip: string;
  private_ip: string;
  ssh_port: number;
  ssh_user: string;
  roles: ServerRole[];
}

export interface Issue {
  loc: string;
  message: string;
}

export interface ValidationResult {
  valid: boolean;
  errors: Issue[];
  warnings: Issue[];
}

export interface Meta {
  frappe_versions: { value: string; label: string; branch: string }[];
  known_apps: { name: string; label: string; repo: string; requires?: string[] }[];
  tiers: Record<string, string>;
  minimums: { vcpu: number; ram_gb: number; disk_gb: number };
  recommended_ram_gb: number;
  default_ssh_user: string;
  supported_os: Record<string, string[]>;
  prerequisites: VersionPrereq[];
  csv_columns: string[];
}

export interface PlatformPrereq {
  os: string;
  python: string;
  node: string;
  yarn: string;
  mariadb: string;
  redis: string;
  wkhtmltopdf: string;
}

export interface VersionPrereq {
  value: string;
  label: string;
  platforms: PlatformPrereq[];
}

export type RunKind = "preflight" | "plan" | "execute" | "verify" | "usage" | "restore_test" | "security_scan" | "harden_plan" | "harden" | "patch_plan" | "patch" | "app_deploy" | "app_action" | "migration_check" | "migration" | "migration_rollback" | "day2_plan" | "day2";
export type RunStatus = "pending" | "awaiting_approval" | "approved" | "running" | "succeeded" | "failed" | "cancelled";
export type CheckStatus = "pass" | "fail" | "warn" | "skip";

export interface Check {
  id: string;
  label: string;
  status: CheckStatus;
  detail: string;
  // Security scan checks (Phase 19) also carry these.
  category?: SecurityCategory;
  severity?: SecuritySeverity | null;
  fix?: string;
  fix_tag?: string | null;
}

export type SecuritySeverity = "critical" | "high" | "medium" | "low";
export type SecurityCategory = "access" | "network" | "updates" | "services" | "files" | "frappe" | "vulnerabilities" | "site";

export interface SecuritySummary {
  pass: number;
  warn: number;
  fail: number;
  skip: number;
  passed: boolean;
  score: number | null;
  grade: string | null;
  failed_by_severity: Record<SecuritySeverity, number>;
}

export interface HardenTag {
  tag: string;
  label: string;
  notice: string | null;
  existing_ok: boolean;
}

export interface ServerSecurityLive {
  server_id: string;
  hostname: string;
  state: {
    collected_at: string;
    stale: boolean;
    score: number | null;
    grade: string | null;
    security_updates: number;
    security_updates_since: string | null;
    failed_logins_1h: number | null;
    reboot_required: boolean;
    findings: Check[];
    packages: { name: string; version?: string; security: boolean }[];
  } | null;
}

export interface SecurityOpSummary {
  id: string;
  kind: RunKind;
  status: RunStatus;
  created_at: string;
  finished_at: string | null;
  approved_at: string | null;
  params: Record<string, unknown> | null;
  summary: Record<string, unknown> | null;
}

export interface DeploymentSecurity {
  production: boolean;
  existing: boolean;
  auto_updates: "on" | "off";
  tags: HardenTag[];
  suggested: string[];
  history: { run_id: string; at: string; score: number | null; grade: string | null; fail: number; critical: number }[];
  servers: ServerSecurityLive[];
  certificate: { days_left: number | null; checked_at: string; error: string | null } | null;
  runs: SecurityOpSummary[];
}

export interface SecurityOverviewRow {
  deployment_id: string;
  site_name: string;
  client_name: string;
  tier: number;
  kind: string;
  production: boolean;
  servers: number;
  running: boolean;
  last_scan: {
    run_id: string;
    finished_at: string | null;
    score: number | null;
    grade: string | null;
    pass: number;
    warn: number;
    fail: number;
    failed_by_severity: Record<SecuritySeverity, number>;
  } | null;
  live: { servers_reporting: number; security_updates: number; reboot_required: number; cert_days_left: number | null };
}

export interface PreflightServer {
  hostname: string;
  address: string;
  // Verify runs add a pseudo-server for the site itself, with roles ["site"].
  roles: (ServerRole | "site")[];
  checks: Check[];
}

export interface RunSummaryCounts {
  pass: number;
  fail: number;
  warn: number;
  skip: number;
  passed: boolean;
}

export interface RunSummary {
  id: string;
  deployment_id: string;
  kind: RunKind;
  status: RunStatus;
  requested_by_name: string | null;
  approved_by_name: string | null;
  approved_at: string | null;
  plan_run_id: string | null;
  resumed_from_run_id: string | null;
  start_at_step: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error_summary: string | null;
  summary: (RunSummaryCounts & Partial<DeployCounts>) | null;
  site_name: string | null;
  client_name: string | null;
}

export interface RunStep {
  position: number;
  name: string;
  status: "pending" | "running" | "succeeded" | "failed" | "skipped";
  started_at: string | null;
  finished_at: string | null;
  log: string;
  error_message: string | null;
}

export interface PlanTask {
  step: string;
  task: string;
  host: string;
  status: "changed" | "failed" | "skipped" | "unreachable";
  diff: string;
  message: string;
}

export interface DeployCounts {
  changed: number;
  ok: number;
  skipped: number;
  failed: number;
  unreachable: number;
  noop: boolean;
}

export interface RunFailure {
  step: number | null;
  step_name: string | null;
  excerpt: string;
  hint: string | null;
}

export type InstalledInfo = Record<string, { software: Record<string, string>; apps: { app: string; version: string }[] }>;

export interface Run extends RunSummary {
  result:
    | { servers: PreflightServer[]; summary: RunSummaryCounts }
    | {
        tasks: PlanTask[];
        summary: DeployCounts;
        installed?: InstalledInfo;
        failure?: RunFailure;
      }
    | null;
  steps: RunStep[];
  // Security plans/runs (Phase 19): hardening tags, patch scope, downtime window.
  params?: Record<string, unknown> | null;
}

/* ------------------------------------------------------------------ reports */

export interface ReportListItem {
  deployment_id: string;
  site_name: string;
  client_name: string;
  tier: Tier;
  frappe_version: string;
  installed_at: string | null;
  verification: RunStatus | null;
}

export interface ReportSection {
  title: string;
  text?: string;
  kv?: [string, string][];
  table?: [string[], string[][]];
}

export interface HandoverReport {
  generated_at: string;
  client: { name: string; code: string; contact: string | null; email: string | null };
  deployment: { id: string; name: string; site_name: string; url: string; frappe_version: string; tier: Tier; layout: string; apps: string[]; ssl: string; production: boolean };
  verification: { run_id: string; status: RunStatus; finished_at: string; summary: RunSummaryCounts | null } | null;
  install: { run_id: string; approved_by: string | null; approved_at: string; finished_at: string };
  sections: ReportSection[];
}

/* ------------------------------------------------------------------ audit */

export interface AuditEntry {
  id: string;
  created_at: string;
  actor_email: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  details: Record<string, unknown>;
  ip_address: string | null;
  user_agent: string | null;
}

export interface AuditPage {
  total: number;
  actions: string[];
  items: AuditEntry[];
}

/* ------------------------------------------------------------------ sizing (Phase 7) */

export const MODULES = [
  "accounting", "selling", "buying", "stock", "manufacturing", "projects", "crm", "assets",
  "quality", "support", "website", "ecommerce", "pos", "hr", "payroll", "other",
] as const;
export type Module = (typeof MODULES)[number];
export type JobLoad = "low" | "medium" | "high";

export interface IntakeSpec {
  total_users: number;
  concurrent_users: number;
  modules: Module[];
  integrations: string[];
  background_jobs: JobLoad;
  data_volume_gb: number;
  yearly_growth_gb: number;
  transactions_per_day: number | null;
  production: boolean;
  high_availability: boolean;
  frappe_version: string | null;
  notes: string | null;
}

export interface SizedServer {
  role: "all" | "web" | "app" | "db";
  roles: ServerRole[];
  count: number;
  vcpu: number;
  ram_gb: number;
  disk_gb: number;
}

export interface TierLayout {
  servers: SizedServer[];
  totals: { vcpu: number; ram_gb: number; disk_gb: number };
  server_count: number;
  notes?: string[];
}

export interface Recommendation {
  recommended_tier: Tier;
  reason: string;
  reasons: string[];
  demand: Record<string, number>;
  tiers: Record<"1" | "2" | "3", TierLayout>;
  warnings: string[];
  apps: string[];
}

export interface Intake {
  id: string;
  client_id: string;
  client_name: string;
  name: string;
  source: "form" | "claude";
  data: IntakeSpec;
  recommendation: Recommendation;
  created_at: string;
}

export interface IntakeDraft {
  data: Partial<Record<keyof IntakeSpec, unknown>>;
  assumptions: string[];
  missing: string[];
  model: string;
}

/* ------------------------------------------------------------------ pricing (Phase 8) */

export interface CatalogStatus {
  provider: string;
  label: string;
  region: string;
  configured: boolean;
  status: "ok" | "error" | "never";
  error: string | null;
  fetched_at: string | null;
  count: number;
  stale: boolean;
  source: string | null;
}

export interface PricedServer extends SizedServer {
  sku: string | null;
  sku_vcpu?: number;
  sku_ram_gb?: number;
  compute_monthly?: number;
  storage_monthly?: number | null;
  storage_note?: string;
  monthly_each?: number;
  monthly_total?: number;
  note?: string;
}

export interface ProviderEstimate {
  provider: string;
  label: string;
  region: string;
  fetched_at: string | null;
  status: string;
  error: string | null;
  tiers: Partial<Record<"1" | "2" | "3", { servers: PricedServer[]; monthly_total: number; complete: boolean }>>;
}

export interface CostEstimate {
  generated_at: string;
  recommended_tier: Tier;
  currency: "USD";
  providers: ProviderEstimate[];
  cheapest: Record<"1" | "2" | "3", string | null>;
  disclaimer: string;
  intake: { id: string; name: string; client_name: string };
}

/* ------------------------------------------------------------------ optimization (Phase 9) */

export interface Stat { avg: number | null; p95: number | null; max: number | null; samples: number }

export interface ServerUsage {
  source: "sysstat" | "node_exporter" | "monitoring agent" | "none";
  window_days: number | null;
  window_hours?: number;
  cpu: Stat;
  mem: Stat;
  net_kbps: Stat;
  disk_size_gb: number | null;
  disk_used_gb: number | null;
}

export interface PriceOption { provider: string; label: string; region: string; sku: string; monthly: number; saving?: number }

export interface OptimizedServer {
  id: string;
  hostname: string;
  roles: ServerRole[];
  environment: Environment;
  provider: string | null;
  region: string | null;
  instance_type: string | null;
  monthly_cost_usd: number | null;
  usage: ServerUsage | null;
  analysis: {
    flags: string[];
    confidence: string;
    current: { vcpu: number; ram_gb: number; disk_gb: number };
    recommended: { vcpu: number; ram_gb: number; disk_gb: number } | null;
    notes: string[];
  };
  savings: { current_monthly: number | null; current_basis: string; same_provider: PriceOption | null; cheapest: PriceOption | null };
}

export interface OptimizationReport {
  client: { id: string; name: string; code: string };
  generated_at: string;
  totals: { current: number; same_provider: number; cheapest: number; known: number };
  prices_from: string[];
  providers: ProviderTotal[];
  deployments: {
    id: string;
    site_name: string;
    tier: Tier;
    status: DeploymentStatus;
    usage_run: { id: string; finished_at: string } | null;
    servers: OptimizedServer[];
  }[];
}

/* ------------------------------------------------------------------ integration settings */

export interface IntegrationSetting {
  key: string;
  label: string;
  group: string;
  secret: boolean;
  help: string;
  set_here: boolean;
  value: string | null;
  updated_at: string | null;
  inherited_from: "all clients" | "env" | "none";
  inherited_value: string | null;
}

/* ------------------------------------------------------------------ dashboard */

export interface DashboardSummary {
  counts: { clients: number; deployments: number; servers: number; production_deployments: number; intakes: number; reports: number; price_catalogs: number };
  by_tier: Record<"1" | "2" | "3", number>;
  by_status: Record<string, number>;
  health: { healthy: number; issues: number; unverified: number };
  attention: {
    deployment_id: string;
    site_name: string;
    client_name: string;
    production: boolean;
    kind: "approval" | "failed_install" | "verify_failed";
    run_id: string;
    text: string;
    at: string | null;
  }[];
  runs_7d: Partial<Record<RunStatus, number>>;
  recent_runs: { id: string; kind: RunKind; status: RunStatus; created_at: string; site_name: string; client_name: string }[];
  pricing: { provider: string; label: string; region: string; status: string; fetched_at: string | null; stale: boolean }[];
}

/* ------------------------------------------------------------------ monitoring agents (Phase 10) */

export type AgentState = "online" | "stale" | "offline" | "never" | "revoked" | "unregistered";

export interface ServiceHealth { up: boolean; [k: string]: unknown }

export interface MetricPoint {
  collected_at: string;
  cpu_pct: number | null;
  load1: number | null;
  mem_used_pct: number | null;
  mem_total_mb: number | null;
  swap_used_pct: number | null;
  disk_used_pct: number | null;
  disk_total_gb: number | null;
  net_rx_bps: number | null;
  net_tx_bps: number | null;
  services: Partial<Record<"mariadb" | "redis" | "nginx" | "supervisor", ServiceHealth>>;
}

export interface MonitoredServer {
  server_id: string;
  hostname: string;
  roles: ServerRole[];
  environment: Environment;
  deployment_id: string;
  site_name: string;
  client_id: string;
  client_name: string;
  agent: {
    status: "active" | "revoked";
    token_prefix: string;
    agent_version: string | null;
    reported_hostname: string | null;
    last_ip: string | null;
    last_error: string | null;
    last_heartbeat_at: string | null;
    last_collection_at: string | null;
    created_at: string;
    rotated_at: string | null;
    revoked_at: string | null;
  } | null;
  health: { state: AgentState; collecting: boolean; heartbeat_age_seconds?: number };
  config: { interval_seconds: number; raw_retention_days: number; rollup_retention_days: number };
  latest: MetricPoint | null;
}

export interface RollupPoint {
  hour: string;
  samples: number;
  cpu_avg: number | null;
  cpu_max: number | null;
  mem_avg: number | null;
  mem_max: number | null;
  disk_max: number | null;
  net_rx_avg: number | null;
  net_tx_avg: number | null;
  service_down: Record<string, number>;
}

export interface MetricHistory {
  server_id: string;
  hostname: string;
  range: string;
  resolution: "raw" | "hourly";
  points: (MetricPoint | RollupPoint)[];
}

/* ------------------------------------------------------------------ Frappe monitoring (Phase 10) */

export type HealthStatus = "ok" | "warn" | "fail" | "unknown";

export interface HealthCheck { id: string; label: string; status: HealthStatus; detail: string }

export interface FrappeJob {
  id: string;
  queue: string;
  method: string;
  site: string;
  enqueued_at: string | null;
  started_at: string | null;
  ended_at: string | null;
  running_seconds: number | null;
  error: string;
}

export interface FrappeBenchInfo {
  server_id: string;
  collected_at: string | null;
  probe_version: string | null;
  queues: { name: string; queued: number; running: number; failed: number }[];
  workers: { name: string; state: string; queues: string[]; current_job: string | null; last_heartbeat: string | null }[];
  failed_jobs: FrappeJob[];
  long_running: FrappeJob[];
  errors: string[];
}

export interface FrappeSiteInfo {
  id: string;
  site_name: string;
  deployment_id: string;
  server_id: string | null;
  first_seen_at: string;
  collected_at: string | null;
  apps: { app: string; version: string; branch: string }[];
  frappe_version: string | null;
  erpnext_version: string | null;
  scheduler: { disabled?: boolean; inactive?: boolean; last_run_at?: string | null; maintenance_mode?: boolean; paused?: boolean };
  error_log: { last_hour?: number; last_day?: number; latest?: { name: string; at: string; method: string; error: string }[] };
  scheduled_job_failures: { last_day?: number; latest?: { job: string; at: string; error: string }[] };
  checks: HealthCheck[];
  status: HealthStatus;
  backup?: BackupInfo;
}

export interface BackupFile {
  name: string;
  kind: string;
  partial: boolean;
  encrypted: boolean;
  bytes: number;
  taken_at: string;
  integrity: "pending" | "ok" | "warn" | "failed" | "skipped";
  integrity_detail: string | null;
  verified_at: string | null;
  stats: { uncompressed_bytes?: number; tables?: number; files?: number };
  offsite: "not_configured" | "unknown" | "confirmed" | "missing" | "mismatch";
  local_present: boolean;
}

export interface BackupInfo {
  status: HealthStatus;
  checks: HealthCheck[];
  latest: BackupFile[];
  history: { name: string; bytes: number; taken_at: string; integrity: string; offsite: string; local_present: boolean }[];
  local_bytes: number;
  local_count: number;
  offsite: { configured?: boolean; target?: string; checked_at?: string | null; objects?: number; bytes?: number; error?: string | null };
  last_run: { ok?: boolean; started_at?: string | null; finished_at?: string | null; error?: string | null; s3?: string };
  checker: { checked_at?: string | null; version?: string | null };
  last_restore_test: { run_id: string; at: string; ok: boolean; backup: string | null; detail: string } | null;
}

export interface FrappeOverview {
  deployments: {
    deployment_id: string;
    site_name: string;
    client_name: string;
    probe_interval_seconds: number;
    bench: FrappeBenchInfo | null;
    bench_checks: HealthCheck[];
    sites: FrappeSiteInfo[];
  }[];
}

export interface ServerFrappe {
  server_id: string;
  hostname: string;
  probe_interval_seconds: number;
  bench: FrappeBenchInfo | null;
  bench_checks: HealthCheck[];
  sites: FrappeSiteInfo[];
  history: { collected_at: string; queued: number; running: number; failed: number; workers: number; busy_workers: number; long_running: number; errors_last_hour: number }[];
  version_events: { site: string; app: string; old_version: string | null; new_version: string | null; note: string; at: string }[];
}

/* ------------------------------------------------------------------ central dashboard + alerts (Phase 10) */

export type Severity = "warning" | "critical";
export type IncidentStatus = "open" | "acknowledged" | "resolved";

export interface IncidentCounts { critical: number; warning: number; acknowledged: number }
export interface IncidentBrief { count: number; worst: Severity | null }

export interface OverviewServer {
  server_id: string;
  hostname: string;
  roles: ServerRole[];
  environment: Environment;
  deployment_id: string;
  site_name: string;
  client_id: string;
  client_name: string;
  state: AgentState;
  last_heartbeat_at: string | null;
  latest: MetricPoint | null;
  services_down: string[];
  spark: { start: string; bucket_minutes: number; cpu: (number | null)[]; mem: (number | null)[] };
  incidents: IncidentBrief;
}

export interface OverviewSite {
  id: string;
  site_name: string;
  deployment_id: string;
  client_name: string;
  server_id: string | null;
  hostname: string | null;
  collected_at: string | null;
  status: HealthStatus;
  frappe_version: string | null;
  erpnext_version: string | null;
  apps: number;
  errors_last_hour: number | null;
  problems: HealthCheck[];
  incidents: IncidentBrief;
}

export interface OverviewBackup {
  site_id: string;
  site_name: string;
  deployment_id: string;
  client_name: string;
  server_id: string | null;
  status: HealthStatus;
  database: { taken_at: string; bytes: number; integrity: string; offsite: string } | null;
  checks: Record<string, { status: HealthStatus; detail: string; label: string }>;
  local_bytes: number;
  offsite_configured: boolean;
  last_restore_test: BackupInfo["last_restore_test"];
}

export interface OverviewBench {
  deployment_id: string;
  site_name: string;
  client_name: string;
  server_id: string;
  hostname: string | null;
  collected_at: string | null;
  status: HealthStatus;
  checks: HealthCheck[];
  workers: number;
  busy: number;
  suspended: number;
  queued: number;
  running: number;
  failed: number;
  long_running: number;
  queues: { name: string; queued: number; running: number; failed: number }[];
  schedulers: { site_name: string; status: HealthStatus; detail: string; last_run_at: string | null }[];
}

export interface MonitoringOverview {
  generated_at: string;
  totals: {
    clients: number;
    deployments: number;
    servers: number;
    benches: number;
    agents: Partial<Record<AgentState, number>>;
    sites: Partial<Record<HealthStatus, number>>;
    backups: Partial<Record<HealthStatus, number>>;
    incidents: IncidentCounts;
  };
  servers: OverviewServer[];
  sites: OverviewSite[];
  backups: OverviewBackup[];
  benches: OverviewBench[];
  incidents: { id: string; severity: Severity; status: IncidentStatus; title: string; target: string; rule: string; opened_at: string; last_seen_at: string; client_name: string | null }[];
}

export interface Incident {
  id: string;
  rule: string;
  rule_label: string;
  group: string | null;
  unit: string;
  severity: Severity;
  peak_severity: Severity;
  status: IncidentStatus;
  title: string;
  detail: string | null;
  target: string;
  value: number | null;
  threshold: number | null;
  client_id: string | null;
  client_name: string | null;
  deployment_id: string | null;
  site_name: string | null;
  server_id: string | null;
  hostname: string | null;
  site_id: string | null;
  frappe_site: string | null;
  opened_at: string;
  last_seen_at: string;
  occurrences: number;
  reopen_count: number;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
  resolved_at: string | null;
  resolved_by: string | null;
  resolution: "auto" | "manual" | null;
}

export interface IncidentEvent {
  id: string;
  at: string;
  kind: "opened" | "escalated" | "deescalated" | "reopened" | "acknowledged" | "note" | "resolved" | "notified" | "notify_failed" | "ai_investigated" | "fix_prepared";
  severity: Severity | null;
  actor_email: string | null;
  message: string | null;
  evidence: Record<string, unknown>;
}

export interface IncidentDetail extends Incident {
  evidence: Record<string, unknown>;
  events: IncidentEvent[];
}

export interface IncidentPage { total: number; counts: IncidentCounts; incidents: Incident[] }

export interface RuleValues { enabled: boolean; warn_enabled: boolean; warn: number | null; crit: number | null; window_minutes: number | null }

export interface AlertRule {
  key: string;
  label: string;
  group: string;
  unit: string;
  help: string;
  thresholds: boolean;
  has_window: boolean;
  max_value: number | null;
  defaults: RuleValues;
  effective: RuleValues;
  source: "client" | "all clients" | "default";
  set_here: boolean;
  updated_at: string | null;
}

export interface NotifyResult { channel: string; ok: boolean; detail: string }

/* ------------------------------------------------------------------ infrastructure as code (Phase 13) */

export type CloudProvider = "aws" | "azure" | "gcp";
export type StackStatus = "draft" | "planned" | "applying" | "applied" | "failed" | "destroying" | "destroyed";
export type InfraRunStatus = "pending" | "approved" | "running" | "succeeded" | "failed";

export interface IacMeta {
  providers: { key: CloudProvider; label: string; secret_label: string; auth_fields: string[]; state_fields: string[]; env: string[]; provider_version: string }[];
  terraform_version: string;
  always_ssh_cidrs: string[];
  default_network: string;
}

export interface CloudAccount {
  id: string;
  client_id: string;
  provider: CloudProvider;
  label: string;
  name: string;
  default_region: string;
  auth: Record<string, string>;
  state: Record<string, string>;
  secret_label: string;
  secret_set: boolean;
  created_at: string;
  updated_at: string;
}

export interface StackServer { hostname: string; roles: ServerRole[]; instance_type: string; vcpu: number; ram_gb: number; disk_gb: number }

export interface StackSpecIn {
  name: string;
  cloud_account_id: string;
  tier: number;
  region: string;
  zone?: string;
  environment: Environment;
  site_name?: string;
  network_cidr: string;
  ssh_cidrs: string[];
  dns?: { zone: string; zone_ref?: string } | null;
  servers: StackServer[];
}

export interface ResourceChange { address: string; type: string; action: "add" | "change" | "destroy" | "replace" }
export interface PlanChanges { summary?: { add: number; change: number; destroy: number; replace: number; total: number }; resources?: ResourceChange[] }

export interface InfraRun {
  id: string;
  stack_id: string;
  kind: "plan" | "apply";
  mode: "apply" | "destroy";
  status: InfraRunStatus;
  phase: string | null;
  requested_by: string | null;
  approved_by: string | null;
  approved_at: string | null;
  plan_run_id: string | null;
  changes: PlanChanges;
  error_summary: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  has_plan_file: boolean;
  log?: string;
}

export interface InfraStackSummary {
  id: string;
  client_id: string;
  client_name: string;
  name: string;
  provider: CloudProvider;
  provider_label: string;
  region: string;
  tier: number;
  environment: Environment;
  status: StackStatus;
  cloud_account_id: string;
  cloud_account_name: string;
  servers: number;
  site_name: string | null;
  deployment_id: string | null;
  deployment_site: string | null;
  applied_at: string | null;
  created_at: string;
  updated_at: string;
  active_run: InfraRun | null;
  approvable: { run_id: string; needs_admin: string | null; stale: boolean; summary: PlanChanges["summary"] } | null;
}

export interface InfraStack extends InfraStackSummary {
  spec: StackSpecIn;
  outputs: { servers?: Record<string, { id: string; public_ip: string; private_ip: string }>; dns_fqdn?: string };
  state_key: string;
  always_ssh_cidrs: string[];
  runs: InfraRun[];
  terraform_version: string;
}

// ---------------------------------------------------------------- Phase 11: AI investigations

export type Confidence = "low" | "medium" | "high";
export type Rating = "helpful" | "partly" | "wrong";

export interface AICause {
  title: string;
  explanation: string;
  confidence: Confidence;
  evidence_ids: string[];
  counter_evidence_ids: string[];
  supported: boolean;
}

export interface AIRecommendation {
  title: string;
  detail: string;
  kind: "check" | "fix";
  urgency: "now" | "soon" | "later";
  evidence_ids: string[];
  supported: boolean;
  remediation: string;
  remediation_label: string | null;
  prepared_run_id?: string;
}

export interface AIResultData {
  summary: string;
  impact: string;
  overall_confidence: Confidence;
  probable_causes: AICause[];
  recommendations: AIRecommendation[];
  uncertainties: string[];
  missing_evidence: string[];
  grounding: { claims: number; supported: number; unknown_citations: string[] };
}

export interface EvidenceItem { id: string; kind: string; title: string; source: string; at: string | null; data: unknown }

export interface AIInvestigation {
  id: string;
  incident_id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  trigger: "manual" | "auto";
  provider: string | null;
  model: string | null;
  requested_by: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  result: AIResultData | Record<string, never>;
  usage: { input_tokens?: number | null; output_tokens?: number | null };
  evidence_count: number;
  feedback: {
    summary: Record<string, Record<Rating, number>>;
    mine: Record<string, { rating: Rating; comment: string | null }>;
    comments: { target: string; rating: Rating; comment: string; by: string | null; at: string }[];
  };
  evidence?: { generated_at: string; incident_id: string; items: EvidenceItem[] };
}

export interface InvestigationHistory { remediations: Record<string, string>; investigations: AIInvestigation[] }

// ---------------------------------------------------------------- Phase 12: operations and optimisation

export interface ProviderTotal {
  provider: string;
  label: string;
  region: string;
  entered: boolean;
  monthly: number;
  saving: number | null;
  servers: { hostname: string; sku: string; monthly: number }[];
}

export interface PlanItem { sku: string; vcpu: number; ram_gb: number; monthly: number; disk_included_gb: number }

export interface ManualPriceList {
  provider: string;
  label: string;
  region: string;
  fetched_at: string | null;
  stale: boolean;
  meta: { manual: boolean; source: string; entered_by: string; original_currency: string; usd_per_unit: number; count: number };
  items: PlanItem[];
}

export interface MonthUsage {
  month: string;
  hours: number;
  hours_in_period: number;
  coverage_pct: number | null;
  cpu_avg: number | null;
  cpu_p95: number | null;
  cpu_max: number | null;
  mem_avg: number | null;
  mem_p95: number | null;
  disk_max: number | null;
  disk_last: number | null;
  net_avg_kbps: number | null;
  service_down: Record<string, number>;
}

export interface DiskForecast {
  days_of_data: number;
  current_pct: number;
  growth_pct_per_day: number;
  growth_gb_per_month: number | null;
  days_to_90: number | null;
  days_to_full: number | null;
}

export interface MonthlyReport {
  client: { id: string; name: string; code: string };
  period: { month: string; label: string; start: string; end: string; partial: boolean };
  generated_at: string;
  months: string[];
  summary: {
    sites: number;
    servers: number;
    availability_pct: number | null;
    incidents: number;
    critical: number;
    median_minutes_to_acknowledge: number | null;
    median_minutes_to_resolve: number | null;
    backups_ok_sites: number;
    backup_sites: number;
    monthly_cost: number | null;
    saving_same_provider: number;
    saving_best_provider: number;
  };
  servers: {
    hostname: string;
    site: string;
    roles: string[];
    environment: string;
    size: string;
    provider: string | null;
    month: MonthUsage | null;
    previous: MonthUsage | null;
    change: Record<"cpu_avg" | "cpu_p95" | "mem_avg" | "disk_max", number | null>;
    service_down_samples: Record<string, number>;
    history: MonthUsage[];
    disk_forecast: DiskForecast | null;
  }[];
  incidents: { opened_at: string; what: string; title: string; target: string; severity: string; status: string; duration_minutes: number | null; resolution: string | null }[];
  backups: { site: string; database_backups: number; verified_ok: number; failed_checks: number; offsite_confirmed: number; latest: string | null; restore_test: { at: string; ok: boolean } | null }[];
  changes: { at: string; site: string; what: string; result: string }[];
  optimization: {
    servers: { hostname: string; flags: string[]; confidence: string; current: { vcpu: number; ram_gb: number }; recommended: { vcpu: number; ram_gb: number } | null; current_monthly: number | null; same_provider: PriceOption | null; cheapest: PriceOption | null; usage_source: string | null; notes: string[] }[];
    providers: ProviderTotal[];
    prices_from: string[];
  };
  recommendations: string[];
}

// ---------------------------------------------------------------- App hosting (Phase 18)

export type HostingPlatform = "static" | "react" | "nextjs" | "node" | "python" | "dockerfile";

export interface HostingPreset {
  key: HostingPlatform;
  label: string;
  port: number;
  install: string | null;
  build: string | null;
  start: string | null;
  output: string | null;
  needs_start: boolean;
  help: string;
  runtime: "node" | "python" | null;
}

export interface HostingMeta {
  platforms: HostingPreset[];
  node_versions: string[];
  node_default: string;
  python_versions: string[];
  python_default: string;
}

export interface HostingServer {
  id: string;
  hostname: string;
  public_ip: string | null;
  private_ip: string | null;
  ssh_port: number;
  ssh_user: string;
  roles: string[];
  environment: string;
  vcpu: number | null;
  ram_gb: number | null;
  disk_gb: number | null;
  monthly_cost_usd: number | null;
}

export interface AppState {
  collected_at: string;
  running: boolean;
  healthy: boolean | null;
  http_status: number | null;
  cpu_pct: number | null;
  mem_mb: number | null;
  restarts: number | null;
  detail: string | null;
}

export interface HostedAppSummary {
  id: string;
  name: string;
  platform: HostingPlatform;
  status: "new" | "deploying" | "live" | "failed" | "stopped" | "removed";
  domains: string[];
  branch: string;
  server_id: string;
  server: string;
  parent_app_id: string | null;
  preview_key: string | null;
  current_release: { id: string; image_tag: string; commit_sha: string | null; live_at: string | null } | null;
  state: AppState | null;
  // overview only
  client_name?: string;
  setup_id?: string;
  setup_name?: string;
  production?: boolean;
}

export interface HostingSetup {
  id: string;
  name: string;
  client_id: string;
  client_name: string;
  project_id: string | null;
  project_name: string | null;
  stage_id: string | null;
  stage_name: string | null;
  production: boolean;
  status: DeploymentStatus;
  ready: boolean;
  acme_email: string | null;
  created_at: string;
  servers: HostingServer[];
  apps: number | HostedAppSummary[];
}

export interface HostingRelease {
  id: string;
  kind: "deploy" | "rollback";
  status: string;
  branch: string;
  commit_sha: string | null;
  image_tag: string;
  trigger: "user" | "webhook";
  requested_by: string | null;
  run_id: string | null;
  created_at: string;
  live_at: string | null;
  error: string | null;
  current: boolean;
  can_rollback: boolean;
}

export interface HostedApp extends HostedAppSummary {
  setup_id: string;
  setup_name: string;
  client_id: string;
  client_name: string;
  stage_name: string | null;
  production: boolean;
  repo_url: string;
  root_dir: string;
  install_command: string | null;
  build_command: string | null;
  start_command: string | null;
  output_dir: string | null;
  runtime_version: string | null;
  container_port: number;
  host_port: number;
  active_slot: number | null;
  cpu_limit: number;
  memory_mb: number;
  health_path: string;
  auto_deploy: boolean;
  previews_enabled: boolean;
  preview_domain: string | null;
  code_checks: boolean;
  dast_enabled: boolean;
  resolved: { install_command: string | null; build_command: string | null; start_command: string | null; output_dir: string };
  env: { key: string; build_time: boolean }[];
  env_inherited: boolean;
  releases: HostingRelease[];
  runs: { id: string; kind: RunKind; action: string | null; status: RunStatus; created_at: string; requested_by: string | null; error_summary: string | null }[];
  addons: { id: string; kind: "postgres" | "redis"; status: string; env: string }[];
  previews: HostedAppSummary[];
  needs_deploy_key: boolean;
  deploy_public_key: string | null;
  webhook: { url: string | null; configured: boolean };
  keep_images: number;
  dns?: { domain: string; resolves_to: string[]; ok: boolean; hint: string | null }[];
}

export interface AppInput {
  server_id?: string;
  name: string;
  repo_url: string;
  branch: string;
  platform: HostingPlatform;
  root_dir: string;
  install_command: string | null;
  build_command: string | null;
  start_command: string | null;
  output_dir: string | null;
  runtime_version: string | null;
  container_port: number | null;
  domains: string[];
  cpu_limit: number;
  memory_mb: number;
  health_path: string;
  auto_deploy: boolean;
  previews_enabled: boolean;
  preview_domain: string | null;
  code_checks: boolean;
  dast_enabled: boolean;
}

/* ------------------------------------------------------------------ site migration (Phase 15) */

export interface MigrationIssue { code: string; text: string }

export interface MigrationSideBrief {
  frappe_version: string | null;
  apps: { app: string; version: string | null }[];
  bench_apps: { app: string; version: string | null; branch?: string | null }[];
  counts: Record<string, number>;
  files: { public?: number; private?: number };
  db_bytes: number | null;
  disk_free_bytes: number | null;
  scheduler_enabled: boolean | null;
}

export interface MigrationCheckResult {
  blockers: MigrationIssue[];
  warnings: MigrationIssue[];
  notes: MigrationIssue[];
  source: MigrationSideBrief;
  target: MigrationSideBrief;
  summary: { blockers: number; warnings: number; ok: boolean };
  run_id?: string;
  at?: string;
}

export interface MigrationSummary {
  id: string;
  name: string;
  client_id: string;
  client_name: string;
  status: string;
  status_label: string;
  purpose: "migration" | "upgrade";
  source_kind: "setup" | "s3";
  transfer: "direct" | "s3";
  source_deployment_id: string | null;
  source_name: string;
  source_site: string | null;
  target_deployment_id: string;
  target_name: string;
  target_site: string;
  target_frappe_version: string;
  created_at: string;
  updated_at: string;
  production: boolean;
}

export interface MigrationChecklistItem {
  id: string;
  label: string;
  automatic: boolean;
  done: boolean;
  by: string | null;
  at: string | null;
  note: string | null;
}

export interface MigrationRunRow {
  id: string;
  kind: "migration_check" | "migration" | "migration_rollback";
  status: RunStatus;
  created_at: string;
  finished_at: string | null;
  final: boolean;
  summary: { blockers?: number; warnings?: number; ok?: boolean; pass?: number; fail?: number; warn?: number; passed?: boolean } | null;
  error_summary: string | null;
  approved_at: string | null;
}

export interface MigrationDetail extends MigrationSummary {
  notes: string | null;
  settings: { s3?: { bucket: string; region: string; endpoint_url: string; prefix: string; names: string[] } | null; declared?: { frappe_version: string; apps: string[] }; source_address?: string };
  has_own_s3_keys: boolean;
  check: MigrationCheckResult | null;
  checklist: MigrationChecklistItem[];
  rollback_plan: string[];
  can_final: boolean;
  can_rollback: boolean;
  runs: MigrationRunRow[];
}

export interface MigrationDns {
  site: string;
  resolved: string[];
  target_ips: string[];
  source_ips: string[];
  points_to_target: boolean;
  points_to_source: boolean;
}

/* ------------------------------------------------------------------ day-2 operations (Phase 16) */

export type Day2Op = "app_install" | "app_update" | "app_remove" | "site_add" | "update";

export interface Day2RunRow {
  id: string;
  kind: "day2_plan" | "day2";
  status: RunStatus;
  op: Day2Op;
  label: string;
  created_at: string;
  finished_at: string | null;
  summary: { changes?: number; blockers?: number; changed?: boolean; rolled_back?: boolean } | null;
  error_summary: string | null;
  waits_for_window: boolean;
  window_start: string | null;
}

export interface Day2Overview {
  ops: { op: Day2Op; label: string }[];
  sites: string[];
  apps: string[];
  known_apps: string[];
  version_branch: string;
  production: boolean;
  windows: string[];
  window_applies: boolean;
  extra_sites: ExtraSite[];
  host_deployment_id: string | null;
  runs: Day2RunRow[];
}

export interface CertificateRow {
  deployment_id: string;
  client_name: string;
  site_name: string;
  days_left: number | null;
  checked_at: string | null;
  error: string | null;
  renewal: "ok" | "due" | "failing" | "check_failed" | "expiring";
  detail: string;
}

// ------------------------------------------------------------------ Shield (Phase 20)

export type FindingSeverity = "critical" | "high" | "medium" | "low" | "info";

export interface SignIn {
  id: string;
  at: string;
  last_seen_at: string;
  ip: string | null;
  place: string | null;
  geo: GeoInfo | null;
  method: string;
  mfa: boolean;
  new_location: boolean;
  active: boolean;
  current: boolean;
  user_agent: string | null;
  email?: string | null;
}

export interface SignInProblem {
  id: string;
  at: string;
  action: string;
  email: string | null;
  ip: string | null;
  place: string | null;
  org: string | null;
  details: Record<string, unknown>;
}

export interface ShieldClientRow {
  client_id: string;
  name: string;
  score: number | null;
  servers: number | null;
  exposure: number | null;
  code: number | null;
  critical: number;
  high: number;
  counts: { server_scans: number; exposure_scans: number; code_checks: number };
}

export interface ShieldFinding {
  source: string;
  severity: FindingSeverity;
  title: string;
  where: string;
  client_id: string;
  client: string | null;
  fix: string | null;
  at: string | null;
  link: string;
  fix_tag?: string | null;
  fix_tags?: string[];
  deployment_id?: string | null;
}

export interface ShieldOverview {
  score: number | null;
  clients: ShieldClientRow[];
  findings: ShieldFinding[];
  trend: { day: string; score: number | null }[];
  running: { exposure_scans: number };
  new_locations_7d: number;
  attribution: string;
}

export interface ScanTargetInfo {
  address: string;
  ip: string | null;
  label: string;
  kind: "server" | "scope";
  expected_ports: number[];
  server_id?: string;
  target_id?: string;
  reference?: string;
  authorised_at?: string | null;
}

export interface ExposureFinding {
  id: string;
  port: number;
  severity: FindingSeverity;
  title: string;
  detail: string;
  fix: string;
  fix_tags: string[];
  deployment_id: string | null;
}

export interface ExposurePort {
  port: number;
  protocol: string;
  state: string;
  service: string | null;
  product: string | null;
  version: string | null;
  tunnel: string | null;
  tls?: { subject: string | null; issuer: string | null; not_after: string | null; days_left: number | null; self_signed: boolean };
}

export interface ExposureScanInfo {
  id: string;
  client_id: string;
  server_id: string | null;
  address: string;
  ip: string;
  profile: string;
  status: "queued" | "running" | "succeeded" | "failed";
  trigger: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  summary: { open_ports?: number[]; critical?: number; high?: number; medium?: number; low?: number; score?: number };
  changes: { opened?: number[]; closed?: number[]; previous_scan_id?: string; previous_at?: string | null };
  error: string | null;
  scanner: string | null;
  ports?: ExposurePort[];
  findings?: ExposureFinding[];
  client_name?: string;
  history?: ExposureScanInfo[];
}

export interface ClientExposure {
  client_id: string;
  client_name: string;
  targets: ScanTargetInfo[];
  schedule: { frequency: string; profile: string; next_run_at: string | null; last_run_at: string | null };
  scans: ExposureScanInfo[];
}

export interface CheckSummary {
  critical: number;
  high: number;
  medium: number;
  low: number;
  info: number;
  total: number;
  suppressed: number;
  score: number;
}

export interface CodeFinding {
  fingerprint: string;
  tool: string;
  category: string;
  rule: string;
  severity: FindingSeverity;
  title: string;
  file?: string;
  line?: number;
  package?: string;
  installed?: string;
  fixed?: string;
  fix?: string;
  reference?: string;
  suppressed: boolean;
  suppression: { id: string; reason: string; expires_at: string } | null;
}

export interface CodeCheckInfo {
  id: string;
  client_id: string;
  kind: "code" | "image" | "frappe_app" | "iac" | "dast";
  kind_label: string;
  subject: string;
  subject_key: string;
  created_at: string;
  status: "running" | "done" | "error";
  commit_sha: string | null;
  app_id: string | null;
  release_id: string | null;
  deployment_id: string | null;
  run_id: string | null;
  infra_run_id: string | null;
  tools: Record<string, string>;
  error: string | null;
  summary: CheckSummary;
  sbom_components: number | null;
  findings?: CodeFinding[];
  history?: CodeCheckInfo[];
}

export interface LookupAddress {
  ip: string;
  version: number;
  public: boolean;
  reverse_dns: string | null;
  geo: GeoInfo;
  place: string | null;
  asn: number | null;
  org: string | null;
  provider: { key: string; label: string } | null;
  servers: { server_id: string; hostname: string; roles: string[]; deployment_id: string; site_name: string; client_id: string; environment: string; match: string }[];
  scan_scope: { target_id: string; client_id: string; address: string; label: string | null }[];
}

export interface LookupResult {
  query: string;
  kind: "ip" | "hostname";
  resolves?: boolean;
  addresses: LookupAddress[];
  attribution: string;
}
