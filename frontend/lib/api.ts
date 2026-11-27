import type {
  ManualPriceList,
  MonthlyReport,
  AIInvestigation,
  InvestigationHistory,
  Rating,
  AlertRule,
  CloudAccount,
  IacMeta,
  InfraRun,
  InfraStack,
  InfraStackSummary,
  StackSpecIn,
  AuditPage,
  IncidentDetail,
  IncidentPage,
  MonitoringOverview,
  NotifyResult,
  RuleValues,
  CatalogStatus,
  CostEstimate,
  Client,
  DashboardSummary,
  FrappeOverview,
  Deployment,
  DeploymentSummary,
  HandoverReport,
  IntegrationSetting,
  Intake,
  IntakeDraft,
  IntakeSpec,
  Issue,
  Recommendation,
  LoginResponse,
  Meta,
  MetricHistory,
  Project,
  MonitoredServer,
  OptimizationReport,
  ReportListItem,
  SecurityOverviewRow,
  DeploymentSecurity,
  Run,
  RunSummary,
  ServerFrappe,
  SshKey,
  User,
  UserRole,
  Me,
  AuthProviders,
  TotpSetup,
  UserSessionInfo,
  ClientAccess,
  ValidationResult,
  AppInput,
  HostedApp,
  HostedAppSummary,
  HostingMeta,
  HostingSetup,
  MigrationChecklistItem,
  MigrationDetail,
  MigrationDns,
  MigrationSummary,
  CertificateRow,
  Day2Overview,
  MaintenanceWindow,
  SignIn,
  SignInProblem,
  ShieldOverview,
  ClientExposure,
  ExposureScanInfo,
  CodeCheckInfo,
  LookupResult,
} from "./types";

export const SESSION_COOKIE = "launchpad_session";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public errors: Issue[] = [],
    public warnings: Issue[] = [],
  ) {
    super(message);
  }
}

function detailMessage(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    // FastAPI validation errors: [{loc, msg}, ...]
    if (Array.isArray(detail)) {
      return detail.map((d) => (d && typeof d === "object" && "msg" in d ? String(d.msg) : String(d))).join("; ");
    }
  }
  return fallback;
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const isForm = init.body instanceof FormData;
  const res = await fetch(`/api${path}`, {
    ...init,
    credentials: "same-origin",
    headers: isForm ? init.headers : { "Content-Type": "application/json", ...(init.headers ?? {}) },
  });
  if (res.status === 204) return undefined as T;
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const b = (body ?? {}) as { errors?: Issue[]; warnings?: Issue[] };
    throw new ApiError(res.status, detailMessage(body, res.statusText), b.errors ?? [], b.warnings ?? []);
  }
  return body as T;
}

const json = (method: string, data: unknown): RequestInit => ({ method, body: JSON.stringify(data) });

export const auth = {
  login: (email: string, password: string) => api<LoginResponse>("/auth/login", json("POST", { email, password })),
  // mfaToken is omitted after Google sign-in: the backend reads it from an httpOnly cookie.
  secondFactor: (code: string, mfaToken?: string | null) =>
    api<LoginResponse>("/auth/login/2fa", json("POST", { code, mfa_token: mfaToken ?? null })),
  providers: () => api<AuthProviders>("/auth/providers"),
  googleStartUrl: (next?: string | null) => `/api/auth/sso/google/start${next ? `?next=${encodeURIComponent(next)}` : ""}`,
  logout: () => api<void>("/auth/logout", { method: "POST" }),
  me: () => api<Me>("/auth/me"),
  changePassword: (current_password: string, new_password: string) =>
    api<void>("/auth/password", json("POST", { current_password, new_password })),
  totpSetup: () => api<TotpSetup>("/auth/2fa/setup", { method: "POST" }),
  totpEnable: (code: string) => api<{ recovery_codes: string[] }>("/auth/2fa/enable", json("POST", { code })),
  totpDisable: (password: string, code: string) => api<void>("/auth/2fa/disable", json("POST", { password, code })),
  recoveryCodes: (code: string) => api<{ recovery_codes: string[] }>("/auth/2fa/recovery-codes", json("POST", { code })),
  sessions: () => api<UserSessionInfo[]>("/auth/sessions"),
  revokeSession: (id: string) => api<void>(`/auth/sessions/${id}`, { method: "DELETE" }),
  signIns: (limit = 20) => api<{ sign_ins: SignIn[]; attribution: string }>(`/auth/sign-ins?limit=${limit}`),
  revokeAll: (includeCurrent: boolean) =>
    api<{ signed_out: number }>("/auth/sessions/revoke-all", json("POST", { include_current: includeCurrent })),
};

export const clientsApi = {
  list: () => api<Client[]>("/clients"),
  get: (id: string) => api<Client>(`/clients/${id}`),
  create: (data: Partial<Client> & { name: string; code: string }) => api<Client>("/clients", json("POST", data)),
  sshKey: (id: string) => api<SshKey>(`/clients/${id}/ssh-key`),
  generateKey: (id: string) => api<SshKey>(`/clients/${id}/ssh-key`, { method: "POST" }),
  rotateKey: (id: string) => api<SshKey>(`/clients/${id}/ssh-key/rotate`, { method: "POST" }),
  setWindows: (id: string, timezone: string, windows: MaintenanceWindow[]) =>
    api<Client>(`/clients/${id}/maintenance-windows`, json("PUT", { timezone, windows })),
};

export const runsApi = {
  list: () => api<RunSummary[]>("/runs"),
  get: (id: string) => api<Run>(`/runs/${id}`),
  forDeployment: (deploymentId: string) => api<RunSummary[]>(`/deployments/${deploymentId}/runs`),
  startPreflight: (deploymentId: string) => api<Run>(`/deployments/${deploymentId}/preflight`, { method: "POST" }),
  startPlan: (deploymentId: string, scope?: "monitoring") =>
    api<Run>(`/deployments/${deploymentId}/plan${scope ? `?scope=${scope}` : ""}`, { method: "POST" }),
  approve: (planRunId: string) => api<Run>(`/runs/${planRunId}/approve`, { method: "POST" }),
  resume: (runId: string, startAtStep?: number) => api<Run>(`/runs/${runId}/resume`, json("POST", { start_at_step: startAtStep ?? null })),
  startVerify: (deploymentId: string) => api<Run>(`/deployments/${deploymentId}/verify`, { method: "POST" }),
  startRestoreTest: (deploymentId: string, site: string) => api<Run>(`/deployments/${deploymentId}/restore-tests`, { method: "POST", body: JSON.stringify({ site }) }),
  streamUrl: (runId: string) => `/api/runs/${runId}/stream`,
  logUrl: (runId: string) => `/api/runs/${runId}/log`,
};

export const hostingApi = {
  meta: () => api<HostingMeta>("/hosting/meta"),
  setups: () => api<HostingSetup[]>("/hosting/setups"),
  setup: (id: string) => api<HostingSetup>(`/hosting/setups/${id}`),
  createSetup: (data: unknown) => api<HostingSetup>("/hosting/setups", json("POST", data)),
  deleteSetup: (id: string) => api<void>(`/hosting/setups/${id}`, { method: "DELETE" }),
  overview: () => api<HostedAppSummary[]>("/hosting/overview"),
  createApp: (setupId: string, data: AppInput) => api<HostedApp>(`/hosting/setups/${setupId}/apps`, json("POST", data)),
  app: (id: string) => api<HostedApp>(`/hosting/apps/${id}`),
  updateApp: (id: string, data: AppInput) => api<HostedApp>(`/hosting/apps/${id}`, json("PUT", data)),
  setEnv: (id: string, entries: { key: string; value?: string | null; build_time: boolean }[], dotenv?: string) =>
    api<{ env: { key: string; build_time: boolean }[] }>(`/hosting/apps/${id}/env`, json("PUT", { entries, dotenv: dotenv || null })),
  deploy: (id: string, branch?: string) => api<Run>(`/hosting/apps/${id}/deploy`, json("POST", { branch: branch || null })),
  rollback: (id: string, releaseId: string) => api<Run>(`/hosting/apps/${id}/rollback/${releaseId}`, { method: "POST" }),
  approve: (runId: string) => api<Run>(`/hosting/runs/${runId}/approve`, { method: "POST" }),
  cancel: (runId: string) => api<Run>(`/hosting/runs/${runId}/cancel`, { method: "POST" }),
  action: (id: string, action: "restart" | "stop" | "start" | "logs" | "remove", extra: { lines?: number; remove_data?: boolean; confirm?: string } = {}) =>
    api<Run>(`/hosting/apps/${id}/actions`, json("POST", { action, ...extra })),
  addAddon: (id: string, kind: "postgres" | "redis") => api<Run>(`/hosting/apps/${id}/addons`, json("POST", { kind })),
  preview: (id: string, branch: string) => api<Run>(`/hosting/apps/${id}/previews`, json("POST", { branch })),
  webhook: (id: string, rotate = false) => api<{ url: string; secret: string }>(`/hosting/apps/${id}/webhook${rotate ? "?rotate=true" : ""}`, { method: "POST" }),
  deployKey: (clientId: string) => api<{ public_key: string }>(`/hosting/clients/${clientId}/deploy-key`, { method: "POST" }),
  dast: (id: string) => api<Run>(`/hosting/apps/${id}/dast`, { method: "POST" }),
};

export type ScanProfile = "top100" | "top1000" | "full";

export const shieldApi = {
  overview: () => api<ShieldOverview>("/shield/overview"),
  options: () => api<{ profiles: Record<ScanProfile, string>; frequencies: string[]; scanners: Record<string, string> }>("/shield/options"),
  lookup: (q: string) => api<LookupResult>(`/shield/lookup?q=${encodeURIComponent(q)}`),
  signIns: (limit = 100) => api<{ sign_ins: SignIn[]; problems: SignInProblem[]; attribution: string }>(`/shield/sign-ins?limit=${limit}`),
  exposure: (clientId: string) => api<ClientExposure>(`/shield/clients/${clientId}/exposure`),
  addTarget: (clientId: string, data: { address: string; label?: string | null; reference: string; expected_ports?: number[] | null }) =>
    api<{ id: string; address: string }>(`/shield/clients/${clientId}/targets`, json("POST", data)),
  removeTarget: (targetId: string) => api<void>(`/shield/targets/${targetId}`, { method: "DELETE" }),
  setSchedule: (clientId: string, frequency: string, profile: ScanProfile) =>
    api<{ frequency: string; profile: string; next_run_at: string | null }>(`/shield/clients/${clientId}/schedule`, json("PUT", { frequency, profile })),
  scan: (clientId: string, address: string, profile: ScanProfile) =>
    api<ExposureScanInfo>(`/shield/clients/${clientId}/scans`, json("POST", { address, profile })),
  scans: (clientId?: string) => api<ExposureScanInfo[]>(`/shield/scans${clientId ? `?client_id=${clientId}` : ""}`),
  getScan: (id: string) => api<ExposureScanInfo>(`/shield/scans/${id}`),
  codeChecks: (params: { client_id?: string; kind?: string; app_id?: string; latest?: boolean } = {}) =>
    api<CodeCheckInfo[]>(`/shield/code-checks${query({ client_id: params.client_id, kind: params.kind, app_id: params.app_id,
      latest: params.latest === false ? "false" : undefined })}`),
  codeCheck: (id: string) => api<CodeCheckInfo>(`/shield/code-checks/${id}`),
  sbomUrl: (id: string) => `/api/shield/code-checks/${id}/sbom.json`,
  suppress: (checkId: string, data: { fingerprint: string; reason: string; days: number; all_subjects: boolean }) =>
    api<{ id: string; expires_at: string }>(`/shield/code-checks/${checkId}/suppress`, json("POST", data)),
  unsuppress: (id: string) => api<void>(`/shield/suppressions/${id}`, { method: "DELETE" }),
  frappeChecks: (deploymentId: string) => api<{ queued: number }>(`/shield/deployments/${deploymentId}/frappe-checks`, { method: "POST" }),
  statusToken: (clientId: string) => api<{ configured: boolean; context: string }>(`/shield/clients/${clientId}/status-token`),
  setStatusToken: (clientId: string, token: string) => api<void>(`/shield/clients/${clientId}/status-token`, json("PUT", { token })),
  reportUrl: (clientId: string, format: "md" | "pdf", customer = false) =>
    `/api/shield/clients/${clientId}/report.${format}${customer ? "?customer=true" : ""}`,
};


export const securityApi = {
  overview: () => api<SecurityOverviewRow[]>("/security/overview"),
  startScan: (deploymentId: string) => api<Run>(`/deployments/${deploymentId}/security-scan`, { method: "POST" }),
  reportUrl: (runId: string, format: "md" | "pdf", customer = false) =>
    `/api/runs/${runId}/security-report.${format}${customer ? "?customer=true" : ""}`,
  forDeployment: (deploymentId: string) => api<DeploymentSecurity>(`/deployments/${deploymentId}/security`),
  hardenPlan: (deploymentId: string, tags: string[]) => api<Run>(`/deployments/${deploymentId}/harden-plan`, json("POST", { tags })),
  patchPlan: (deploymentId: string, scope: "security" | "all", allowReboot = true) =>
    api<Run>(`/deployments/${deploymentId}/patch-plan`, json("POST", { scope, allow_reboot: allowReboot })),
  approve: (planRunId: string, window?: { window_start: string; window_minutes: number }) =>
    api<Run>(`/security/runs/${planRunId}/approve`, json("POST", window ?? {})),
};

export const reportsApi = {
  list: () => api<ReportListItem[]>("/reports"),
  get: (deploymentId: string) => api<HandoverReport>(`/deployments/${deploymentId}/report`),
  markdownUrl: (deploymentId: string) => `/api/deployments/${deploymentId}/report.md`,
  pdfUrl: (deploymentId: string) => `/api/deployments/${deploymentId}/report.pdf`,
};

export const usersApi = {
  list: () => api<User[]>("/users"),
  create: (data: { email: string; full_name: string; password: string; role: UserRole }) =>
    api<User>("/users", json("POST", data)),
  update: (id: string, data: Partial<{ full_name: string; role: UserRole; is_active: boolean; password: string; must_change_password: boolean }>) =>
    api<User>(`/users/${id}`, json("PATCH", data)),
  resetTwoFactor: (id: string) => api<User>(`/users/${id}/reset-2fa`, { method: "POST" }),
  sessions: (id: string) => api<UserSessionInfo[]>(`/users/${id}/sessions`),
  revokeSessions: (id: string) => api<{ signed_out: number }>(`/users/${id}/sessions/revoke-all`, { method: "POST" }),
  clientAccess: (id: string) => api<ClientAccess>(`/users/${id}/clients`),
  setClientAccess: (id: string, clientIds: string[]) =>
    api<ClientAccess>(`/users/${id}/clients`, json("PUT", { client_ids: clientIds })),
};

export const auditApi = {
  list: (params: Record<string, string | number | undefined>) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") q.set(k, String(v));
    return api<AuditPage>(`/audit-logs?${q}`);
  },
};

export const deploymentsApi = {
  list: (clientId?: string, kind?: "install" | "existing") => {
    const q = new URLSearchParams();
    if (clientId) q.set("client_id", clientId);
    if (kind) q.set("kind", kind);
    return api<DeploymentSummary[]>(`/deployments${q.size ? `?${q}` : ""}`);
  },
  assign: (id: string, data: { project_id?: string | null; stage_id?: string | null; bench_user?: string | null; bench_path?: string | null }) =>
    api<Deployment>(`/deployments/${id}/assignment`, json("PATCH", data)),
  get: (id: string) => api<Deployment>(`/deployments/${id}`),
  create: (data: unknown) => api<Deployment>("/deployments", json("POST", data)),
  remove: (id: string) => api<void>(`/deployments/${id}`, { method: "DELETE" }),
};

export const projectsApi = {
  list: (clientId: string) => api<Project[]>(`/clients/${clientId}/projects`),
  create: (clientId: string, data: { name: string; description?: string | null; stages?: { name: string; is_production: boolean }[] }) =>
    api<Project>(`/clients/${clientId}/projects`, json("POST", data)),
  update: (id: string, data: { name?: string; description?: string | null }) => api<Project>(`/projects/${id}`, json("PATCH", data)),
  remove: (id: string) => api<void>(`/projects/${id}`, { method: "DELETE" }),
  addStage: (projectId: string, data: { name: string; is_production: boolean }) => api<Project>(`/projects/${projectId}/stages`, json("POST", data)),
  updateStage: (stageId: string, data: { name?: string; is_production?: boolean; position?: number }) =>
    api<Project>(`/stages/${stageId}`, json("PATCH", data)),
  removeStage: (stageId: string) => api<Project>(`/stages/${stageId}`, { method: "DELETE" }),
};

export const existingApi = {
  create: (data: unknown) => api<Deployment>("/existing-setups", json("POST", data)),
};

export const inventoryApi = {
  meta: () => api<Meta>("/meta"),
  validate: (data: unknown) => api<ValidationResult>("/inventory/validate", json("POST", data)),
  parse: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return api<{ data: Record<string, unknown> }>("/inventory/parse", { method: "POST", body: form });
  },
  templateUrl: (tier: number, ext: "yaml" | "csv") => `/api/templates/tier${tier}.${ext}`,
};

export const intakesApi = {
  list: (clientId?: string) => api<Intake[]>(`/intakes${clientId ? `?client_id=${clientId}` : ""}`),
  get: (id: string) => api<Intake>(`/intakes/${id}`),
  create: (data: { client_id: string; name: string; source: "form" | "claude"; data: IntakeSpec }) => api<Intake>("/intakes", json("POST", data)),
  preview: (spec: IntakeSpec) => api<Recommendation>("/intakes/preview", json("POST", spec)),
  extract: (text: string, clientId?: string) => api<IntakeDraft>("/intakes/extract", json("POST", { text, client_id: clientId || null })),
  prefill: (id: string, tier?: number) =>
    api<{ client_id: string; name: string; data: Record<string, unknown> }>(`/intakes/${id}/prefill${tier ? `?tier=${tier}` : ""}`),
  remove: (id: string) => api<void>(`/intakes/${id}`, { method: "DELETE" }),
};

export const pricingApi = {
  catalogs: (clientId?: string) => api<CatalogStatus[]>(`/pricing/catalogs${clientId ? `?client_id=${clientId}` : ""}`),
  refresh: (provider?: string, region?: string, clientId?: string) =>
    api<{ task_id: string }>("/pricing/refresh", json("POST", { provider: provider ?? null, region: region ?? null, client_id: clientId ?? null })),
  estimate: (intakeId: string, regions?: string) => api<CostEstimate>(`/pricing/estimate?intake=${intakeId}${regions ? `&regions=${encodeURIComponent(regions)}` : ""}`),
  csvUrl: (intakeId: string, regions?: string) => `/api/pricing/estimate.csv?intake=${intakeId}${regions ? `&regions=${encodeURIComponent(regions)}` : ""}`,
  mdUrl: (intakeId: string, regions?: string) => `/api/pricing/estimate.md?intake=${intakeId}${regions ? `&regions=${encodeURIComponent(regions)}` : ""}`,
};

export const opsApi = {
  manualLists: () => api<{ providers: Record<string, string>; max_age_days: number; lists: ManualPriceList[] }>("/pricing/manual"),
  saveManual: (data: { provider: string; region: string; source: string; currency: string; csv: string }) =>
    api<ManualPriceList>("/pricing/manual", json("PUT", data)),
  deleteManual: (provider: string, region: string) =>
    api<void>(`/pricing/manual/${encodeURIComponent(provider)}/${encodeURIComponent(region)}`, { method: "DELETE" }),
  monthly: (clientId: string, month?: string) => api<MonthlyReport>(`/clients/${clientId}/monthly-report${month ? `?month=${month}` : ""}`),
  monthlyUrl: (clientId: string, month: string, fmt: "md" | "pdf") => `/api/clients/${clientId}/monthly-report.${fmt}?month=${month}`,
};

export const optimizationApi = {
  report: (clientId: string) => api<OptimizationReport>(`/clients/${clientId}/optimization`),
  markdownUrl: (clientId: string) => `/api/clients/${clientId}/optimization.md`,
  collect: (deploymentId: string) => api<{ id: string; status: string }>(`/deployments/${deploymentId}/usage`, { method: "POST" }),
  setHosting: (serverId: string, data: { provider: string | null; region: string | null; instance_type: string | null; monthly_cost_usd: number | null }) =>
    api(`/servers/${serverId}/hosting`, json("PATCH", data)),
};

export const integrationsApi = {
  get: (clientId?: string) => api<{ client_id: string | null; settings: IntegrationSetting[] }>(`/integrations${clientId ? `?client_id=${clientId}` : ""}`),
  put: (values: Record<string, string | null>, clientId?: string) =>
    api<{ changed: string[]; settings: IntegrationSetting[] }>("/integrations", json("PUT", { client_id: clientId ?? null, values })),
};

export const dashboardApi = {
  summary: () => api<DashboardSummary>("/dashboard/summary"),
  certificates: () => api<CertificateRow[]>("/dashboard/certificates"),
};

export const monitoringApi = {
  agents: (clientId?: string) => api<{ public_url: string; servers: MonitoredServer[] }>(`/monitoring/agents${clientId ? `?client_id=${clientId}` : ""}`),
  agent: (serverId: string) => api<MonitoredServer>(`/servers/${serverId}/agent`),
  register: (serverId: string) => api<MonitoredServer>(`/servers/${serverId}/agent`, { method: "POST" }),
  rotate: (serverId: string) => api<MonitoredServer>(`/servers/${serverId}/agent/rotate`, { method: "POST" }),
  revoke: (serverId: string) => api<MonitoredServer>(`/servers/${serverId}/agent/revoke`, { method: "POST" }),
  metrics: (serverId: string, range: string) => api<MetricHistory>(`/servers/${serverId}/metrics?range=${range}`),
  frappe: (clientId?: string) => api<FrappeOverview>(`/monitoring/frappe${clientId ? `?client_id=${clientId}` : ""}`),
  serverFrappe: (serverId: string) => api<ServerFrappe>(`/servers/${serverId}/frappe`),
  overview: (clientId?: string) => api<MonitoringOverview>(`/monitoring/overview${clientId ? `?client_id=${clientId}` : ""}`),
};

function query(params: Record<string, string | number | undefined | null>) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  return q.size ? `?${q}` : "";
}

export const incidentsApi = {
  list: (params: { status?: string; severity?: string; client_id?: string; deployment_id?: string; server_id?: string; limit?: number; offset?: number }) =>
    api<IncidentPage>(`/incidents${query(params)}`),
  get: (id: string) => api<IncidentDetail>(`/incidents/${id}`),
  acknowledge: (id: string, note?: string) => api<IncidentDetail>(`/incidents/${id}/acknowledge`, json("POST", { note: note || null })),
  resolve: (id: string, note?: string) => api<IncidentDetail>(`/incidents/${id}/resolve`, json("POST", { note: note || null })),
  note: (id: string, note: string) => api<IncidentDetail>(`/incidents/${id}/notes`, json("POST", { note })),
};

export const aiApi = {
  history: (incidentId: string) => api<InvestigationHistory>(`/incidents/${incidentId}/investigations`),
  start: (incidentId: string) => api<AIInvestigation>(`/incidents/${incidentId}/investigations`, { method: "POST" }),
  get: (id: string) => api<AIInvestigation>(`/investigations/${id}`),
  feedback: (id: string, target: string, rating: Rating, comment?: string) =>
    api<AIInvestigation>(`/investigations/${id}/feedback`, json("POST", { target, rating, comment: comment || null })),
  prepare: (id: string, index: number) =>
    api<{ run_id: string; kind: string; status: string; investigation: AIInvestigation }>(`/investigations/${id}/recommendations/${index}/prepare`, { method: "POST" }),
};

export const alertsApi = {
  rules: (clientId?: string) => api<{ client_id: string | null; rules: AlertRule[] }>(`/alerts/rules${query({ client_id: clientId })}`),
  putRules: (rules: Record<string, Partial<RuleValues> | null>, clientId?: string) =>
    api<{ changed: string[]; rules: AlertRule[] }>("/alerts/rules", json("PUT", { client_id: clientId ?? null, rules })),
  test: (clientId?: string) => api<{ results: NotifyResult[] }>("/alerts/test-notification", json("POST", { client_id: clientId ?? null })),
  evaluate: () => api<{ opened: number; updated: number; reopened: number; resolved: number; escalated: number; notifications: number }>("/alerts/evaluate", { method: "POST" }),
};

export const iacApi = {
  meta: () => api<IacMeta>("/infra/meta"),
  accounts: (clientId: string) => api<CloudAccount[]>(`/clients/${clientId}/cloud-accounts`),
  createAccount: (clientId: string, data: unknown) => api<CloudAccount>(`/clients/${clientId}/cloud-accounts`, json("POST", data)),
  updateAccount: (id: string, data: unknown) => api<CloudAccount>(`/cloud-accounts/${id}`, json("PUT", data)),
  deleteAccount: (id: string) => api<void>(`/cloud-accounts/${id}`, { method: "DELETE" }),
  stacks: (clientId?: string) => api<InfraStackSummary[]>(`/infra/stacks${query({ client_id: clientId })}`),
  stack: (id: string) => api<InfraStack>(`/infra/stacks/${id}`),
  validate: (clientId: string, spec: StackSpecIn, stackId?: string) =>
    api<{ valid: boolean; errors: Issue[] }>("/infra/stacks/validate", json("POST", { ...spec, client_id: clientId, stack_id: stackId ?? null })),
  fromIntake: (intakeId: string, accountId: string, region?: string, tier?: number) =>
    api<StackSpecIn & { priced: boolean }>(`/infra/stacks/from-intake${query({ intake: intakeId, account: accountId, region, tier })}`),
  create: (clientId: string, spec: StackSpecIn) => api<InfraStack>("/infra/stacks", json("POST", { ...spec, client_id: clientId })),
  update: (id: string, spec: StackSpecIn) => api<InfraStack>(`/infra/stacks/${id}`, json("PUT", spec)),
  remove: (id: string) => api<void>(`/infra/stacks/${id}`, { method: "DELETE" }),
  plan: (id: string, mode: "apply" | "destroy" = "apply") => api<InfraRun>(`/infra/stacks/${id}/plan?mode=${mode}`, { method: "POST" }),
  approve: (runId: string) => api<InfraRun>(`/infra/runs/${runId}/approve`, { method: "POST" }),
  run: (runId: string) => api<InfraRun & { stack: InfraStackSummary }>(`/infra/runs/${runId}`),
  streamUrl: (runId: string) => `/api/infra/runs/${runId}/stream`,
  logUrl: (runId: string) => `/api/infra/runs/${runId}/log`,
  zipUrl: (id: string) => `/api/infra/stacks/${id}/terraform.zip`,
  deploymentPrefill: (id: string) => api<{ client_id: string; name: string; infra_stack_id: string; data: Record<string, unknown> }>(`/infra/stacks/${id}/deployment-prefill`),
};

export const migrationsApi = {
  list: (params?: { client_id?: string; deployment_id?: string }) => {
    const q = new URLSearchParams(Object.entries(params ?? {}).filter(([, v]) => v) as [string, string][]);
    return api<MigrationSummary[]>(`/migrations${q.size ? `?${q}` : ""}`);
  },
  get: (id: string) => api<MigrationDetail>(`/migrations/${id}`),
  create: (data: unknown) => api<MigrationDetail>("/migrations", json("POST", data)),
  remove: (id: string) => api<void>(`/migrations/${id}`, { method: "DELETE" }),
  check: (id: string) => api<Run>(`/migrations/${id}/check`, { method: "POST" }),
  approve: (id: string, checkRunId: string, final: boolean) =>
    api<Run>(`/migrations/${id}/approve`, json("POST", { check_run_id: checkRunId, final })),
  rollback: (id: string, lockTarget = true) => api<Run>(`/migrations/${id}/rollback`, json("POST", { lock_target: lockTarget })),
  tick: (id: string, item: string, done: boolean, note?: string) =>
    api<MigrationChecklistItem[]>(`/migrations/${id}/cutover`, json("POST", { item, done, note: note ?? null })),
  dns: (id: string) => api<MigrationDns>(`/migrations/${id}/dns`),
};

export const day2Api = {
  overview: (deploymentId: string) => api<Day2Overview>(`/deployments/${deploymentId}/day2`),
  plan: (deploymentId: string, body: Record<string, unknown>) => api<Run>(`/deployments/${deploymentId}/day2-plan`, json("POST", body)),
  approve: (planRunId: string, overrideWindow = false) => api<Run>(`/day2/runs/${planRunId}/approve`, json("POST", { override_window: overrideWindow })),
  secondBench: (deploymentId: string, body: Record<string, unknown>) =>
    api<{ deployment: Deployment; warnings: string[] }>(`/deployments/${deploymentId}/second-bench`, json("POST", body)),
};
