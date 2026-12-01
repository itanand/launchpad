# CLAUDE.md — Launchpad

Internal web platform for 8848 Digital LLP that automates Frappe/ERPNext server setup
for client implementations. An engineer enters client and server details, picks a
deployment tier (1, 2 or 3), approves the plan, and the platform performs the setup,
verifies it and produces a handover report.

Later phases add sizing, tier recommendation, multi-cloud cost comparison and cost
optimization.

---

## How to work in this repo

- Work **one phase at a time**, in order. At the end of each phase, stop, summarize what
  was built and how to test it, and wait for review before starting the next phase.
- Before starting a phase, re-read that phase's section and its "Done when" list.
- Ask before assuming company standards (OS, ports, user names, backup target,
  monitoring stack, naming). Record the answers in `docs/decisions.md`.
- Keep changes small and focused. When fixing a failure, fix the specific file or role;
  don't rewrite unrelated code.
- Update the phase checklist in this file (`[ ]` → `[x]`) as items are completed.
- Commit at the end of every phase with a clear message.

## Stack

| Layer      | Choice                                                  |
|------------|---------------------------------------------------------|
| Frontend   | Next.js (App Router, TypeScript) + Tailwind CSS         |
| Backend    | FastAPI (Python 3.11+), SQLAlchemy, Alembic             |
| Database   | PostgreSQL                                              |
| Jobs       | Celery + Redis, Ansible executed via `ansible-runner`   |
| Live logs  | Server-Sent Events (or WebSockets)                      |
| Automation | Ansible roles + one playbook per tier                   |
| Dev/deploy | Docker Compose                                          |

## Folder structure

```
frappe-launchpad/
├── CLAUDE.md
├── README.md
├── docker-compose.yml
├── .env.example
├── frontend/                 # Next.js app
│   ├── app/                  # routes: login, clients, deployments, runs, reports
│   ├── components/
│   └── lib/                  # API client, types
├── backend/                  # FastAPI app
│   ├── app/
│   │   ├── api/              # routers
│   │   ├── models/           # SQLAlchemy models
│   │   ├── schemas/          # Pydantic schemas (inventory schema lives here)
│   │   ├── services/         # preflight, planner, runner, reports, crypto
│   │   ├── workers/          # Celery tasks
│   │   └── core/             # config, security, auth
│   ├── alembic/
│   └── tests/
├── ansible/
│   ├── roles/                # common, mariadb, redis, bench, frappe_site,
│   │                         # nginx_ssl, supervisor, backups, monitoring
│   ├── playbooks/            # tier1.yml, tier2.yml, tier3.yml, preflight.yml
│   ├── group_vars/
│   └── versions.yml          # dependency versions per frappe_version
├── templates/                # downloadable inventory templates (YAML/CSV) per tier
└── docs/
    ├── decisions.md          # design choices and company standards
    └── test-plan.md
```

## Tier definitions

- **Tier 1 (single server):** Nginx + bench (gunicorn, workers, scheduler, socketio)
  + Redis + MariaDB on one host.
- **Tier 2 (app + DB):** app server runs Nginx, bench and Redis; a separate DB server
  runs MariaDB, bound to its private IP, with the firewall allowing only the app server.
- **Tier 3 (web / app / DB):** web server runs Nginx reverse proxy + SSL; app server(s)
  run bench and Redis; a dedicated DB server runs MariaDB. With multiple app servers,
  handle shared files (NFS or S3) and socketio sticky sessions.

Validation must reject server lists that don't match the tier's required roles or
minimum resources, with a clear message.

## Non-negotiable rules

### Security
- Users **never upload private SSH keys**. The backend generates an ed25519 key pair
  per client, stores the private key encrypted at rest, and shows the public key for
  engineers to add to `authorized_keys`.
- All secrets (DB root password, admin password, S3 keys, SSH keys) are encrypted in
  the DB, **never logged**, and never returned to the frontend.
- Mask secrets in every log line streamed or stored.
- Keep an audit log of logins, runs, approvals and secret access.
- Only admins can approve runs on servers marked `production`.

### Automation
- Use tested Ansible roles only. **Never generate ad-hoc shell commands at runtime.**
- Everything must be idempotent: running twice is safe.
- Keep dependency versions (Python, Node, MariaDB, Redis, wkhtmltopdf) per
  `frappe_version` in `ansible/versions.yml`, based on official Frappe requirements.
  Never hardcode them elsewhere.
- **Never execute against servers without an explicit recorded approval.**
- Test only against throwaway VMs (Multipass or Vagrant locally, or cheap cloud
  instances) until a phase is signed off.

### Execution flow (fixed order)
1. Validate inventory and secrets
2. Preflight checks
3. Plan (`ansible --check --diff`)
4. **Approval gate** (user + timestamp recorded)
5. Execute with live, masked logs
6. Post-install verification
7. Handover report

On failure, stop and show the failing step and log excerpt, suggest a fix, and allow
resuming from the failed step.

---

## Phase plan

### Status (updated 2026-12-01)

| Phase | Built | Live on launchpad.8848digital.com | Real-server "Done when" |
|---|---|---|---|
| 1–3 Foundation, wizard, preflight | done | yes | done |
| 4 Tier 1 end to end | done | yes | partly: one Tier 1 install 2026-11-19; three in a row still to do (Phase 14) |
| 5 Verification, history, reports | done | yes | test backup to S3 still to do (Phase 14) |
| 6 Tier 2 and Tier 3 | done | yes | to do (Phase 14) |
| 7–9 Sizing, cloud costs, optimisation | done | yes | done |
| 10 Operations intelligence | done (second bench on client-built servers: not yet) | yes | to do (Phase 14) |
| 11 AI investigation | done | yes | real API run still to do |
| 12 Multi-cloud operations | done | yes | report for a real environment still to do |
| 13 Terraform | done | yes | `terraform validate` passed 2026-11-17; applies still to do (Phase 14) |
| 14 Field sign-off | runbook and record in docs/test-plan.md | n/a | not started: needs throwaway VMs, accounts, S3, SMTP and Slack |
| 15 Site migration | done | yes, 2026-11-25 (d1807c9) | to do |
| 16 Day-2 operations | done | yes, 2026-11-25 (d1807c9) | to do |
| 17 Access and accounts | done 2026-11-27 (D31) | yes, 2026-11-27 (b1723be) | to do: Google OAuth client, new engineer with SSO + 2FA |
| 18 App hosting | done | yes, 2026-11-23 | to do |
| 19 Security | done (npm and GitHub advisories, Frappe patches via Phase 16: still to do) | yes, 2026-11-23 | to do |
| 20 Shield: security centre, exposure scans, DevSecOps | done 2026-11-27 (D30, D32; PR checks without previews: not yet) | no | to do: exposed test VM, planted-secret repo |
| 21 Client portal: self-service site launch | done 2026-12-01 (D33) | no (deploy pending: SSH to the host blocked) | to do: test VM, wildcard DNS, SMTP |
| 22 Kubernetes tier | planned 2026-12-01 (D34, open points to confirm) | no | to do |

Phases 15 and 16 are on branch `feat/phase-14-16` (from `vercel-clone`), not merged yet.

### Phase 1 — Foundation
- [x] Monorepo skeleton matching the folder structure above
- [x] Docker Compose: frontend, backend, postgres, redis, celery worker
- [x] `.env.example` with every required variable (no real values)
- [x] Auth: email/password login, roles `admin` and `engineer`
- [x] Data models + migrations: User, Client, Deployment, Server, Secret, Run,
      RunStep, AuditLog
- [x] README with local setup steps

**Done when:** `docker compose up` starts everything, I can log in, and migrations run
cleanly.

### Phase 2 — Deployment wizard + inventory validation
- [x] Clients page (create, list)
- [x] Wizard step A: site_name, frappe_version (configurable list), apps (erpnext,
      hrms, custom repo + branch), SSL option, backup settings
- [x] Wizard step B: tier selection with explanation and diagram for each tier
- [x] Wizard step C: add servers by form, or upload YAML/CSV
- [x] Inventory Pydantic schema + tier/resource validation with clear errors
- [x] Downloadable templates for each tier in `templates/`

**Done when:** I can create a deployment for each tier, invalid inventories are
rejected with useful messages, and valid ones are saved.

### Phase 3 — SSH access + preflight
- [x] Per-client ed25519 key generation, encrypted storage
- [x] UI to show and copy the public key, with instructions
- [x] `preflight.yml` + service: SSH reachability, OS version, sudo, disk/RAM vs
      tier minimums, required ports, DNS for site_name
- [x] Preflight results page: pass/fail per check per server

**Done when:** preflight runs from the UI against a test VM and shows accurate results.

### Phase 4 — Tier 1 end to end
- [x] Ansible roles: common, mariadb, redis, bench, frappe_site, nginx_ssl,
      supervisor
- [x] `ansible/versions.yml` populated for supported frappe_versions
- [ ] `tier1.yml` playbook, first tested from the command line against a fresh VM
- [x] Celery task running the playbook via ansible-runner
- [x] Live log streaming to the browser with secret masking and step progress
- [x] Plan view (`--check --diff`) and approval gate

**Done when:** Tier 1 completes successfully from the UI three times in a row on fresh
VMs, and a second run on the same server is a no-op.

### Phase 5 — Verification, history, reports
- [x] Post-install checks: HTTPS loads, login works, workers/scheduler/socketio up,
      DB and Redis reachable
- [ ] Backups role + one successful test backup (role built and runs the test backup on
      install; the successful test backup against a VM + S3 bucket is still to do)
- [x] Monitoring role (stack per `docs/decisions.md`)
- [x] Run history with full logs, resume from failed step
- [x] Handover report page + Markdown/PDF download (credentials referenced, not
      printed)
- [x] Audit log page (admin only)

**Done when:** a finished run produces a correct report, and a deliberately broken run
can be fixed and resumed.

### Phase 6 — Tier 2 and Tier 3
- [x] `tier2.yml`: separate DB server, private bind, firewall rules
- [x] `tier3.yml`: web/proxy server, app server(s), DB server
- [x] Multi-app-server support: shared files (NFS or S3), socketio sticky sessions
- [x] Production approval restricted to admins

(Built and unit-tested; the "Done when" VM deployments are still to do. See docs/test-plan.md.)

**Done when:** both tiers deploy cleanly on fresh VMs, and verification and reports
work for each.

### Phase 7 — Sizing and tier recommendation (v2)
- [x] Client intake form: total users, concurrent users, modules, integrations,
      background job load, data volume and growth
- [x] Sizing rules engine → recommended tier + vCPU/RAM/disk per server
- [x] Claude-assisted intake: paste client notes or emails → structured intake
- [x] Recommendation pre-fills the deployment wizard

**Done when:** an intake produces a sensible recommendation that flows into a deployment.

### Phase 8 — Multi-cloud cost comparison (v2)
- [x] Pricing fetched from provider APIs (AWS, Azure, GCP, DigitalOcean, Hetzner) and
      cached, never hardcoded
- [x] Map recommended sizes to the nearest instance types per provider
- [x] Comparison page: monthly cost per provider, per tier, exportable estimate
- [x] Optional: provision servers via Terraform or provider APIs from the chosen option
      (built in Phase 13 for AWS, Azure and GCP)

**Done when:** an estimate shows current monthly costs across providers and can be
exported for the client.

### Phase 9 — Cost optimization (v3)
- [x] Pull actual usage for existing client servers (CPU, RAM, disk, traffic)
- [x] Flag oversized or idle resources and cheaper equivalents or providers
- [x] Optimization report per client


## Phase 10 — Operations Intelligence Foundation

Goal: Extend Launchpad into a continuous monitoring
and operations intelligence platform.

### Monitoring architecture
- [x] Build a lightweight Python server monitoring agent.
- [x] Register agents against existing Server records.
- [x] Authenticate agents using unique revocable credentials.
- [x] Support outbound HTTPS communication.
- [x] Collect CPU, RAM, disk and network metrics.
- [x] Monitor MariaDB, Redis, Nginx and Supervisor.
- [x] Track agent heartbeat and last successful collection.
- [x] Add monitoring configuration and retention policies.

(Built and unit-tested, see docs/decisions.md D18. Running agents on real servers is still to do.)

### Frappe-specific monitoring
- [x] Discover sites and installed applications.
- [x] Monitor background workers and queue backlogs.
- [x] Monitor scheduler health.
- [x] Collect failed and long-running job metadata.
- [x] Monitor application errors.
- [x] Track Frappe and ERPNext versions.

(Built and unit-tested, see docs/decisions.md D19. Running the probe against a real bench is still to do.)

### Backup intelligence
- [x] Detect database backup status.
- [x] Detect public/private files backup status.
- [x] Track backup age and size.
- [x] Verify backup integrity.
- [x] Record offsite backup status.
- [x] Support controlled restore testing.

(Built and unit-tested, see docs/decisions.md D20. Running the checker and a restore test against a real
bench and S3 bucket is still to do.)

### Existing client setups and projects (added 2026-11-07, on request)
- [x] Projects inside clients, with editable stages (Production, UAT, Staging, Development).
- [x] Production stages make runs admin-only.
- [x] Register a client's running setup as monitor-only (never runs install playbooks).
- [x] Read-only scan: benches, sites, versions, ports; suggests a free bench name and ports.
- [x] Agent-only install (plan -> approval -> execute), bench user/path configurable.
- [ ] Install a second bench next to a running one (needs a shared-server mode in the install roles). (Phase 16 built
      it for Launchpad-built Tier 1 hosts; client-built servers are still to do.)

(Built and unit-tested, see docs/decisions.md D21 and docs/existing-setups.md. Running the scan and the
agent-only install against a real existing server is still to do.)

### Central monitoring dashboard
- [x] Infrastructure overview.
- [x] Server health.
- [x] Site health.
- [x] Backup dashboard.
- [x] Worker and scheduler dashboard.
- [x] Historical metric charts.

### Alerts and incidents
- [x] Configurable thresholds.
- [x] Alert deduplication.
- [x] Incident lifecycle.
- [x] Incident timeline and evidence.
- [x] Email and Slack notifications.
- [x] Audit all monitoring configuration changes.

(Built and unit-tested, see docs/decisions.md D22. The "Done when" check on three real servers, with real
email and Slack delivery, is still to do. See docs/test-plan.md.)

### Done when
At least three test servers can be monitored from
one Launchpad dashboard, with accurate metrics,
working alerts and verified backup status.

## Phase 11 — AI Operations Intelligence

- [x] Integrate Claude API through a provider abstraction.
- [x] Supply structured incident evidence to AI.
- [x] Generate probable root causes.
- [x] Link recommendations to actual logs and metrics.
- [x] Provide confidence and uncertainty indicators.
- [x] Generate incident summaries.
- [x] Support engineer feedback on AI findings.
- [x] Store AI investigation history.
- [x] Require human approval for remediation.

(Built 2026-11-19 and tested with a fake Claude client, see docs/decisions.md D24. The simulated incident in
tests/test_phase11_ai.py covers "Done when" end to end; a run against the real API with a real incident is still to do.)

### Done when
A simulated production incident is detected,
investigated and presented with evidence,
probable cause and actionable recommendations.

## Phase 12 — Multi-Cloud Operations and Optimisation

(Note 2026-11-19: Phases 8, 9 and 13 already cover AWS/Azure/GCP pricing, idle and oversized detection,
optimisation reports and cost comparison. What's new here: Contabo and bare-metal servers, utilisation
trends over months, and the monthly customer-facing report.)

- [x] Support AWS, GCP, Azure, Contabo and bare metal.
- [x] Detect idle and oversized resources.
- [x] Generate resource optimisation reports.
- [x] Compare estimated infrastructure costs.
- [x] Track resource utilisation trends.
- [x] Generate customer-facing monthly reports.

(Built 2026-11-19 and unit-tested, see docs/decisions.md D25. Contabo and bare metal use price lists entered by
an admin (no pricing API exists). The report for a real existing environment is still to do.)

### Done when
The platform produces a defensible optimisation
report for an existing monitored environment.


**Done when:** for an existing client, the report shows concrete, defensible savings.

## Phase 13 — Cloud infrastructure as code (added 2026-11-17, on request)

Goal: when a client wants their infrastructure automated, Launchpad builds it with Terraform in the
client's own cloud account, then hands the servers to the existing Ansible install. Decided with the
user: generate **and** run (plan → recorded approval → apply); **AWS, Azure, Google Cloud** first;
**Frappe tiers first** (general modules later); **state and credentials in the client's own account**.

- [x] Cloud accounts per client: scoped credentials encrypted, state bucket in the client's account.
- [x] Terraform modules per cloud: network, firewall, VMs, disks, static IPs, optional DNS record.
- [x] Infrastructure stacks: tier + servers + instance types, validated like inventories; pre-filled
      from a sizing intake and the price catalog.
- [x] Generated values only (tfvars + backend config): never free-form code at runtime.
- [x] `terraform plan` → saved plan → recorded approval → apply exactly that plan, with live masked logs.
- [x] Destroying or replacing anything needs an admin; production stacks need an admin.
- [x] Outputs (IPs) flow into a deployment: the wizard pre-fills from the stack.
- [x] Download the Terraform project (zip) so the client owns and can run it themselves.

(Built and unit-tested with a fake Terraform, see docs/decisions.md D23 and docs/cloud-accounts.md. Not yet
run with the real binary: `terraform validate` and the "Done when" applies in throwaway accounts are to do.)

**Done when:** a Tier 1 and a Tier 2 stack are applied in a throwaway AWS (and Azure/GCP) account, the
servers come up reachable, the Frappe install completes on them, and destroying the stack removes
everything.

## Phase 14 — Field sign-off (added 2026-11-19)

Goal: run the "Done when" checks that were built and unit-tested but never run on real servers, before
adding more features. Fix what breaks, one role or file at a time. Follow docs/user-guide.md and
docs/test-plan.md.

- [ ] `terraform validate` for all three clouds; Tier 1 and Tier 2 stacks applied and destroyed in throwaway accounts.
- [ ] Tier 1 installed from the UI three times in a row on fresh VMs; a second run is a no-op.
- [ ] Successful test backup to S3, and one restore test.
- [ ] A deliberately broken run fixed and resumed.
- [ ] Tier 2 and Tier 3 (including two app servers) deployed, verified and reported.
- [ ] Three servers monitored from one dashboard, with real email and Slack alerts.
- [ ] Agent and scan installed on one existing (not Launchpad-built) setup.

**Done when:** every item above is checked, with dates and notes in docs/test-plan.md.

## Phase 15 — Site migration onto Launchpad (added 2026-11-19, from notes.md)

Goal: move a client's existing site, with all its data, from wherever it runs now onto a setup
Launchpad built (or an existing setup Launchpad scanned).

- [x] Migration record per site: source (an existing setup or uploaded backup files), target deployment.
- [x] Compatibility check: Frappe/ERPNext/app versions and custom apps on source vs target, with clear blockers.
- [x] Take a fresh backup on the source (database + public/private files) through a tested role; checksums.
- [x] Transfer to the target (direct between servers, or through the client's S3), never through Launchpad's own disk.
- [x] Restore on the target, run `bench migrate`, rebuild assets; plan -> recorded approval -> execute.
- [x] Post-migration checks: record counts on key doctypes, files present, login, scheduler, workers.
- [x] Cutover checklist: maintenance mode on the source, final delta backup, DNS switch, SSL; rollback steps.
- [x] Migration report in the handover report.

(Built 2026-11-25 and unit-tested with a fake Ansible run, see docs/decisions.md D28. Deployed to the Launchpad host
2026-11-25 (d1807c9, ddea940). Not yet run against real VMs:
the "Done when" below is still to do. See docs/test-plan.md.)

**Done when:** a test site with real-sized data on one VM is migrated to a Launchpad Tier 1 setup on
another VM, the checks match, and a rollback to the source works.

## Phase 16 — Day-2 operations (added 2026-11-19)

Goal: routine changes after go-live, through the same plan -> approval -> execute flow.

- [x] Install, update or remove an app on a running site (custom repo + branch).
- [x] Add another site to an existing bench.
- [x] Minor updates (`bench update`) with a backup first and automatic rollback on failure.
- [x] Major version upgrade (for example v15 -> v16), with a trial run on a restored copy first.
- [x] Install a second bench next to a running one (shared-server mode in the install roles; carried over
      from Phase 10).
- [x] SSL certificate expiry check and renewal status on the dashboard.
- [x] Maintenance windows per client: runs on production only inside an agreed window, unless an admin overrides.

(Built 2026-11-25 and unit-tested with fake Ansible runs, see docs/decisions.md D29. Major upgrades are blue/green
migrations onto a bench of the new version, with a trial on a non-production copy first; second benches are for Launchpad
Tier 1 hosts. Deployed to the Launchpad host 2026-11-25 (d1807c9). Not yet run against a real VM: the "Done when" below is
still to do. See docs/test-plan.md.)

**Done when:** on a test VM, an app is added, a minor update and a major upgrade complete (each with a
backup and a working rollback), and a second bench runs next to the first.

## Phase 17 — Access and accounts (added 2026-11-19)

Goal: make Launchpad ready for the whole team. Users page exists (admin creates, edits, disables).

- [x] Users change their own password; forced change on first login.
- [x] Two-factor authentication (TOTP) for everyone, required for admins.
- [x] Single sign-on: Google Workspace, only for users an admin created (decided 2026-11-27, D31).
- [x] IP allowlist for admin sign-ins (moved here from Phase 20A, see D30).
- [x] Per-client access: engineers see only the clients they're assigned to.
- [x] Session list and "sign out everywhere".

(Built 2026-11-27 and unit-tested with a fake Google, see docs/decisions.md D31. Not deployed yet; the "Done when"
needs a Google OAuth client in 8848 Digital's Workspace. See docs/test-plan.md.)

**Done when:** a new engineer signs in with SSO and 2FA, sees only their assigned clients, and every
access change shows in the audit log.

## Phase 18 — App hosting, Vercel-style (added 2026-11-21, on request; branch `vercel-clone`)

Goal: deploy any web app or site (static HTML, React, Next.js, Node.js, Python) from a git repo onto a
client's **hosting servers**, by choosing a platform, through the same plan -> approval -> execute flow.
See docs/decisions.md D26. (Started 2026-11-24 on request, before Phase 14 sign-off.)

### 18A — Hosting servers
- [x] New server role `hosting` (separate from Frappe tier servers; never shared with a Frappe bench).
- [x] `hosting_server` Ansible role: Docker engine, Caddy reverse proxy with automatic SSL, firewall
      (22/80/443 only), log rotation, image cleanup. Versions in `ansible/versions.yml`.
- [x] Prepare a hosting server from the UI: preflight -> plan -> approval -> execute.
- [x] Hosting servers can come from a Terraform stack (Phase 13) or be added by hand.

### 18B — Apps (many per server)
- [x] App record under a client/project: name, repo URL + branch (private repos via a per-client deploy key),
      platform, root directory, build command, start command, output directory, internal port, domain(s).
- [x] Platform presets with tested Dockerfile templates: Static HTML, React/Vite (static), Next.js
      (standalone), Node.js, Python (FastAPI/Flask/Django via uvicorn/gunicorn), custom `Dockerfile`.
- [x] Many apps on one hosting server: unique container names, internal ports allocated automatically,
      routing by domain in Caddy, CPU/RAM limits per app.
- [x] Environment variables per app and per stage: entered in a form or pasted as `.env`, encrypted at rest,
      never returned to the frontend after saving, masked in all logs. Build-time vs runtime flag
      (e.g. `NEXT_PUBLIC_*` is build-time).
- [x] Validation with clear errors: missing commands for the platform, domain clash, port clash, server
      not prepared.

### 18C — Deploys
- [x] Deploy pipeline: clone repo at branch -> build image on the server -> start new container ->
      health check -> switch Caddy route -> stop old container (zero downtime).
- [x] Live, masked build and deploy logs; deploy history per app with commit hash and who deployed.
- [x] Keep the last 5 images; one-click rollback to any of them.
- [x] Approval: required on Production stages (admin only); other stages deploy straight away.
- [x] Runtime logs (tail) and restart / stop / start per app.
- [x] Remove an app (container, image, route, certificate) with confirmation.

### 18D — Later
- [x] GitHub/GitLab webhook: auto-deploy on push to the chosen branch.
- [x] Preview deployments per branch / pull request on a wildcard subdomain.
- [x] Add-on services per app: PostgreSQL, Redis (containers with volumes and backups).
- [x] App health and resource usage in the monitoring dashboard; alerts when an app is down.
- [x] Hosting costs in the optimisation and monthly reports.

(18A-D built 2026-11-24 and unit-tested with fake Ansible runs, see docs/decisions.md D26 "As built". Not yet run
against a real hosting server: the "Done when" below is still to do. See docs/test-plan.md.)

**Done when:** on a test hosting server, a static site, a React app, a Next.js app, a Node.js API and a
Python API are deployed from git with their own domains, SSL and environment variables, all running side by
side; a redeploy has no downtime; a rollback works; and a Production deploy is blocked until an admin approves.

## Phase 19 — Security: scan, hardening, patches (added 2026-11-23, on request; branch `feat/security`)

Goal: secure servers and sites the same way Launchpad installs and monitors them: a one-click scan with a
score and checklist, tested fixes, and patching through plan -> approval -> execute. Works on Launchpad-built
servers and on existing setups (Phase 10). See docs/decisions.md D27. (Phase 18, app hosting, is planned on
branch `vercel-clone`.)

### 19A — Security scan (read-only)
- [x] Scan any server or site from the UI (read-only, no changes): score, and pass/fail per check with risk
      level, explanation and the fix that would be applied.
- [x] Server checks: SSH key-only login, no root login, no empty passwords; firewall default deny and
      listening ports match the expected set; MariaDB and Redis not reachable publicly, Redis password set,
      no anonymous or remote-root MariaDB users; fail2ban running; automatic security updates configured;
      pending (security) updates and reboot required; extra UID 0 users and sudoers reviewed; time sync;
      permissions on `site_config.json` and private files.
- [x] Site checks: HTTP -> HTTPS redirect, TLS 1.2+ only, HSTS, certificate expiry, security headers
      (X-Frame-Options, X-Content-Type-Options, Referrer-Policy), nginx version hidden, private files not
      reachable from outside.
- [x] Frappe checks: `developer_mode` and `allow_tests` off on production, Administrator password strength
      and 2FA, login attempt lockout, session expiry, public signup, encrypted backups, Frappe/ERPNext
      version behind the latest patch release of its series.
- [x] Vulnerability check: installed OS packages against Ubuntu security notices; custom app dependencies
      (`pip-audit`, `npm audit`); Frappe security advisories. (Built: pending updates from the Ubuntu security
      pocket, the bench's Python packages against OSV.dev, Frappe/ERPNext behind the latest patch release.
      Still to do: npm packages and GitHub security advisories.)
- [x] Scan history per server/site; scan results downloadable (Markdown/PDF), with no secrets or IPs in the
      customer version.

(19A built 2026-11-23 and unit-tested, see docs/decisions.md D27. Not yet run against a real VM.)

### 19B — Hardening (fixes)
- [x] `hardening` Ansible role, one tagged task per check, idempotent; the "Fix" button runs only that tag
      through plan -> approval -> execute. Never ad-hoc commands.
- [x] "Harden all" for a server; hardening added to the Tier 1/2/3 playbooks for new installs.
- [x] Lock-out safety: confirm Launchpad's key works before SSH changes, validate with `sshd -t` before
      reloading, keep the current session until the new one is verified.

### 19C — Patch management
- [x] Pending OS updates per server (security vs other), with "reboot needed".
- [x] Patch run: plan (exact package list, reboot yes/no, expected downtime) -> approval -> backup ->
      apply -> reboot if needed -> post-install verification -> report.
- [x] **Production: only with an admin approval and a scheduled downtime window** (date, time, expected
      duration recorded on the approval; the run refuses to start outside the window). No automatic
      updates or reboots on production.
- [x] Non-production: automatic security updates (unattended-upgrades) allowed, per client setting.
- [x] Tier 3 with several app servers: patch one app server at a time and verify before the next.
- [ ] Frappe/ERPNext patch releases use Phase 16's update flow (backup first, rollback on failure).
      (Phase 16's update flow exists since 2026-11-25; wiring patch runs to it is still to do.)

### 19D — Continuous security monitoring
- [x] Agent reports security facts hourly: pending security updates, reboot required, listening ports,
      SSH settings, firewall state.
- [x] Alerts through the incident flow: security updates pending over 7 days, database/Redis port public,
      certificate expiring within 14 days, failed-login spikes, a check that passed now failing.
- [x] Security score per server/site on the dashboard, with history.
- [x] Security section in the monthly customer report (Phase 12).

(19B-D built 2026-11-23 and unit-tested with fake Ansible runs, see docs/decisions.md D27. Not yet run against a
real VM: the "Done when" below is still to do. See docs/test-plan.md.)

**Done when:** a deliberately weakened test VM scores low, the fixes bring it to a full pass without locking
Launchpad out, a production patch run is refused without admin approval and outside its downtime window and
completes with verification inside it, and the score shows on the dashboard and in the monthly report.

## Phase 20 — Shield: security centre and DevSecOps (added 2026-11-27, on request)

Goal: gather everything security-related into one top-level section of Launchpad, called **Shield**,
and add network exposure scanning and code checks on every deploy. Builds on
Phase 19 (server/site scans, hardening, patches) instead of duplicating it. Decisions in docs/decisions.md D30
(2026-11-27).

### 20A — Session awareness (for every user)
- [x] Corner badge in the app header: "Signed in from <public IP> · <city, country>", and the last
      sign-in time and IP; click for the user's recent sign-ins.
- [x] Real client IP resolved correctly behind the reverse proxy (trusted-proxy list, `X-Forwarded-For`
      read only from trusted hops), stored on every audit log entry.
- [x] IP enrichment: reverse DNS, country/city and ASN/ISP from a local GeoIP database (no per-login
      calls to third-party services).
- [x] New-location alert: a sign-in from an IP/country the user hasn't used before is flagged in the audit
      log and emailed to the user (and admins for admin accounts).
(Admin sign-in IP allowlist moved to Phase 17.)

### 20B — IP lookup and exposure scan
- [x] IP / hostname lookup tool: forward and reverse DNS, GeoIP, ASN/owner, whether it belongs to a
      registered server, cloud provider detection.
- [x] Port scan (nmap, run in a container on the worker) of TCP top ports or full range, with service and
      version detection and TLS details; results stored per scan, with history and diffs ("port 3306 newly open").
- [x] **Scope guard:** scans only run against IPs of servers registered under a client, or targets an admin
      adds to a client's scan scope with a recorded authorisation (who, when, reference). Arbitrary IPs are
      refused. Rate-limited, no aggressive/intrusive scripts. Every scan is audited.
- [x] Findings with risk level and recommended fix: compare open ports with the expected set for the server's
      role and tier (e.g. MariaDB 3306 / Redis 6379 public = critical); where Phase 19's `hardening` role has a
      matching tagged task, offer the "Fix" button (plan -> approval -> execute).
- [x] Scheduled external scans per client, frequency chosen by the user when setting it up (off, daily,
      weekly or monthly); a newly opened unexpected port raises an incident.

### 20C — Shield section (UI)
- [x] Top-level "Shield" area grouping: overview score, server/site scans (Phase 19), exposure scans (20B),
      code scans (20D), patches, sign-in activity, security incidents.
- [x] Overview: worst findings first across all clients, trend over time, per-client security score.
- [x] Customer-facing security report per client (Markdown/PDF, no secrets or internal IPs), also in the
      monthly report.

### 20D — DevSecOps: checks on every deploy
- [x] Code checks on the hosting server, after the clone and before the build, in the Phase 18 deploy
      pipeline, and before installing a custom Frappe app (Phases 4 and 16): secrets in code (gitleaks), static analysis (semgrep; bandit for Python),
      dependency vulnerabilities (osv-scanner / trivy fs for pip, npm, yarn, pnpm lockfiles), Dockerfile lint
      (hadolint).
- [x] Container image scan after build (trivy image) and an SBOM (syft) stored per deploy.
- [x] Infrastructure-as-code checks on generated Terraform (trivy config / checkov) before `terraform plan` (Phase 13).
- [x] Findings never block a deploy: every finding, critical included, is shown in the checks with its risk
      level, file and line and the recommended fix; critical findings are highlighted on the deploy page and in
      the Shield overview.
- [x] Scanner versions pinned in `ansible/versions.yml` (one pinned scanner image), never installed ad hoc
      at runtime.
- [x] Results on the deploy page and run log (masked: a found secret is shown as file + line, never its value);
      findings history per app; suppress a finding with reason and expiry.
- [x] Optional DAST: OWASP ZAP baseline (passive) scan against Preview/Staging URLs after deploy, never against
      Production without an admin approval.
- [ ] Repo webhook (Phase 18D) runs the checks on pull requests and reports status back to GitHub/GitLab.
      (Done for pull requests with preview deployments, which run the checks and post the commit status; pull
      requests without previews: still to do.)

(Built 2026-11-27 and unit-tested with fake nmap, scanners and Ansible runs, see docs/decisions.md D32. Not deployed yet; the "Done when" below
needs a deliberately exposed throwaway VM and a test repo. See docs/test-plan.md.)

**Done when:** every user sees their public IP and last sign-in in the header and a sign-in from a new
location is flagged; a port scan of a deliberately exposed test VM lists the open ports, flags MariaDB/Redis as
critical, the fix closes them and a re-scan passes; a scan of an IP outside every client's scope is refused; a
test repo with a planted secret and a vulnerable dependency shows both as critical in the deploy checks, and
they clear after the fix; and all of it shows in the Shield overview and the client's security report.

## Phase 21 — Client portal: self-service site launch (added 2026-12-01, on request)

Goal: once 8848 Digital has set up a client's servers, the client's own admin can launch a new Frappe
website from Launchpad in a few clicks, without an engineer, and sees a small dashboard of their sites.
Builds on Phase 16's "add a site to an existing bench" flow (`day2` role, `site_add`); nothing runs on
servers that isn't a tested role. Design in docs/decisions.md D33.

### 21A — Client admin role and portal
- [x] New role `client_admin`, tied to exactly one client. An admin (or the client's assigned engineer)
      invites them; 2FA required; Google SSO optional (Phase 17).
- [x] Separate portal at `/portal`: no servers, IPs, keys, inventories, runs, raw logs or other clients.
      Every API route checks the client scope server-side; tenant-isolation tests for every portal endpoint.
- [x] Client admins can invite read-only `client_viewer` users for their own client.

### 21B — Launch-ready benches (set up by 8848 Digital)
- [x] An admin marks a verified bench as **launch-ready** for a client, with a **launch policy**: allowed
      apps (from the bench's installed apps), maximum number of sites, required disk headroom, allowed
      domains (a wildcard subdomain and/or custom domains). Engineers approve it on non-production benches.
- [x] The approval of the launch policy is recorded like any approval (user, timestamp, revision). Requests
      that fit the policy run under it; anything outside it is refused with a clear message (an engineer can
      still make the change through the normal day-2 flow).
- [ ] Scheduled S3 backups of added sites: the backups role covers each bench's main site only (true since Phase
      16). Added sites have "Back up now" and their local backups until the role covers every site.
- [x] Production benches: only an admin can set or change their launch policy.
- [x] Wildcard DNS record per launch-ready bench (checked when the policy is saved); each site gets its own Let's
      Encrypt certificate instead of a wildcard one (no DNS provider credentials needed, D33).

### 21C — "Launch website" (client admin)
- [x] Three-step form: site address (subdomain from a dropdown, or a custom domain), apps (checkboxes
      limited to the policy), first user (name and email). Optional: time zone and country (set on the site);
      company and currency are asked by Frappe's own setup wizard at first sign-in.
- [x] Checks before anything runs, with plain-language errors: name free, quota left, enough disk, custom
      domain's DNS points to the bench (CNAME/A check, with copy-paste instructions).
- [x] Runs the Phase 16 site-add flow: validate -> plan -> approval (the launch policy) -> execute -> verify ->
      SSL. Engineers see the usual masked logs; the client sees a simple progress bar (Preparing, Creating
      database, Installing apps, Securing with SSL, Ready).
- [x] The first user gets a set-password email (sent by Launchpad, with the new site's own reset link); no
      password is shown in Launchpad.
- [x] On failure the client sees "Our team has been notified"; an incident is raised (rule `portal_request`), and
      an engineer opens the failed run, fixes the cause and retries the request (or closes it).
- [x] Every request audited (`portal.request_created`, `_started`, `_completed`, `_failed`, `_refused`, `_retried`).

### 21D — Client dashboard
- [x] Sites list: status (up/down), URL, apps and versions, SSL expiry, last successful backup, disk used,
      active users, 30-day uptime. Uptime from Launchpad's own 5-minute check; the rest from Phase 10 monitoring
      (users and storage need the Frappe probe 1.3.0).
- [x] Quotas: sites used vs allowed, storage used.
- [x] Self-service actions, each audited: open site, back up now, add an app (launched sites), download backups
      (the site's own Backups page with Frappe's signed links, so backups never pass through Launchpad).
- [x] Monthly and security reports (Phases 12 and 20, customer copies) downloadable from the portal.
- [x] Deleting launched sites and adding apps to them are in the portal (decided 2026-12-01); restores, updates and
      changes to the main site stay with the team (D33).

(Built 2026-12-01 and unit-tested with fake Ansible runs, see docs/decisions.md D33. Not yet run against a real VM: the
"Done when" below is still to do. See docs/test-plan.md.)

**Done when:** on a test Tier 1 bench marked launch-ready, a client admin who can't see any server details
launches two sites (one subdomain, one custom domain) with SSL in under 10 minutes each without an engineer;
a launch over quota or with an app outside the policy is refused with a clear message; a deliberately failed
launch raises an incident that an engineer resumes; the dashboard shows correct status, backup and SSL data;
and a client admin of client A gets 403 for every portal call about client B.

## Phase 22 — Kubernetes tier (added 2026-12-01, on request)

Goal: add Kubernetes as a deployment target next to Tiers 1-3, for clients who need autoscaling, many sites
or high availability. Same rules: tested, pinned components only, plan -> recorded approval -> apply, nothing
ad hoc. Design in docs/decisions.md D34 (open points marked there).

### 22A — Clusters
- [ ] Cluster record per client: managed (EKS, AKS, GKE through Phase 13 Terraform modules) or k3s on the
      client's VMs (Ansible role `k3s`, for Contabo, bare metal and small clients).
- [ ] Kubeconfig stored encrypted, never shown; a per-client service account with least privilege.
- [ ] Cluster add-ons as pinned Helm releases: ingress-nginx, cert-manager, metrics-server, a ReadWriteMany
      storage class (EFS, Azure Files, Filestore, or NFS/Longhorn on k3s). Versions in `ansible/versions.yml`.
- [ ] Cluster preflight: API reachable, Kubernetes version supported, node resources vs tier minimums, RWX
      storage class present, ingress has a public IP, DNS.

### 22B — Frappe on Kubernetes
- [ ] Images: one image per client app set (frappe_docker layered build from an apps list), scanned with the
      Phase 20D checks, pushed to the client's own registry; tags pinned per deploy.
- [ ] Deploy with the official `frappe/helm` ERPNext chart (pinned), values generated from the deployment
      record, never free-form: gunicorn, workers (short/long/default), scheduler, socketio, Redis.
- [ ] MariaDB outside the cluster by default: a Tier 2-style DB server or managed MariaDB (D34).
- [ ] Plan = `helm diff upgrade` -> recorded approval -> `helm upgrade --atomic` with live masked logs.
      Rollback = `helm rollback` to the last good revision.
- [ ] Sites created by a Kubernetes Job, so Phase 21's "Launch website" also works on Kubernetes benches.
- [ ] Autoscaling: HPA for gunicorn and workers (min/max per deployment); pod disruption budgets.
- [ ] Backups as a CronJob to the client's S3 (Phase 5 settings); restore test as a Job.

### 22C — Operations on Kubernetes
- [ ] Monitoring: Phase 10 agent as a DaemonSet plus kube-state metrics; pod restarts, pending pods, HPA at
      max and PVC usage raise incidents. Frappe probe runs as a Job.
- [ ] Day-2 (Phase 16): app add/update and minor updates = new image -> migrate Job -> rolling update, with
      a backup first and automatic rollback.
- [ ] Shield (Phase 20): cluster checks (RBAC, public services, privileged pods, network policies, image
      vulnerabilities), fixes through Helm values.
- [ ] Sizing (Phase 7) recommends Kubernetes above agreed thresholds; cost comparison (Phase 8) includes
      managed control-plane and node pool prices.
- [ ] Migration (Phase 15): move a site from a VM bench onto a Kubernetes bench.

**Done when:** in a throwaway account, a k3s cluster and one managed cluster are created; ERPNext is deployed
with the Helm chart from the UI after a recorded approval; two sites are launched (one from the client portal);
a load test scales gunicorn up and back down; an update rolls out without downtime and a failed one rolls back;
a backup and restore test pass; monitoring shows the cluster; and destroying the stack removes everything.

---

## Commands

Fill these in during Phase 1 and keep them current.

```
# start everything
docker compose up --build

# backend tests
docker compose exec backend pytest

# migrations
docker compose exec backend alembic upgrade head

# frontend dev
cd frontend && npm run dev

# run a playbook manually against a test VM
cd ansible && ansible-playbook -i <inventory> playbooks/tier1.yml --check --diff

# validate the Terraform modules (all clouds, pinned providers, no credentials needed)
docker compose exec worker sh /terraform/validate.sh
```
