# Decisions and company standards

Record design choices and confirmed company standards here. "Open" items must be
answered by 8848 Digital before the phase that needs them.

## Company standards (target servers)

| Topic | Status | Decision | Needed by |
|-------|--------|----------|-----------|
| Supported OS / versions | Decided 2026-11-04 | Per Frappe version: **v15 on Ubuntu 22.04 or 24.04; v16 on Ubuntu 24.04 only** (`ansible/versions.yml` → `ubuntu`). Anything else fails preflight | Phase 3 (preflight) |
| SSH user for automation | Decided 2026-11-04 | Entered per server, default `ubuntu`. Must have passwordless sudo | Phase 3 |
| Frappe system user name (e.g. `frappe`) | Decided 2026-11-04 | `frappe` (runbooks), with passwordless sudo, see D11 | Phase 4 |
| Bench directory path (e.g. `/home/frappe/frappe-bench`) | Decided 2026-11-04 | `/home/frappe/frappe-bench` (runbooks) | Phase 4 |
| Supported `frappe_version` list | Decided 2026-11-04 | `version-15`, `version-16` | Phase 2 (wizard) |
| Ports exposed / internal (SSH, HTTP/S, MariaDB, Redis) | Decided 2026-11-04 | 22/80/443 on the web (or web+app) server; 3306 (MariaDB) and 6379 (Redis) free, reachable only on private IPs between tier servers | Phase 3 |
| SSL provider (Let's Encrypt via certbot?) | Decided 2026-11-04 | `bench setup lets-encrypt <site>` (runbooks) | Phase 4 |
| Minimum resources per tier/role (vCPU, RAM, disk) | Decided 2026-11-04 | Every server, any role or tier: ≥ 1 vCPU, ≥ 2 GB RAM, ≥ 24 GB disk. Warn (don't reject) below 4 GB RAM | Phase 2 (validation) |
| Backup target (S3 / S3-compatible / other) and retention | Decided 2026-11-05 | S3 (or S3-compatible). Daily at 02:00 server time; 7 days on the server, 30 days in S3 (defaults, editable per deployment). See D12 | Phase 5 |
| Monitoring stack | Decided 2026-11-05 | Prometheus node_exporter on every server (127.0.0.1 unless scrape IPs are configured) + sysstat history. See D12 | Phase 5 |
| Server / hostname naming convention | **Open**, 8848 to decide | Until then, free-text hostnames are allowed (validated only as RFC 1123 hostnames) | Phase 2 |
| Tier 3 shared files: NFS or S3 | Decided 2026-11-05 | NFS: the first app server exports the bench `sites` directory to the other app servers. See D13 | Phase 6 |

## Platform decisions (Phase 1)

### D1. Auth: JWT in an httpOnly cookie, proxied through Next.js
- The backend issues an HS256 JWT (8h default) on login, set as an httpOnly, SameSite=Lax
  cookie (`launchpad_session`). It's also returned in the body for API/CLI clients that
  send `Authorization: Bearer`.
- Next.js rewrites `/api/*` to the backend, so the browser sees one origin: no CORS and
  no tokens in JS-readable storage.
- Every request reloads the user from the DB, so deactivating a user takes effect immediately.
- Failed logins return the same message for unknown users and bad passwords, with a
  dummy bcrypt check to keep timing similar.
- Frontend `proxy.ts` (Next 16's name for middleware) only redirects users without a
  cookie to `/login`. Authorization is enforced by the backend.

### D2. First admin bootstrapped from env
`FIRST_ADMIN_EMAIL` / `FIRST_ADMIN_PASSWORD` create an admin on startup **only when no
admin exists**. After that, admins manage users via `/api/users`. The last active admin
can't be demoted or deactivated.

### D3. Enums stored as VARCHAR + CHECK, not native PG enums
Adding a status value is then a small migration, with no `ALTER TYPE`. The same schema
also runs on SQLite for tests.

### D4. Secrets encrypted with Fernet (AES-128-CBC + HMAC)
One key (`SECRETS_ENCRYPTION_KEY`) from env. `Secret.ciphertext` is never serialized, and
`Secret.__repr__` omits it. Key rotation (MultiFernet) can come later if needed.

### D5. Server environment lives on `Server`
`servers.environment` (`production` / `staging` / `development`, default `staging`).
A run needs admin approval if any target server is `production` (enforced in Phase 4/6).

### D6. Run model supports approval and resume from the start
`runs.approved_by_id` + `approved_at` record the approval gate. `plan_run_id` links an
execute run to the plan it was approved from. `resumed_from_run_id` + `start_at_step`
support resuming from a failed step. `run_steps.log` stores **already-masked** output.

### D7. Tests run on SQLite by default
`pytest` needs no services. One test checks that the models and migrations haven't drifted.
Set `TEST_DATABASE_URL` to run the suite against PostgreSQL.

### D8. Dev ports bound to 127.0.0.1
Postgres, Redis, API and frontend are reachable only from the local machine.

### D9. Hosting: one EC2 host, Docker Compose behind host Nginx (2026-11-04)
- `https://launchpad.8848digital.com` runs on an AWS EC2 Ubuntu 24.04 host (ap-south-1),
  with `docker-compose.prod.yml` in `~/frappe-launchpad`.
- Host Nginx terminates TLS (Let's Encrypt via certbot, auto-renew timer, registered
  without an email) and proxies to the frontend on `127.0.0.1:3000`. The backend (`:8000`)
  is never exposed. The browser reaches it only through the frontend's `/api` proxy.
- Nginx **overwrites** `X-Forwarded-For` with the client IP. The backend trusts it
  (`FORWARDED_ALLOW_IPS=*`), so the audit log records real client IPs.
- HSTS, `X-Frame-Options: DENY`, `nosniff` and a referrer policy are set at Nginx.
  `COOKIE_SECURE=true`.
- ufw allows SSH + 80/443 only. 2 GB swap on the 2 GB instance.
- This host runs Launchpad only. It must never be used as a Frappe deployment target.
- TODO: restrict 80/443 (and 22) in the security group to 8848 office/VPN IPs; add a
  git remote so deploys come from `git pull`; nightly `pg_dump` backup of Launchpad's own DB.

### D10. SSH keys and preflight (Phase 3)
- Each client gets an ed25519 key when it's created, generated by `cryptography`. The private key
  (OpenSSH format) is a `secrets` row encrypted with Fernet. The public key is stored on the client
  with the comment `launchpad-<code>`. Any engineer can generate a missing key; only admins can rotate one.
- Preflight is **read-only** fact gathering, so it runs before the approval gate (flow step 2).
  `ansible/playbooks/preflight.yml` only *collects* facts with fixed tasks (`setup`, `/usr/bin/true`
  with become, `df`, `ss -Htln`, `wait_for`). `app/services/preflight.py` decides pass/fail, so every
  rule is unit-tested.
- Measured hardware is compared with 10% slack (`MEASURED_TOLERANCE`): a "2 GB" instance reports
  ~1.9 GiB, and a 24 GB volume ~22–23 GiB. If disk size can't be measured, the result is a warning, not 0 GB.
- Ports by role: web 80/443, app 6379, db 3306 must be free. Multi-server tiers check TCP 22 between
  servers' private IPs. DNS is resolved from the Launchpad host and compared with the web server's
  public IP. It's a failure only when SSL is on (Let's Encrypt needs it), otherwise a warning.
- Host keys: trust on first use (`StrictHostKeyChecking=accept-new`), stored in a persistent
  `known_hosts` volume (`sshdata`). A changed host key fails SSH with a clear message.
- The private key reaches ansible-runner only in a temporary directory that's deleted after the
  run. Reading it is audited (`secret.accessed`). Logs pass through the masker (known secrets,
  private key blocks, `*password*=` style assignments) before they're stored.
- Phase 4 note: after Launchpad installs Nginx/Redis/MariaDB, the "ports free" check will see our own
  services. A re-run of preflight on an installed server needs to treat them as expected.

### D11. Frappe install standard: 8848 DevOps runbooks, native install (2026-11-04)
- The source of truth is the runbooks in `docs/refrences/` ("Frappe v15/v16 ERPNext Installation &
  Operations Guide"). The Ansible roles reproduce their steps in order. Dependency versions are copied
  into `ansible/versions.yml` and live nowhere else.
- **Frappe/ERPNext is never installed in Docker.** It's a native install on the client servers, as in
  the runbooks. Docker is only used to run Launchpad itself (D9).
- Where commands run, by tier:
  - Tier 1: every step on the single server.
  - Tier 2: MariaDB steps (install, secure, utf8mb4, bind to private IP, firewall 3306 to the app
    server only) on the **DB server**. Everything else (Python, Node/nvm, Redis, wkhtmltopdf, bench,
    site, nginx, supervisor, fail2ban, SSL) on the **app server**. The app server gets only the MariaDB
    *client* and dev libraries, of the same major version, so `bench backup/restore` work.
  - Tier 3: as Tier 2, plus the nginx reverse proxy and SSL on the **web server** (Phase 6).
- v15 on Ubuntu 22.04 follows its own runbook ("...GuideUbunut22.04.pdf", 2026-11-04): system
  Python 3.10 (+ `python3.10-dev`, `python3-distutils`, `software-properties-common`), MariaDB 10.6,
  and `pip3 install frappe-bench` *without* `--break-system-packages`. These differences are in
  `versions.yml` → `version-15.os_overrides["22.04"]`.
- Apps: ERPNext, Payments (optional) and Frappe HR (optional, needs ERPNext), installed in the order
  ERPNext → Payments → HR (`common.app_install_order`), then any custom apps.
- From the 22.04 runbook, applied on every OS (harmless and idempotent): `chmod o+rx /home/frappe` so
  nginx can read static files; scheduler enabled and maintenance mode off before
  `bench setup production`.
- Interactive runbook steps are done non-interactively with the same result:
  `mysql_secure_installation` becomes idempotent tasks (root password set, unix_socket off for root,
  anonymous users, remote root and the test DB removed). nvm is pinned (`common.nvm_version`) instead
  of installed from `master`. The MariaDB 11.8 apt repo is configured as an apt source with its
  signing key instead of piping `mariadb_repo_setup` to bash.
- Decided 2026-11-04 (the user accepted the recommendations):
  - **Tier 2/3 DB access:** MariaDB `root` is allowed from `localhost` and from the app server's
    private IP only. MariaDB binds to the DB server's private IP, and ufw allows 3306 from the app
    server only. The bench flow (`--db-root-password`, `--db-host`) is unchanged.
  - **`frappe` user:** no password, with passwordless sudo on every server through
    `/etc/sudoers.d/frappe-launchpad` (changed 2026-11-07 at the user's request: engineers run
    `sudo supervisorctl` as `frappe`). This gives the user full root, so anyone or anything running as
    `frappe` can become root. Ansible still runs as the SSH user with `become`, and the supervisor role
    still runs `bench setup sudoers` on every app server (`bench setup production` doesn't add it).
  - **Size warnings:** production servers below the runbook's recommended 4 vCPU / 8 GB RAM / 40 GB
    disk get a warning (not a rejection). Every server warns below 4 GB RAM. The hard minimum stays
    1 vCPU / 2 GB / 24 GB.
  - **fail2ban** is installed on every server (as in the 24.04 runbooks), and `dns_multitenant on` is
    set before `bench setup production` everywhere (the 24.04 order).
- Credentials: Launchpad generates the MariaDB root password and the site Administrator password per
  deployment and stores them as encrypted Secrets. They're never shown in the UI. An engineer with
  shell access to the Launchpad host can reveal one with `python -m app.cli reveal-secret`, which is
  audited, until the Phase 5 handover report references them.

### D12. Verification, backups, monitoring, resume, reports (Phase 5, 2026-11-05)
- **Verification** (flow step 6) runs automatically after every successful install, and on demand.
  It's read-only, so it needs no approval. `ansible/playbooks/verify.yml` only collects facts
  (service states, `supervisorctl status`, Redis PING on the URLs in `common_site_config.json`,
  `bench list-apps` as the DB check, the scheduler state, the last backup status, node_exporter).
  `app/services/verify.py` decides pass/fail. The site itself is checked from the Launchpad host
  the way a user reaches it: `/api/method/ping`, the TLS certificate's expiry (warn under 14 days),
  an Administrator login with the stored password (then logout), and the socket.io polling
  handshake through nginx.
- **Backups**: `/usr/local/bin/lp-backup` (a fixed script in `roles/backups/files`, not generated
  at runtime) runs `bench --site <site> backup --with-files` from the frappe user's cron, uploads the
  new files with boto3 to `s3://<bucket>/<prefix>/<client code>/<site>/YYYY/MM/DD/`, deletes S3
  objects older than the S3 retention, deletes local backups older than the local retention, and
  writes `~frappe/.launchpad/last_backup.json` for verification. S3 keys live in
  `/etc/launchpad/backup.json` (owner frappe, 0600). The install runs one test backup, and again
  on later installs only if the last one failed (so a re-run stays a no-op). Without a bucket and keys,
  backups stay on the server and verification warns.
  Needed IAM permissions on the prefix: `s3:PutObject`, `s3:ListBucket`, `s3:DeleteObject`.
- **Monitoring**: node_exporter (version in `versions.yml`, checksum-verified download, systemd
  unit, `--collector.systemd --collector.processes`) on every server. It listens on `127.0.0.1:9100`
  by default, so no port is opened; Launchpad reads it over SSH. With `MONITORING_SCRAPE_IPS` it
  listens on all interfaces and ufw allows only those IPs. sysstat keeps 28 days of 10-minute
  CPU/memory/disk/network samples, which Phase 9 usage reports read.
- **Supervisor on 24.04 with current bench** (found on a real deployment, 2026-11-07): `frappe-bench`
  requires `setuptools>=83`, which no longer ships `pkg_resources`, and Ubuntu's supervisor 4.2.5 can't
  start without it. The supervisor role checks the import and reinstalls `python3-pkg-resources` if it
  fails. The role follows the production steps: `bench setup nginx` and `bench setup supervisor` run
  before `bench setup production`, because bench reads `restart_supervisor_on_update` (which `bench setup
  supervisor` sets) before generating the config, so otherwise the first run doesn't load it. Afterwards
  it restarts nginx and makes sure redis-server and supervisor are running. `dns_multitenant on` stays
  before these steps rather than last, because `bench setup lets-encrypt` refuses to run without it.
- **Node on the PATH**: newer bench starts socket.io with `bench socketio`, which needs `node` on the PATH,
  and supervisor's PATH doesn't include nvm. The supervisor role links node, npm, npx and yarn into
  `/usr/local/bin`.
- **Automatic repair**: if a bench process isn't RUNNING, the supervisor role runs once `bench setup
  supervisor`, `bench setup redis`, `supervisorctl reload` and `bench restart`, then checks again and
  includes recent error logs in any failure. `bench setup socketio` is left out: it's deprecated and does
  nothing. Tier 3 servers sharing Redis only reload and restart, since regenerating would undo their setup.
- **"Repair" buttons**: on a failed install, "Repair and continue" resumes from step 2; on a failed
  verification, "Repair" creates a full plan to approve. Every step is idempotent, so they reuse the normal
  flow and record the same approval. They run no separate commands.
- **Scheduler**: a new site has `enable_scheduler` off in System Settings, so the role checks
  `is_scheduler_disabled` and runs `bench enable-scheduler`. Frappe v16 prints `true`/`false`, older
  versions `True`/`False`; verification reads either.
- **Bench commands as `frappe`**: the install and verification both run `sudo -n supervisorctl status`
  as `frappe`, because that's what `bench restart` runs.
- **Let's Encrypt**: `bench setup lets-encrypt` asks before overwriting `nginx.conf` even with
  `--non-interactive`, so the role answers on stdin. The certificate appears before `nginx.conf` is
  written, so "finished" means the certificate and bench's renewal cron job both exist.
- **Resume from a failed step**: "Resume" on a failed install creates a new execute run that
  records its own approval (user + time), keeps the original plan link, and runs the playbook with
  `--tags` for the failed step onwards. The prepare and report tasks are untagged, so they always
  run. The two bench tasks that compute the Node/bench PATH are tagged `always`, because later roles
  need it. You can't skip past the failed step, and only the latest install can be resumed.
  Production still needs an admin. A failed run stores a log excerpt and a suggested fix
  (`app/services/hints.py`, ordered regex rules).
- **Run history**: every run keeps its masked per-step logs. `GET /api/runs/{id}/log` downloads
  them as one text file (audited).
- **Handover report**: built from the deployment, the latest successful install, the latest
  verification and the secrets table. Credentials are *referenced* (label, secret name, when stored,
  the audited `reveal-secret` command), never printed. Markdown and PDF (fpdf2, core fonts, so
  non-Latin-1 characters are transliterated) render from the same section list. Downloads are audited.
- **Audit log page**: `GET /api/audit-logs` (admin only), filter by action or action prefix
  (`run.`), actor email, target, and time range; paginated.

### D13. Tier 2 and Tier 3 (Phase 6, 2026-11-05)
- **Playbooks** `tier2.yml` / `tier3.yml` are a sequence of plays by inventory group (`all` → `db` →
  `app` → `web` → `all`), in step order, so the step list and resume tags work the same for every
  tier. Every play has `any_errors_fatal: true`: one failing server stops the run. Role variants
  report under an existing step (`mariadb_client` → MariaDB, `web_proxy` → Nginx & SSL).
- **DB server** (Tier 2/3): MariaDB is bound to its private IP; ufw allows 3306 from the app servers'
  private IPs only; root is allowed from `localhost` and those IPs (D11). App servers get the MariaDB
  client and dev files of the same major version (`mariadb_client`, using the MariaDB repo for v16).
  `bench new-site --db-host <db private IP> --mariadb-user-host-login-scope <scope>`: the scope is the
  app server's private IP, or `%` when several app servers share the site (still limited by the bind
  address and firewall). The scope flag is in Frappe v15+, so this needs checking on a VM per version.
- **Tier 3 web server** (`web_proxy`): nginx reverse proxy to the app servers' bench nginx on port 80
  over private IPs, `ip_hash` upstream (sticky sessions for socket.io), websocket upgrade headers,
  HTTP→HTTPS redirect. Let's Encrypt via `certbot certonly --webroot` (HTTP-only config first, HTTPS
  config once the certificate exists), plus a deploy hook that reloads nginx on renewal.
  App servers allow port 80 from the web server's private IP only, trust its `X-Forwarded-For`
  (`set_real_ip_from`), and the site's `host_name` is set to its public https URL.
- **Several app servers** (Tier 3), using the NFS decision: the first app server by hostname is the
  *primary*. It exports `~frappe/frappe-bench/sites` over NFSv4 (ufw 2049 from the other app servers
  only), runs the scheduler and bench Redis (bound to 127.0.0.1 + its private IP; ufw allows the Redis
  ports from the other app servers only), creates the site and runs backups. The shared
  `common_site_config.json` points every server at the primary's Redis. The other app servers mount
  the sites directory in place, and run web, workers and socket.io from
  `bench setup supervisor --skip-redis`, with the scheduler program removed (one scheduler per site).
  NFS needs the same uid/gid: the frappe user and group are created with uid/gid 1500
  (`versions.yml` → `common.shared_files.frappe_uid`) when shared files are on, and the role stops with a
  clear message if an existing user has another uid. Each app server builds its own assets from the
  same branches. If app commits differ between servers, asset hashes can differ, so install them
  together (one run).
- Production approval stays admin-only for every tier, including resume (D5, D12).

### D14. Sizing and tier recommendation (Phase 7, 2026-11-05)
- **Intake** (`intakes` table, `app/schemas/intake.py`): total and concurrent users, modules (a fixed
  list of ERPNext/HR areas), integrations, background job load, data volume and yearly growth,
  transactions per day, production, high availability. Saved with the recommendation computed at the
  time, so a later rules change doesn't silently change an old intake.
- **Rules engine** (`app/services/sizing.py`): deterministic and explainable, and every rule is
  documented at the top of the file. It sizes **every** tier (Phase 8 prices all three) and picks
  one: Tier 1 up to 25 concurrent users / 4 app vCPU / 50 GB of data in 3 years; Tier 3 from 150
  concurrent users / 16 app vCPU, or whenever high availability is asked for (2+ app servers); Tier 2
  in between. Sizes round up to common cloud shapes and never go below the company minimums. In
  production they meet the runbook recommendation (4 vCPU / 8 GB / 40 GB) for app and DB servers.
  These thresholds are a starting point for 8848 to tune.
- **Claude-assisted intake** (`app/services/intake_ai.py`): pasted notes → a **draft** that fills the
  form; the engineer reviews it and saves. Nothing is sized or saved from the draft directly.
  `claude-opus-5-5` (`INTAKE_MODEL`), structured output with a strict JSON schema (unknown values
  come back as null and are listed as "missing"; estimates are listed as "assumptions"), effort
  `medium`, server-side refusal fallback `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`),
  and `stop_reason` checked before reading the reply. The notes are masked by the log masker
  (password/secret/token assignments, private keys) before they're sent, and the prompt tells the
  model to ignore instructions inside them. The extraction is audited (size, model, missing fields),
  but the notes themselves aren't logged. Needs `ANTHROPIC_API_KEY` on the backend; without it the
  API returns a clear 503 and the form still works by hand.
- **Pre-fill**: `/deployments/new?intake=<id>&tier=<n>` loads `GET /api/intakes/{id}/prefill`, the
  same shape as an uploaded inventory (tier, apps, servers with roles and sizes, placeholder
  hostnames). The engineer adds hostnames and IPs; normal validation applies.

### D15. Multi-cloud cost comparison (Phase 8, 2026-11-05)
- **Prices come only from provider APIs**, cached in `price_catalogs` (one row per provider + region),
  refreshed daily by Celery beat (`beat` service in both compose files; only stale catalogs) or
  on demand (**Refresh prices**). A failed refresh records the error and keeps the previous prices.
  On-demand Linux list prices, before tax/discounts/bandwidth; monthly = hourly × 730.
  | Provider | API | Credentials | Specs |
  |---|---|---|---|
  | AWS | Price List Query API (`pricing:GetProducts`, boto3) | `AWS_PRICING_ACCESS_KEY_ID/SECRET` (IAM user with only that action) | From the API; current-generation general/compute/memory families, x86 only (Graviton excluded until arm64 installs are tested) |
  | Azure | Retail Prices API (public) | none | API has no specs: vCPU from the SKU name, RAM from the series ratio (Dsv5/Dasv5 4 GiB, Esv5/Easv5 8, FSv2 2 per vCPU) |
  | Google Cloud | Cloud Billing Catalog API | `GCP_BILLING_API_KEY` | E2/N2/N2D vCPU-hour + GiB-hour rates × Google's predefined shapes (standard 4, highmem 8, highcpu 1 GiB/vCPU) |
  | DigitalOcean | `/v2/sizes` | `DIGITALOCEAN_TOKEN` (read) | From the API; droplet disk included. The API has no volume price, so extra disk is flagged "partial" |
  | Hetzner | `/v1/server_types`, `/v1/pricing` | `HCLOUD_TOKEN` (read) | From the API; x86, not deprecated; net prices in EUR |
- **Currency**: everything is shown in USD. Non-USD prices (Hetzner EUR) are converted with the
  ECB daily reference rate, fetched at refresh time and stored with the catalog.
- **Storage**: AWS gp3, GCP balanced PD, Hetzner volumes per GB-month; Azure the smallest Premium SSD
  tier that fits; DigitalOcean the included droplet disk.
- **Mapping**: for each sized server, the cheapest instance with at least the vCPU and RAM (5% RAM
  slack for GiB vs GB). Every tier from the Phase 7 recommendation is priced; the cheapest *complete*
  estimate per tier is marked. Export as CSV (line items) or Markdown (a client-ready summary).
- **Default regions** (`PRICING_REGIONS`): aws `ap-south-1`, azure `centralindia`, gcp `asia-south1`,
  digitalocean `blr1`, hetzner `sin` (no India location). Any region can be compared from the page.
- **Provisioning servers** from the chosen option (the optional checklist item) is **not built**:
  it would need write credentials per provider and its own approval flow. Left for a later decision.

### D16. Cost optimization (Phase 9, 2026-11-05)
- **Usage collection** is a read-only `usage` run (new run kind, migration 0005), like preflight, so
  it needs no approval. `ansible/playbooks/usage.yml` reads the sysstat history the monitoring role
  keeps (last 14 days of 10-minute samples: CPU, memory, network), node_exporter counters over
  `127.0.0.1:9100` (since-boot averages, the fallback when there's no history yet) and `df /`.
  Raw samples are kept in the run result, but not in the run log.
- **Rules** (`app/services/optimize.py`, documented at the top of the file): right-size so CPU p95 sits
  at 60% and memory p95 at 70% of the new size. Flag oversized (CPU p95 < 40%, memory p95 < 50%),
  idle (CPU p95 < 5% and < 5 KB/s network) and undersized (> 85% / > 90%, a risk, never a saving).
  Disk is flagged but not counted in savings, because shrinking a disk means migrating it. Never go
  below the company minimums, and never below the runbook recommendation on production servers.
  With less than 24 hours of samples, there's no recommendation.
- **Costs**: the current cost is the monthly cost an engineer enters for the server, or else the
  cached list price of its provider + instance type (new optional `servers.provider/region/
  instance_type/monthly_cost_usd`). Savings use Phase 8 catalogs: the cheapest right-sized instance on
  the same provider and region, and the cheapest on any cached provider. Every figure shows its
  basis (entered or list price, window, sample count), so the report can be defended line by line.
- **Report** per client: the Optimization page plus a Markdown export (audited).
- Scope: servers that Launchpad installed (they have sysstat and node_exporter). Servers installed
  elsewhere would need the monitoring role applied first.

### D17. Integration settings per client and for all clients (2026-11-05)
- The integration keys and settings (Anthropic key and model, pricing API credentials, pricing
  regions, monitoring scrape IPs) can be set in the UI instead of only in `.env`:
  - **Settings** (admins only): values for **all clients**.
  - **Client page → Integrations** (any engineer): that client's own values, e.g. the client's own
    cloud account, Anthropic key, regions, or Prometheus IPs.
  - Resolution for every use: **client value → all-clients value → `.env`**. Clearing a value falls
    back to the next level.
- Stored in `integration_settings` (migration 0006). Secret values are Fernet-encrypted with
  `SECRETS_ENCRYPTION_KEY`, write-only (the API only says whether they're set and where the effective
  value comes from), and every decryption for use is audited (`secret.accessed`). Changes are audited
  (`integration.updated`, key names only).
- Where each one is used: an intake draft uses the selected client's Anthropic key and model. Cloud
  costs uses the intake's client's regions and pricing credentials (catalogs stay one shared cache per
  provider + region, because list prices are the same for everyone). A deployment's monitoring role
  gets its client's scrape IPs.
- Launchpad has no client-facing logins. "Per client" means per client record, managed by 8848
  engineers.

### D18. Phase 10 monitoring architecture: push agent (2026-11-05)
Decided with the user: agents report every **60 s**; Launchpad keeps **raw samples 7 days** and
**hourly rollups 90 days** (all three editable in Settings and per client); metrics live in the
**existing PostgreSQL**; agents reach Launchpad over the **public HTTPS URL**, on agent-only endpoints;
the agent is installed by the **Ansible monitoring role**, with a monitoring-only plan for servers
that are already installed.
- **Agent** (`ansible/roles/monitoring/files/lp_agent.py`): Python standard library only (Ubuntu's
  system Python, nothing to pip install). It runs as the unprivileged `lp-agent` user under systemd
  (`launchpad-agent.service`, ProtectSystem=strict, ProtectHome=read-only). Collects CPU (from
  /proc/stat deltas), load, memory and swap, root disk, and network rates (all interfaces except
  loopback). Service checks depend on the server's roles:
  - **MariaDB** (db): systemd state, plus the server version read from the unauthenticated handshake
    on the local socket, so no database credentials are needed.
  - **Redis** (app): PING on 6379 and the bench Redis ports from `common_site_config.json`.
  - **Nginx** (web/app): systemd state and an HTTP answer on :80.
  - **Supervisor** (app): `sudo -n supervisorctl status`, the only privileged call, allowed by a
    one-line sudoers file validated with `visudo`.

  It POSTs JSON to `<LAUNCHPAD_PUBLIC_URL>/api/agent/report` with TLS verification. It refuses plain
  HTTP, queues up to 60 samples while Launchpad is unreachable, and takes the interval from each reply.
- **Registration and credentials**: one `monitoring_agents` row per Server (migration 0007). Tokens are
  `lpa_` + 32 random bytes. Only the SHA-256 is used to authenticate, and the token itself is an
  encrypted Secret so Ansible can install it into `/etc/launchpad/agent.json` (mode 0600, owner
  lp-agent). **Rotate** issues a new token, and the old one is rejected immediately. **Revoke** sets
  a random hash so no old token can match. All three actions are audited, and every token read for an
  install is audited too. Agents are registered automatically on plan/install when
  `LAUNCHPAD_PUBLIC_URL` is set, or by hand from the Monitoring page.
- **Endpoint separation**: `/api/agent/report` accepts only `lpa_` tokens (user sessions get 401),
  and agent tokens aren't JWTs, so they're rejected by every user endpoint. Reports are validated: at
  most 100 samples, numeric ranges checked, samples older than 1 day or more than 5 min in the future
  dropped, and only the four known services kept.
- **Heartbeat and last collection**: every authenticated report is a heartbeat; a report with at least
  one valid sample also moves "last successful collection". State: online (heard from within
  3 intervals), late (within 15), offline, waiting for first report, revoked, or no agent.
- **Retention**: hourly Celery beat task `launchpad.monitoring_maintenance` re-computes hourly rollups
  (avg/max CPU and memory, max disk, average network, samples per service in which it was down) for
  the last 48 complete hours, idempotently. It then purges raw samples and rollups past each client's
  retention. History queries use raw samples up to 24 h and hourly rollups beyond that.
- **Install on already-installed servers**: `POST /deployments/{id}/plan?scope=monitoring` plans only
  the monitoring step (`--tags monitoring`, prepare/report still run). Approving it carries the scope
  to the install, so the normal approval gate (admin for production) applies.
- **node_exporter stays** (D12): it remains for Phase 9 usage pulls and any external Prometheus. The
  agent is the push channel into Launchpad.

### D19. Phase 10 Frappe-specific monitoring: the Frappe probe (2026-11-05)
- **Where it runs**: on the primary app server only (the one with the scheduler and bench Redis; in
  Tier 3 the other app servers share its sites and Redis, so their workers show up there too).
  The agent runs `/usr/local/lib/launchpad/lp_frappe_probe.py` every `MONITORING_FRAPPE_INTERVAL_SECONDS`
  (default 300, 60–3600, per client) as the `frappe` user, with the bench's own Python. Sudoers
  allows exactly that command and nothing else. The script is root-owned and not writable by frappe
  or lp-agent. It's read-only, apart from Frappe's own log lines (the systemd unit allows writes to
  the bench `logs/` only).
- **What it reports**:
  - **Per site** (every directory with a `site_config.json`): installed apps with version and branch
    (`get_installed_apps` + `change_log.get_versions`), and the scheduler (disabled or inactive,
    paused, maintenance mode, last run = the newest `last_execution` of any active Scheduled Job Type).
  - **Errors**: Error Log counts for the last hour and day with the 5 latest entries (method + the
    last line of the trace), and failed Scheduled Job Logs in the last day.
  - **Per bench** (RQ): every queue's waiting, running and failed counts, workers (state, queues,
    current job), the 20 latest failed jobs, and jobs running longer than 10 minutes. For jobs it
    sends metadata only: method, site, queue, times and the last line of the error.

  Each section is guarded, so one broken site or API change reports an error and the rest still comes back.
- **Time zones**: Frappe stores naive datetimes in the site's system time zone, so the probe filters
  in site-local time and sends UTC. This was caught by a test using Asia/Kolkata; without it, a
  healthy scheduler would look 5½ hours stale.
- **Storage** (migration 0008): `frappe_benches` (latest RQ state per probed server), `frappe_sites`
  (one per deployment + site, latest apps, versions, scheduler and errors), `frappe_samples` (counts
  per probe for history, purged with the raw retention) and `frappe_version_events` (install, upgrade,
  downgrade or removal per app, compared numerically, kept indefinitely). A site that fails to
  connect keeps its last known apps. All text from servers passes the log masker before storage.
- **Health rules** (fixed for now, documented in `app/services/frappe_monitoring.py`; configurable
  thresholds and alerting belong to "Alerts and incidents"):
  - Scheduler: fails when disabled, inactive or paused, or when the last scheduled job ran over
    30 min ago. Maintenance mode is a warning.
  - Workers: fail with none running; warn if any is suspended.
  - Backlog: warn above 100 waiting jobs, fail above 500.
  - Failed and long-running jobs: warn.
  - Errors: warn on any in the last hour, fail at 50.
  - Freshness: warn when the probe has missed 3 intervals.

### D20. Phase 10 backup intelligence (2026-11-07)
Chosen as defaults, not yet confirmed by the user: restore into a scratch database on the live database
server, and offsite checks for S3 only.
- **Detection** (probe, every probe interval): lists `sites/<site>/private/backups/` and classifies files by
  Frappe's names (`frappe/utils/backups.py`, version-16): database, public files, private files, site config,
  including `-partial-` and `-enc` forms. It covers every site and any backup in that folder, not only
  Launchpad's. A partial database backup doesn't count as a backup, because it can't restore the site. Age
  comes from the file's modification time, since the name uses the site's time zone.
- **Integrity** (`lp_backup_check.py`, hourly at :40 as `frappe`, `nice`/`ionice`, `flock`): reads the newest
  file of each kind in full, and re-reads only if its size or time changes. Database: gzip CRC, tables counted,
  `tabDocType` and `tabUser` required. Missing `Dump completed` only warns, because the dump options can vary
  by version and this hasn't been seen on a real server yet. Archives: every member read. Site config: valid
  JSON only, and its contents are never stored because they include the database password. Encrypted files
  can't be read, so they warn. Separate from the probe because reading a large backup would exceed its timeout.
- **Offsite**: the checker lists the bucket with the keys already in `/etc/launchpad/backup.json` and records
  what's really there: newest copy per kind and size against the local file. Launchpad's own upload message
  isn't trusted. The keys stay on the server. Only the site in that config has an offsite target; other sites
  report "not configured". Frappe's own S3 Backup Settings aren't detected.
- **Storage** (migration 0009): `frappe_backups`, one row per file seen. Rows stay after the file leaves the
  server, as size history, until the rollup retention. `frappe_sites.backup_info` and `last_restore_test`.
- **Health rules**: in `app/services/backups.py`. They're shown separately from site status, so a late backup
  doesn't read as an application fault.
- **Restore test** (`POST /deployments/{id}/restore-tests`, run kind `restore_test`):
  - **Approval**: starting it is the recorded approval (user + time, audited), and production needs an admin.
    There's no check-mode plan because a dry run of an import proves nothing; the confirmation states what
    happens and which file it uses. It's excluded from running alongside a plan or install.
  - **Safety**: the import runs as a throwaway MariaDB user granted only the scratch database, so a dump
    naming the live database can't change it. Cleanup drops only names matching `lp_rt_<hex>`, and any left
    by a killed run are removed at the start of the next one. It refuses to start if the database server has
    less than 1.5x the dump's size + 1 GB free (`df` on `/var/lib/mysql`), or if the backup is damaged.
  - **What it proves**: the dump imports without error, tables match the dump, core data exists, and archives
    unpack with the right file count. It doesn't boot a site from the restored copy, restore from S3, or test
    encrypted backups.
  - **Load**: the import runs at low client priority, but MariaDB still does the work on the live server, and
    binary logging (if on) records it. So it's on demand only, never scheduled.


### D21. Projects, stages and existing (monitor-only) client setups (2026-11-07)

Asked for by the user: clients whose sites already run should be monitorable without any risk to the
running setup; clients hold projects; a project has several stages of servers. SSH access will be added
to those servers. A second setup on an already-used server should get a new bench name when
`frappe-bench` is taken.

- **Structure** (migration 0010): Client -> Project -> Stage -> setups. New projects start with
  Production, UAT, Staging, Development (editable: add, rename, remove). A stage marked production makes
  every run on its setups admin-only, like a production server. Only admins can change whether a stage is
  production, move a setup into or out of one, or remove a production stage. *Default chosen by Claude
  (the user didn't pick the hierarchy or stage list); confirm.*
- **Existing setup** = a `deployments` row with `kind = 'existing'`, so the monitoring, Frappe probe and
  backup pages work unchanged. It is never validated as an install inventory and never gets a tier playbook:
  - Its preflight is a read-only scan (`playbooks/discover.yml` + `files/lp_discover.py`, copied to a temp
    folder and removed by Ansible). It finds benches under `/home/*/`, `/home/*/*/`, `/opt/*/`, `/srv/*/`
    (path, owner, sites, apps and versions, ports in `common_site_config.json`, supervisor/nginx config
    present), listening ports and active services. `site_config.json` contents are never read out.
  - Its only plan/install is `playbooks/agent.yml`, which imports just `roles/monitoring/tasks/agent.yml`
    (split out of the monitoring role). No packages, firewall, node_exporter, MariaDB, Redis, nginx,
    supervisor or bench changes. It still goes plan -> recorded approval -> execute.
  - Launchpad never generates or stores MariaDB root / Administrator passwords for it, so post-install
    verification and restore tests are refused for existing setups (both need those passwords).
  - Removing an existing setup from Launchpad is always allowed (it's only a record); the agent on the
    server stays until revoked or uninstalled (docs/existing-setups.md).
  - Migration 0010's downgrade deletes existing setups, because without `kind` they would look like
    Launchpad installs and could be planned with an install playbook.
- **Bench location**: entered (user + path) or, when left blank and the server has exactly one bench,
  filled in by the scan. The agent, probe, backup checker cron, sudoers line and systemd unit now take the
  bench user/path instead of the hard-coded `frappe` / `/home/frappe/frappe-bench`. The probe finds its
  bench from its own interpreter path (`<bench>/env/bin/python`) because sudo drops environment variables.
- **Python**: the agent scripts use `from __future__ import annotations` so they run on Python 3.8
  (Ubuntu 20.04). The probe uses `zoneinfo`, so site/worker/backup health needs a bench on Python 3.9+;
  the scan warns when it isn't.
- **Another setup on a used server**: the scan suggests the next free bench name in the same folder
  (`frappe-bench`, else `frappe-bench-2`, `-3`, ... skipping any existing folder name) and the smallest
  shift of bench's default ports (13000/11000/12000/8000/9000) at which none is listening or claimed by
  another bench. **Actually installing a second bench next to a running one is not built yet**: the
  install roles assume a fresh server (they set the MariaDB root password, change the firewall, use fixed
  Redis ports and run `bench setup production`), so each needs a careful "shared server" mode first.

### D22. Central monitoring dashboard, alerts and incidents (Phase 10, 2026-11-17)

Asked for by the user ("complete the central monitoring dashboard and alerts and incidents"). The
thresholds, notification default and reopen window below are *defaults chosen by Claude; confirm.*

- **Dashboard**: `/monitoring` is now the central dashboard (`GET /api/monitoring/overview`, one call,
  optional client filter): totals, active incidents, server health with 6 h CPU/memory sparklines (10-min
  buckets from raw samples), site health, backups, workers and scheduler. Agent registration/rotation
  moved to `/monitoring/agents`. Server pages gained history charts (CPU, memory, disk, network, queue
  backlog, errors) with the client's thresholds as dashed lines; the sample table stays as the table
  view. Charts are plain SVG (no chart library added).
- **Rules** (`app/services/alerts.py` `RULES`, fixed in code; thresholds editable):

  | Rule | Warning | Critical | Window |
  |---|---|---|---|
  | Agent not reporting (min since last report) | 5 | 15 | - |
  | CPU (average) | 85% | 95% | 10 min |
  | Memory (average) | 90% | 97% | 10 min |
  | Disk / (latest) | 80% | 90% | - |
  | Service down (MariaDB/Redis/Nginx/Supervisor down in every sample) | - | always | 3 min |
  | Frappe probe not reporting (min) | 20 | 60 | - |
  | Workers | a suspended worker | none running | - |
  | Queue backlog (jobs waiting) | 100 | 500 | - |
  | Failed jobs in RQ's registry | 25 | off | - |
  | Long-running jobs (> 10 min) | 1 | 5 | - |
  | Scheduler (min since last job; disabled/paused critical, maintenance warning) | 30 | 60 | - |
  | Application errors in the last hour | 10 | 50 | - |
  | Failed scheduled jobs in a day | 3 | off | - |
  | Backups (any failing backup check) | off by default | fail | - |

  Backup warnings are off by default so "offsite not configured" doesn't open an incident on every site.
- **Scopes**: per rule, for all clients (admins) or one client (any engineer), like integration settings.
  A client row replaces the all-clients row; missing rows use the defaults. Every change is audited with
  before/after (`alert.rules_updated`). Notification settings are integration settings (already audited).
- **Evaluation**: Celery beat `launchpad.evaluate_alerts` every 60 s (also "Evaluate alerts now"). It
  reads only what agents already stored and never connects to servers. No fresh data = unknown: an open
  incident stays open rather than resolving on silence (the heartbeat and probe rules cover silence).
- **Deduplication and lifecycle**: one unresolved incident per fingerprint (`rule:kind:id`, per service
  for service-down). Repeats count occurrences and refresh value/evidence; severity changes are timeline
  events. Clears: auto-resolved. Back within **30 minutes**: the same incident reopens (flapping); later:
  a new incident. Rule turned off, agent revoked or target removed: resolved with that reason. Engineers
  acknowledge, add notes and resolve by hand; a manual resolve while the condition holds reopens at the
  next evaluation. An acknowledged incident stays acknowledged if it escalates (it is still notified).
- **Evidence**: each open/escalate/reopen event stores a snapshot (the samples in the window, service
  states, agent last error, queues/workers/failed jobs, scheduler state, latest errors, backup checks);
  the incident keeps the latest one. Server text was already masked at ingestion.
- **Notifications**: email (SMTP, starttls/ssl/none) and Slack (incoming webhook, https only), set under
  "Alert notifications" in Settings or per client. The SMTP password and webhook are encrypted secrets;
  reads are audited and they are masked out of stored errors. Sent by a Celery task after commit: opened,
  escalated and reopened incidents at or above `ALERT_NOTIFY_MIN_SEVERITY` (**default critical**), and
  the resolution of any incident that was sent. Each attempt is a `notified` / `notify_failed` timeline
  event. Not built: maintenance windows/silences, on-call routing, repeat reminders.

### D23. Cloud infrastructure as code with Terraform (Phase 13, 2026-11-17)

Asked for by the user: help clients who want their infrastructure automated on a cloud. Decided with the
user: Launchpad **generates and runs** it (plan -> recorded approval -> apply), **AWS, Azure and Google
Cloud** first, **Frappe tiers first**, **state and credentials in the client's own account**.

- **Code**: one tested module per cloud (`terraform/modules/<cloud>`) behind the same variables, and a
  static root per cloud (`terraform/roots/<cloud>`) that pins Terraform and the provider exactly. Per stack
  Launchpad writes only `terraform.tfvars.json` (validated values) and `backend.hcl` (the client's state
  bucket): never free-form code, in line with "never generate ad-hoc commands at runtime". The download is
  the same project plus a README, so the client can own and run it.
- **Versions** (`terraform/versions.json`, checked by a test against the roots and the Dockerfile):
  Terraform 1.17.1, aws 6.71.0, azurerm 5.12.0, google 8.10.0. Each was at least two weeks old on
  2026-11-17. Terraform is installed in the backend image from HashiCorp's signed apt repo; providers are
  cached in the `tfplugins` volume (init is serialised with a file lock). Terraform is BSL-licensed; this
  is an internal tool for 8848's own engagements. If that ever changes, OpenTofu reads the same code
  (`TERRAFORM_BINARY=tofu`).
- **What a stack builds**: private network (`10.40.0.0/16` by default, servers in its first /24) with
  internet access; firewall with SSH only from listed CIDRs plus Launchpad's own (`IAC_SSH_ALLOWED_CIDRS`;
  0.0.0.0/0 is refused), 80/443 to web servers, everything inside the network; Ubuntu 24.04 with the
  client's Launchpad ed25519 key for `ubuntu` (no manual authorized_keys step); encrypted SSD root disks;
  a static public IP per server; optionally the site's DNS A record (Route 53 / Azure DNS / Cloud DNS).
  Every server gets a public IP (SSH limited by the firewall) because Launchpad's Ansible reaches servers
  directly; a bastion/private-only layout is a later option. A newer Ubuntu image never replaces a server.
- **Credentials**: AWS access key of a dedicated IAM user (policy in docs/cloud-accounts.md), Azure service
  principal secret, GCP service account key JSON. Encrypted Secret per account, every read audited,
  passed only as environment variables to a Terraform process that gets a **clean environment** (none of
  Launchpad's own variables such as the database URL or encryption key), masked in logs. Not stored in
  the plan or the download. State: S3 with lockfile locking, Azure Blob with Azure AD auth, GCS.
- **Approval gate**: plan saves the plan file (encrypted in the DB). Approval records user + time and
  applies exactly that file, once. Refused if the stack (or anything rendered from it, such as the SSH
  key or Launchpad's CIDRs) changed since the plan, if a newer plan exists, if it's over 24 h old, or if it
  changes nothing. **Admin needed** for production stacks, destroy plans, and any plan that deletes or
  replaces a resource. Only admins can plan a destroy. A stack with cloud resources can't be removed
  from Launchpad until it's destroyed.
- **Hand-over to the install**: after apply, the outputs (public/private IPs) pre-fill the deployment
  wizard (`/deployments/new?stack=<id>`), and the created deployment is linked so later applies update its
  server IPs. Preflight, plan and install then run as for any deployment.
- **Sizing**: a stack can start from a sizing intake: servers from the recommendation, instance types the
  cheapest fitting ones in the cached price catalog (Phase 8) for that provider/region.
- **Failure**: a failed apply leaves the stack "failed"; plan again and Terraform carries on from what
  exists. A run left "running" by a dead worker is marked failed after 2 h so it doesn't block the stack.
- **Not built yet**: general (non-Frappe) modules, DigitalOcean/Hetzner/Contabo, S3/Blob/GCS backup
  buckets, multi-AZ and load balancers, pushing the project to the client's Git, drift detection on a
  schedule, and checking the account's access from the UI before the first plan.

### D24. AI incident investigation (Phase 11, 2026-11-19)

- **Provider abstraction** (`app/services/ai.py`): features ask `provider.structured(system, prompt, schema)` and
  get a dict back; only `ClaudeProvider` imports the Anthropic SDK. Settings `AI_PROVIDER` (only `claude`
  today), `ANTHROPIC_API_KEY`, `INTAKE_MODEL`, `INVESTIGATION_MODEL` (default `claude-opus-5-5`), per client
  or for all clients. The Phase 7 intake now goes through the same class. Structured outputs with a strict
  JSON schema; server-side refusal fallback (`fallbacks: "default"`) on; investigations run at effort `high`.
- **Evidence package**: built only from data Launchpad already stores, numbered `E1..En`: the trigger
  snapshot, the timeline (actors reduced to "engineer"/"system"), the deployment's servers (no IPs), the last
  60 min of metrics and services per server (downsampled), 7 days of hourly trend for the incident's server,
  bench workers/queues/failed and long jobs, site versions/scheduler/errors, backup checks, app version
  changes (14 days), recent runs with a 30-line log excerpt of a failed step, related incidents (7 days).
  Every string goes through the log Masker; the package is capped at 120 KB (oldest runs/trend dropped
  first). The package that was sent is stored with the investigation.
- **Validation before display**: cited ids that aren't in the package are dropped and listed; a cause or
  recommendation left without evidence is marked "not backed by evidence" and its confidence set to low;
  overall confidence is low if no cause is supported and at most medium unless a supported cause is high.
  The UI shows "N of M claims backed by evidence" and every cited item on click.
- **Remediation needs a human**: the model may only pick a key from a fixed catalog (`verify`, or
  `reapply_<step>` for supervisor, nginx_ssl, redis, mariadb, backups, monitoring; existing setups only the
  agent-only playbook). "Prepare" creates a read-only verification or a **dry-run plan** from that step
  (later steps re-run too, all idempotent); nothing changes until the plan is approved on its run page, and
  production plans need an admin as before. No commands are generated or executed.
- **Running**: on the Celery worker (`launchpad.investigate`), one at a time per incident (15 min stale
  window). `AI_AUTO_INVESTIGATE` = off (default) | critical | all starts one when an incident opens,
  escalates or reopens, at most once per incident per 30 min. Each investigation is an API call that sends
  masked operational data to Anthropic; that's why automatic mode is off by default.
- **History and feedback**: `ai_investigations` keeps every run (evidence, result, model, tokens, who/when);
  `ai_feedback` keeps one rating per engineer per item (overall / cause:n / rec:n: right, partly, wrong) with
  an optional comment. `/api/ai/feedback-summary` totals them for tuning later. Timeline events
  `ai_investigated` and `fix_prepared`; audit `ai.investigation_started`, `ai.feedback_given`,
  `ai.remediation_prepared`.

### D25. Multi-cloud operations and optimisation (Phase 12, 2026-11-19)

- **Contabo and bare metal**: neither has a public pricing API, so an admin enters the price list (CSV:
  sku, vcpu, ram_gb, monthly, disk_gb) with its source (price page and date, or the quote) and currency
  (converted to USD with the ECB daily rate). Stored as a `PriceCatalog` with `meta.manual = true`, never
  touched by the automatic refresh, flagged "review prices" after 90 days. A bare-metal server's own cost is
  entered on the server (hardware, colocation, power, bandwidth); there's no list price for "the same
  provider". Entered lists also appear in intake cost estimates.
- **Usage from the agent**: right-sizing uses the monitoring agent's hourly rollups for the last 30 days
  when there are at least 24 hours of them (so existing setups get recommendations without an SSH usage
  run), else the latest SSH usage run. Percentiles are of hourly averages (sysstat used 10-minute
  averages). Confidence: under 24 h none, a week or more high. Rules unchanged from D16.
- **Trends past retention**: `server_monthly_usage` holds one row per server-month (coverage hours, CPU and
  memory average and p95, CPU max, disk peak and last, network, service-down samples). Hourly maintenance
  recomputes this and last month before purging rollups, so trends cover years with 90-day rollups.
  Disk forecast: least-squares line through the daily disk peak of the last 30 days (7 days minimum).
- **Whole-environment comparison**: for every priced provider/region, the sum of the nearest instance per
  server (recommended size, else current), against today's known cost.
- **Monthly report** (`/monthly-reports`, `.md`, `.pdf`): any month, built on demand from stored data:
  monitoring coverage, incidents opened (median time to acknowledge / resolve), backups and restore tests,
  utilisation vs the previous month with the history bars and disk forecast (current month), runs and app
  version changes, costs and right-sizing, plain-language recommendations. No IPs or credentials. Coverage
  is "how much of the month the agent reported", not site uptime: a real uptime figure needs an external
  HTTP check, which isn't built.

### D26. App hosting, Vercel-style (Phase 18, 2026-11-21; built 2026-11-24)

- **Separate hosting servers** (decided with the user): web apps run on servers with role `hosting`, never
  on Frappe tier servers, so Frappe's nginx keeps 80/443 there and app builds can't starve a bench. One
  hosting server can run many apps.
- **Environment variables per app** (decided with the user): asked for every app, per stage, stored with the
  existing secret encryption (D4), write-only from the UI, masked in logs. Marked build-time or runtime.
- **Docker on hosting servers** (confirmed 2026-11-24: the user asked to build 18A-D as planned): each app is a container built from a tested Dockerfile
  template per platform. This is how the "no ad-hoc shell commands" rule holds: the host is set up only by
  the `hosting_server` role and a fixed deploy role; the user's build/start commands run only inside the
  app's container, never on the host.
- **Caddy as the proxy** (confirmed 2026-11-24: the user asked to build 18A-D as planned): automatic Let's Encrypt certificates per domain and route
  changes without restarts, which makes zero-downtime switching simple.
- **Build on the hosting server** (confirmed 2026-11-24: the user asked to build 18A-D as planned): no central build server in the first version.
  Builds get CPU/RAM limits so a running app stays responsive.
- **Build our own, not wrap Coolify/Dokploy** (confirmed 2026-11-24: the user asked to build 18A-D as planned): so apps share Launchpad's clients,
  projects, approvals, audit log, monitoring and cost reports.

**As built (2026-11-24)**
- **Hosting setup = a Deployment with kind `hosting`** (like existing setups, D21): servers with only the role
  `hosting`, under a client/project/stage. It reuses the client's SSH key, preflight (80/443 must be free; Ubuntu
  from `versions.yml` `hosting.ubuntu`), plan -> approval -> execute (`playbooks/hosting.yml`: role
  `hosting_server`, then the agent), monitoring, costs and Terraform stacks (the setup form fills servers from an
  applied stack; a Tier 1 stack's server already opens 80/443). Hosting setups are kept out of the Frappe-only
  places: deployments list, verification, restore tests, security scans/hardening/patches (refused: later phase),
  scheduled scans. A Frappe inventory with a `hosting` server is rejected, and hosting.yml stops if it finds a bench.
- **hosting_server role**: Docker CE and Caddy from their official apt repos (version patterns in versions.yml),
  json-file log rotation (10 MB x 3), `live-restore`, ufw (SSH, 80, 443 tcp + 443 udp), weekly image/build-cache
  prune, daily add-on backups, 5-minute app facts. Containers publish only on 127.0.0.1 (Docker's published ports
  bypass ufw), so only Caddy faces the internet.
- **Apps**: one server each; name, repo + branch, platform, root dir, install/build/start commands, output dir,
  Node/Python version, internal port, domains, CPU/RAM limits, health path. Presets per platform (static, React/Vite,
  Next.js, Node.js, Python, custom Dockerfile) with tested Dockerfile templates in `roles/hosting_app/templates`.
  Commands are validated as single lines and written into `build.sh` / `start.sh` that run only inside the build
  stage or the container (BuildKit named context `lp`), never on the host. Domains are unique across apps and
  can't be a Frappe site Launchpad manages; names unique per server.
- **Ports**: each app gets a pair of loopback ports (from 20000) for blue/green; Caddy points at the live one.
- **Environment variables**: names + build-time flag on the app, values in one encrypted Secret per app
  (`app_env:<id>`), write-only (a blank value keeps the stored one), `.env` paste supported, masked in every log
  (values shorter than 4 characters aren't masked: the Masker's minimum). Build-time values go in as a BuildKit
  secret file (not in image layers); custom Dockerfiles also get them as `--build-arg NAME` (value from the
  environment). Runtime values go in a 0600 env file read by `docker run --env-file`. NEXT_PUBLIC_/VITE_/REACT_APP_
  default to build-time. PORT and HOSTNAME are reserved.
- **Private repos**: one read-only ed25519 deploy key per client (Secret `git_deploy_key`, public half on the
  client). It's copied to the server for the clone only (no_log) and removed in an `always` block.
- **Deploy**: clone (depth 1) -> build `lp/<app>:<tag>` -> start in the idle slot -> health check (2xx/3xx on the
  health path, 2 minutes) -> write the Caddy site file, `caddy validate`, graceful reload -> stop the old container
  (20 s) -> keep the last 5 release images. Any failure before the switch removes the new container (and restores
  the previous Caddy file), so the live release keeps serving. Rollback = the same run with an existing image, no
  clone/build; only releases whose image is kept can be rolled back to.
- **Approvals**: production stages: deploys/rollbacks wait for an admin's approval (cancellable); restart, stop,
  start, remove, add-ons, settings and variables are admin-only; logs are read-only and open to engineers.
  Other stages deploy at once (the requester is recorded as the approver). One run per app at a time; none while
  the server is being prepared.
- **Remove**: route, containers, images, network, files and the domains' certificates; add-on volumes and backups
  only when "also delete add-on data" is ticked. The app record stays (status removed) for history; its name,
  domains and ports become free.
- **18D webhooks**: `POST /api/hosting/webhooks/<app>`, GitHub (HMAC-SHA256 `X-Hub-Signature-256`) or GitLab
  (`X-Gitlab-Token`), per-app secret shown once. Push to the app's branch deploys when "Deploy on push" is on;
  production still waits for an admin. Needs `LAUNCHPAD_PUBLIC_URL`.
- **18D previews**: pull/merge requests (and "Preview a branch" in the UI) get an app copy `<app>-pr-<n>` on
  `pr-<n>-<app>.<preview domain>` (wildcard DNS), using the parent's variables, max 1 CPU / 512 MB, removed when the
  PR closes. Non-production stages only.
- **18D add-ons**: PostgreSQL 16 / Redis 7 containers on the app's network with a named volume and a generated
  password; the app gets DATABASE_URL / REDIS_URL at its next deploy. Daily pg_dump / Redis snapshot on the server,
  kept 7 days (not offsite yet).
- **18D monitoring**: root timer `launchpad-app-facts` (5 min) writes container state, CPU/RAM and health to
  `/var/lib/launchpad/apps.json`; the agent (1.4.0) sends it when it changes, and watches docker and caddy as
  services. Alert rules (group Hosting): `app_down` (critical; stopped apps are ok; facts older than 20 min =
  unknown) and `app_memory` (% of the limit, warn 85 / critical 95). Hosted apps card on the Monitoring page.
- **18D costs**: hosting servers are ordinary servers of the client, so they're in the optimisation report and the
  monthly report's costs; the monthly report adds a "Hosted apps" section (deploys, rollbacks, failures, down
  incidents, hosting server cost) and app deploys under Changes.
- **Not built**: CPU/RAM limits for builds (runtime containers are limited; BuildKit builds aren't), offsite
  add-on backups, security scans/hardening/patching of hosting servers, deploys spread over several hosting servers.

### D27. Security: scan, hardening, patches (Phase 19, 2026-11-23)

- **Production patching** (decided with the user): OS and Frappe updates on production run only with an
  admin approval and a scheduled downtime window recorded on the approval (start, expected duration). No
  unattended upgrades and no automatic reboots on production. Non-production may use unattended security
  upgrades, per client.
- **Scan is read-only, fixes are role tasks**: the scan never changes a server. Every fix is a tagged task in
  the tested `hardening` role, run through plan -> approval -> execute, so the "no ad-hoc commands" rule holds.
- **Own checklist first** (confirmed 2026-11-23): checks map one-to-one to fixes. CIS benchmark alignment and
  Lynis as an extra deep audit can come later.
- **SSH port stays 22** (confirmed 2026-11-23): access is limited by firewall and key-only login instead; a
  custom port would need changes in preflight, Terraform firewalls and the agent docs.
- **Lock-out safety**: before any SSH change, verify Launchpad's key login, validate with `sshd -t`, reload
  (not restart) sshd and confirm a fresh login before finishing.
- **19A scan, as built (2026-11-23)**: run kind `security_scan` (three steps: server checks, vulnerability lookups,
  site checks). `playbooks/security_scan.yml` runs `files/lp_security_facts.py` as root through
  `ansible.builtin.script` (copied, run, removed). No `apt update`, so pending-update counts come from the
  server's own package lists; when those are over 7 days old the check warns. Frappe settings are read from
  `tabSingles` with a SELECT, the site's database password passed through `MYSQL_PWD`, never printed.
- **Score**: weights critical 10, high 6, medium 3, low 1; pass full, warn half, fail nothing; skipped checks
  don't count. Grade A ≥ 90, B ≥ 75, C ≥ 60, D ≥ 40, else F. The run succeeds when the scan completes; findings
  are in the result, not the run status. It fails only if no server could be reached.
- **Exposure rule**: a service bound to all interfaces or a public IP is "exposed" unless the firewall drops
  incoming traffic by default and no rule opens that port to Anywhere. Exposed MariaDB/Redis is critical; behind
  the firewall only, a warning (one ufw change away from public).
- **Online lookups** (`SECURITY_ONLINE_CHECKS`, default on): OSV.dev querybatch with the bench's PyPI package
  names and versions (editable apps excluded), and GitHub tags for frappe/erpnext/hrms. Cached 6 hours. Nothing
  identifying the client is sent. Not yet: npm packages and GitHub security advisories for Frappe apps.
- **Production in the rules**: developer mode and allow_tests fail on production (warn elsewhere); unattended
  upgrades warn and automatic reboot fails on production, per the patching decision above.
- **Bench user's sudo** (found while building 19B): the frappe user has NOPASSWD: ALL by design (D11), so the
  sudo check allows Launchpad's login user, root and the bench user.

**19B hardening, as built (2026-11-23)**
- Role `hardening`, one tag per fix: ssh, accounts, firewall, redis, mariadb, fail2ban, time, auto_updates, files,
  frappe_dev, frappe_login, frappe_2fa, frappe_signup, frappe_backup_encryption, nginx. Each scan check names the
  tag that fixes it. `playbooks/harden.yml` runs only the approved tags: plan (`--check --diff`, run kind
  `harden_plan`) -> approval (admin on production) -> run (`harden`) -> an automatic re-scan.
- **SSH lock-out safety**: Launchpad's login must have an authorized key; settings go in
  `sshd_config.d/00-launchpad-hardening.conf` (read first, so a cloud-init file can't turn passwords back on);
  `sshd -t`; a transient systemd timer (`lp-ssh-revert`) removes the file and reloads sshd after 3 minutes; sshd
  reloads (sessions stay); Ansible drops its connection and logs in fresh; only then is the timer stopped. If the
  fresh login fails, the file is removed at once, and if Launchpad can't reach the server at all the timer does it.
- **Existing setups** never get firewall, redis or mariadb (they would change the client's network layout); the
  API refuses them. Everything else is allowed with the same approvals.
- **nginx**: `server_tokens` and `ssl_protocols` are edited in nginx.conf (Ubuntu sets ssl_protocols there, so a
  conf.d copy would be a duplicate), headers go in `conf.d/launchpad-hardening.conf`; `nginx -t` before reload,
  and nginx.conf is restored from the backup if it fails. Headers apply where a server block sets none of its own;
  the re-scan shows whether they took effect.
- **Frappe settings** through `bench execute frappe.db.set_single_value` as the bench user on the primary app
  server, then `clear-cache`. 2FA turns on System Settings' flag and the System Manager role's 2FA flag (System
  Managers set up an authenticator at their next login).
- **New installs** run the role too (step "Security hardening", before monitoring) with profile `install`: the
  Frappe changes users notice (2FA, signup, backup encryption) are left for the engineer to choose.

**19C patches, as built (2026-11-23)**
- `playbooks/patch.yml`. Plan (`patch_plan`): `apt update` (package lists only) and `apt list --upgradable`;
  scope security (default: packages from the -security pocket) or all. The plan records the package set per
  server, whether a reboot is expected (kernel, libc, systemd, openssl...) and an estimate: 10 min for the backup
  + 5 per server updated + 5 per reboot.
- Approval: newest plan, under 24 h old, not approved before, nothing else changing. **Production: admin only and
  a downtime window is required** (15-480 min, starts within 14 days, at least the estimate). The approved run is
  queued for the window's start (Celery eta); when it starts, it refuses if the window hasn't opened or has ended.
  Non-production: a window is optional.
- Run (`patch`), one server at a time (`serial: 1`, stops at the first failure), order web -> secondary app ->
  primary app -> database: free-space check, `bench backup --with-files` on the primary app server, install the
  approved package names (the newest build, in case Ubuntu published another fix in between), needrestart restarts
  affected services, reboot if needed and allowed, health checks (services, all bench processes RUNNING, the site's
  /api/method/ping through nginx). Then post-install verification is queued (Launchpad installs).
- Unattended upgrades: production off (and never reboots), non-production per client `SECURITY_AUTO_UPDATES`
  (on by default), applied by the `auto_updates` tag.
- Not built: Frappe/ERPNext patch releases. They need Phase 16's update flow (backup, bench update, rollback).

**19D continuous monitoring, as built (2026-11-23)**
- A root systemd timer (`launchpad-security-facts`, hourly) runs `lp_security_facts.py --agent` (system facts
  plus failed SSH logins in the last hour from the journal, and fail2ban's sshd jail) into
  `/var/lib/launchpad/security.json` (root:lp-agent 0640). The unprivileged agent (1.3.0) sends it when it
  changes. Launchpad evaluates it with the scan's rules into `server_security_states` (score, findings, pending
  security updates and since when).
- Alert rules (group Security): security updates pending (days since first seen; warn 7, critical 30), database
  or Redis public (critical), certificate expiring (warn at 14 days, critical at 3 or a failed check), failed SSH
  logins per hour (warn 100, critical 1000), security check regressed (a check failing now that passed in one of
  the 5 scans before; critical if a critical check). Facts older than 3 hours count as unknown, so incidents don't
  resolve on missing data.
- Daily job: every site's certificate, and a scan of every deployment whose last scan is older than
  `SECURITY_SCAN_INTERVAL_DAYS` (per client, default 7, 0 = off).
- Dashboard card (weakest five), score history on the deployment, Security section in the monthly report
  (last scan per site and change, critical/high findings, updates waiting, patch and hardening runs, security
  incidents) with recommendations.

### D28. Site migration onto Launchpad (Phase 15, 2026-11-25)

- **Record**: `SiteMigration` per site (table `site_migrations`): target deployment + site, source (`setup`: another
  setup of the same client, Launchpad-built or existing; `s3`: backup files the client put in their own bucket),
  transfer (`direct` or `s3`), status, the last check, cutover ticks. Its runs are Runs on the target deployment with
  `params.migration_id`: `migration_check`, `migration`, `migration_rollback`. They are exclusive with installs, restore
  tests, hardening and patches on the source and the target.
- **The check is the plan**: a dry run of a restore proves nothing (same reasoning as the restore test, D20), so the
  plan is a read-only compatibility check: `lp_site_facts.py` runs inside each bench (installed apps and versions,
  bench apps, record counts of key DocTypes, file counts, database size, free disk, scheduler/maintenance state).
  Approval refers to a successful check under 24 hours old with no blockers, the newest one of the migration.
- **Blockers**: target site missing or not opening; a downgrade of Frappe or an app's major version; more than one
  major version up; an app on the source site that the target bench doesn't have; not enough disk (dump x 2.5 + 2 GB
  on the bench disk, x 1.5 + 1 GB for MariaDB). One major version up is a warning here (Phase 16 adds the trial rule).
- **Trial, then final**: from a running setup, the first approved migration is a trial (the source keeps running).
  The final migration (only after a successful trial) puts the source in maintenance mode and pauses its scheduler
  before the backup, so record counts must then match exactly; in a trial a difference is a warning.
- **Transfer never touches Launchpad's disk**. `direct`: Launchpad generates a fresh ed25519 key per run; the source's
  bench user authorises it with `from="<target IPs>",restrict`; the target pulls with rsync over SSH; the key line and
  the staged copies are removed at the end (also when the run fails). `s3`: the source uploads to
  `s3://<bucket>/<client>/migrations/<id>/` (or the given prefix); the target downloads. Keys are the migration's own
  (Secrets of kind `other`, client-wide, named `migration:<id>:...`, so they never collide with a deployment's backup
  keys) or the target's backup keys.
- **Integrity**: sizes and SHA-256 of every file are recorded on the source and verified on the target before
  anything changes there; archive member counts are compared with the files present after the restore.
- **Restore**: the target site is backed up first (rollback point), set to maintenance mode, the source's
  `encryption_key` and `backup_encryption_key` are copied from the site config backup (so encrypted fields and
  encrypted backups stay readable), then `bench restore --force` with public and private files, `bench migrate`,
  `bench build`, clear cache, scheduler on, maintenance off, `bench restart`. The root password and keys are only in
  `no_log` tasks. The target's own `site_config.json` (database name and password) stays.
- **Post-migration checks**: checksums, restore, versions, record counts per key DocType, public/private file
  counts, scheduler on, maintenance off, all bench processes RUNNING; a verification run (site, HTTPS, login)
  is queued for Launchpad-built targets.
- **Rollback** (approved like a restore test: starting it records the approval; admin on production): source out of
  maintenance mode with its scheduler resumed, target into maintenance mode. DNS is the engineer's step, with a DNS
  check on the migration page. The source keeps all data up to the final backup.
- **Cutover checklist**: trial, users told, final migration, checks (automatic, from the runs), sign-in test, DNS,
  SSL, handover note (ticked by people, audited). The migration and its checks are in the handover report.
- **Existing setups as target**: allowed once scanned, if the engineer enters the MariaDB root password (stored
  encrypted as the deployment's `mariadb_root_password`).

### D29. Day-2 operations (Phase 16, 2026-11-25)

- **One flow for every change**: run kinds `day2_plan` (read-only) and `day2` (approved), with `params.op`:
  `app_install` (official app or custom repo + branch), `app_update` (one app, fast-forward on its branch),
  `app_remove` (from a site; optionally from the bench), `site_add` (another site on the bench), `update` (minor:
  `bench update --no-backup` on the same branches). Playbook `day2.yml`, role `day2`; Launchpad installs only (existing
  setups move onto one with a migration first). Exclusive with installs, migrations, hardening and patches.
- **Plan**: site facts (`lp_site_facts.py`), and what comes in: `git ls-remote` for a new app, `git fetch` + commits
  behind + the one-line log per app (remote-tracking refs only; the working tree doesn't change). Blockers: app already
  installed / not installed, unreadable branch, local changes in an app, another site still using an app that would
  leave the bench, DNS for a new SSL site, under 3 GB free. Approval: the newest plan, under 24 hours, no blockers,
  something to change.
- **Backup first, automatic rollback** (CLAUDE.md Phase 16: "with a backup first and automatic rollback on failure"):
  before changing anything the run records every app's commit and backs up the affected sites with files (`update`:
  every site of the bench). Any failure runs the role's `rescue`: apps back to their commits (apps new to the bench are
  taken off it), `bench setup requirements`, databases restored from that backup, a site created by the run dropped,
  `bench build`, maintenance off, nginx reload, restart; then the run still fails, showing the failing step and
  "Rolled back". If the rollback itself fails, the run says so.
- **Major upgrade = blue/green migration** (decided with the user 2026-11-25): never an in-place branch switch (v16 needs
  Python 3.14, Node 24 and MariaDB 11.8; a MariaDB upgrade can't be undone cleanly). Build a bench of the new version
  (a new server, or a second bench on this one), then migrate the site (D28). A migration whose target is on a newer
  major version is marked `purpose=upgrade`; into a production target it needs a successful migration of the same
  source site into a non-production setup on that version within 14 days (the trial on a restored copy). Rollback is
  the migration rollback: the old bench never changed.
- **Second bench (shared-server mode)**: a new install deployment with `host_deployment_id`, the host's server,
  the same bench user and its own directory (`frappe-bench-v16` by default), created from the host's page. Hosts:
  Launchpad Tier 1 installs (client-built servers: not yet). The install roles take `lp_shared_server` +
  `lp_bench_dir`: MariaDB role skipped (the server's MariaDB is reused as it is, with the host's root password copied
  to the new deployment; a version mismatch with the runbook is a warning, never an upgrade), nvm default and the
  `/usr/local/bin` Node links stay the first bench's (this bench's commands use its own Node by PATH), backup config,
  status file, log and cron job get a `-<bench dir>` suffix. bench itself gives the new bench free Redis/web ports
  (it shifts them when another bench sits in the same parent directory). Preflight passes the port check on a shared
  server. The agent isn't installed twice (the second bench's server record has no agent).
- **Maintenance windows per client**: weekly windows `{days, start, minutes}` in the client's time zone, admin-only
  to edit (audited). On production, approved installs/resumes, day-2 changes, migrations and hardening record
  `mw_start/mw_end`; approved outside a window the run is queued for the next window's start (`mw_waits`) and refuses
  to start if that window has closed by then. An admin can override (`mw_override`, recorded and audited). No windows =
  no restriction. Patches keep their own downtime window (D27); migration rollbacks are exempt (the way out of a
  failed cutover).
- **SSL renewal status**: the daily certificate check now covers sites added later (`extra_sites[].cert`). The
  dashboard lists every site with days left and a renewal state: ok (over 30 days: certbot renews at 30), due (30-15:
  should renew within a day or two), failing (14 or fewer: renewal hasn't happened), check failed, or expiring for
  client-managed sites. The existing `cert_expiry` alert rule (D27) still raises incidents.

### D30. Shield: security centre, exposure scans, DevSecOps (Phase 20, planned 2026-11-27)

Requested by the user: show each user's public IP when signed in, a separate security section, IP lookup and
port scanning with recommended fixes, DevSecOps tools, and code checks on every deploy.

Decided with the user (2026-11-27):
- **Name:** one top-level section called "Shield" that absorbs the Phase 19 security pages.
- **Where code checks run:** on the hosting server, after the clone and before the build (the code is already
  there; nothing passes through Launchpad's disk).
- **Deploy policy:** findings never block a deploy. Every finding, critical included, is shown in the checks with
  risk level, file/line and the recommended fix; critical ones are highlighted.
- **Scheduled scans:** frequency chosen by the user per client when setting it up (off, daily, weekly, monthly).
  The scan source is the Launchpad host's IP.
- **GeoIP:** DB-IP Lite (no licence key), stored locally and refreshed monthly; sign-in IPs are never sent to a
  third party.
- **Admin sign-in IP allowlist:** moved to Phase 17 (with SSO and 2FA).

Proposed by Claude, not objected to:
- **Scan scope:** port scans only against a client's registered servers or an admin-recorded scan scope
  (authorisation recorded); arbitrary IPs refused. Scanning hosts you don't own can breach provider terms and law.
- **Pinned tools:** scanners (nmap, gitleaks, semgrep, bandit, osv-scanner, trivy, hadolint, syft, ZAP) come from a
  pinned scanner image; versions recorded, never installed at runtime.

### D31. Access and accounts (Phase 17, 2026-11-27)

Decided with the user (2026-11-27):
- **Single sign-on: Google Workspace** (OpenID Connect, authorization code flow with PKCE, state and nonce in a
  10-minute signed cookie). Only verified accounts of `SSO_ALLOWED_DOMAINS` (default `8848digital.com`; Google's `hd`
  claim and the email domain must both match). Turned on by `GOOGLE_OAUTH_CLIENT_ID` + `GOOGLE_OAUTH_CLIENT_SECRET`;
  redirect URI `<LAUNCHPAD_PUBLIC_URL>/api/auth/sso/google/callback`.
- **No self-sign-up through Google:** SSO only works for users an admin already created (matched by email, case
  ignored). Unknown or disabled accounts are refused and audited (`auth.sso_failed`).
- **Admin sign-in IP allowlist** (moved here from Phase 20A): `ADMIN_ALLOWED_CIDRS`, empty = anywhere. Checked at
  sign-in (password and Google) and on every admin request; engineers aren't limited. The client IP is uvicorn's,
  resolved from `X-Forwarded-For` of trusted proxies (`FORWARDED_ALLOW_IPS`).

As built:
- **Forced password change:** users created by an admin, and users whose password an admin resets, get
  `must_change_password`; until they change it, every API call except `/auth/me`, `/auth/logout`, `/auth/password`,
  `/auth/2fa/*` and `/auth/sessions*` returns 403 with header `X-Account-Setup: password`, and the UI sends them to
  **Your account**. Changing the password signs out the user's other sessions.
- **Two-factor sign-in (TOTP):** RFC 6238 (SHA-1, 6 digits, 30 s, plus or minus one step), implemented in
  `services/totp.py` and tested against the RFC vectors. The secret is Fernet-encrypted like other secrets and shown
  once (QR code via `segno`, plus the key for manual entry). A used step can't be replayed. Ten one-time recovery codes,
  stored as SHA-256 hashes. 5 wrong codes lock the 2FA step for 15 minutes (`MFA_MAX_ATTEMPTS`,
  `MFA_LOCKOUT_MINUTES`). Optional for engineers, **required for admins** (`REQUIRE_ADMIN_2FA=true`): an admin without
  it gets the same setup-only gate (`X-Account-Setup: 2fa`) and can't turn it off. Google sign-in replaces the password
  step only; users with 2FA still enter a code. Admins can reset a user's 2FA (lost phone), which signs them out.
- **Sessions:** every sign-in creates a `user_sessions` row; the JWT carries its id (`sid`) and a token without a live
  session is refused, so logout, "sign out everywhere", disabling a user, a password reset and a 2FA reset take effect
  on the next request. Users see and end their own sessions; admins can sign a user out everywhere. Tokens issued
  before Phase 17 have no `sid`: **everyone signs in again once after the upgrade.**
- **Per-client access:** table `user_client_access`. Engineers see only assigned clients plus clients they create
  (auto-assigned). Enforced once, in `app/core/scope.py`: for an engineer's request, every ORM SELECT on the request's
  session gets `with_loader_criteria` for each client-owned table (directly, or through deployment, server, site,
  incident, run, app, stack or project), so other clients' records are 404 and missing from lists, dashboards and
  reports. Global alert and integration defaults (no client) stay visible. Cross-client uniqueness checks (client name
  and code, hosting domains, Frappe site names) opt out per query with `skip_client_scope`. The live log streams
  check access with the scoped session before streaming. Admins, workers and agents have no scope.
- **Upgrade keeps access:** migration 0020 assigns every existing engineer to every existing client; admins then
  narrow it on the Users page.
- **Audit:** sign-ins record the method and whether 2FA was used; new actions `auth.2fa_failed`, `auth.2fa_locked`,
  `auth.sso_failed`, `auth.blocked_network`, `auth.recovery_code_used`, `user.password_changed`, `user.2fa_enabled`,
  `user.2fa_disabled`, `user.2fa_reset`, `user.recovery_codes_regenerated`, `session.revoked`, `session.revoked_all`,
  `user.client_access_changed` (with client names added and removed).

### D32. Shield as built (Phase 20, 2026-11-27)

Builds on D30 (decided with the user). As built:

- **One section, "Shield"** (sidebar, `/shield`): Overview, Servers & sites (the Phase 19 scans, moved from `/security`,
  which now redirects), Exposure, Code checks, Sign-ins, IP lookup, and a link to Incidents. Patches and hardening
  still open from each deployment's Security card; the Overview's **Fix** buttons start the same Phase 19 hardening
  plan (check mode -> approval -> execute).
- **Real client IP (20A):** uvicorn reads `X-Forwarded-For` only from trusted hops: `FORWARDED_ALLOW_IPS` is
  `127.0.0.1,::1,172.16.0.0/12,192.168.0.0/16` in `docker-compose.prod.yml` (loopback and the Docker networks; the
  host nginx overwrites the header with `$remote_addr`). It walks the header from the right and stops at the first
  untrusted address, so a client can't choose its IP. That IP goes on every audit entry and session.
- **GeoIP (20A):** DB-IP Lite city and ASN files (MaxMind format, CC BY 4.0, attribution shown in the UI) in the
  `geoip` volume (`GEOIP_DIR`), read with `maxminddb`. The worker downloads them when it starts and daily checks
  for a newer month (falls back to last month's on the 1st, when this month's isn't out yet); a failed download
  keeps the old file. Lookups are local; sign-in IPs never leave Launchpad.
- **New location (20A):** a sign-in from a country the user hasn't signed in from before (without GeoIP data: from
  a /24 or /48 network they haven't used) sets `user_sessions.new_location`, writes `auth.new_location`, and emails
  the user, plus every active admin for an admin account. Never on a user's first sign-in, never for private IPs.
  Corner badge: this session's IP and place, the previous sign-in, and the last 10 (`/auth/sign-ins`).
- **Exposure scans (20B):** `nmap` on the worker with a fixed argument list (`-Pn -sT -sV --version-light --script
  ssl-cert -T3 --max-rate 200`, top 100 / top 1000 / all ports, one address). TCP connect needs no root. Scope guard
  at request time and again when the worker runs it: the address must be a public IP of a server registered under the
  client, or in the client's scan scope (`shield_scan_targets`, admins only, with an authorisation reference of at
  least 5 characters). Private, loopback and reserved addresses are always refused. Every scan and every refusal is
  audited. 20 manual scans per client per hour (`SHIELD_SCANS_PER_HOUR`); one scan per IP at a time.
- **Exposure findings:** databases, Redis (including Frappe's 11000/12000/13000), Docker API, NFS and similar are
  critical whenever open; gunicorn 8000, socket.io 9000, admin panels, FTP/Telnet/RDP/VNC are high unless expected;
  anything else unexpected is medium; expiring, expired and self-signed certificates are flagged. Expected ports
  come from the server's roles (SSH port; 80/443 on web or hosting servers, or app servers without a separate web
  server) or the scope entry. Findings on Launchpad-built Frappe servers carry the hardening tags that fix them
  (`firewall`, `mariadb`, `redis`). Each scan stores the ports opened and closed since the previous scan of the IP.
- **Incidents:** alert rule `exposure` (group Security): one incident per open finding port per IP, critical for
  critical findings, warning otherwise, "Newly open" in the title when it opened since the last scan; resolved when a
  later scan finds it closed.
- **Schedules:** per client, off/daily/weekly/monthly, profile chosen; checked hourly by beat; the first run is 5
  minutes after saving.
- **Score (20C):** per client, the mean of the parts with data: servers and sites (mean of the latest Phase 19 scan
  scores), exposure (the worst latest scan: one public database is enough), code (mean of the latest checks, without
  suppressed findings). Snapshotted daily (`shield_scores`) for the 90-day trend. The overall score is the mean of
  the clients'. The security report (Markdown/PDF) has a customer copy with servers numbered instead of IPs; the
  monthly report gets a "Shield: security overview" section.
- **Code checks (20D), hosted apps:** on the hosting server, after the clone and before the build (gitleaks with
  `--redact`, semgrep `p/default` plus `p/bandit` for Python, trivy fs for lockfiles, hadolint for custom
  Dockerfiles), then after the build trivy image and a syft CycloneDX SBOM (kept next to the image, removed with it).
  Every scanner task is `failed_when: false` and has a timeout: a finding, a failed scanner or a timeout never stops a
  deploy. One normaliser (`ansible/roles/hosting_app/files/lp_code_checks.py`, standard library only) turns every
  report into findings with file, line, rule, severity and fix; secret values (gitleaks `Secret`/`Match`, trivy
  `Code`) are never copied. Per-app switch "Code checks on every deploy" (on by default); previews inherit it.
- **Custom Frappe apps:** decided while building: on the worker, not on the client's server (the bench doesn't
  clone the repo until the install runs). A shallow clone into a temporary folder, deleted afterwards (private repos
  use the client's deploy key), then gitleaks, bandit and trivy fs. Queued alongside every install plan and day-2 app
  install/update with a repo; never waits for or blocks the run. Also "Check now" through the API.
- **Terraform:** `trivy config` of the rendered project before every `terraform plan`; the result is a line in the
  plan log and a check in Shield. Never blocks the plan.
- **Passive DAST:** the hosting app's `dast` action runs the ZAP baseline (`zap-baseline.py -I`, spider and passive
  rules only) against the app's first domain. Automatic after a successful non-production deploy when the app has
  "Passive DAST" on, queued after the deploy is committed; production only when an admin starts it (the request is
  the recorded approval, audited as `shield.dast_approved`).
- **Suppressions:** by finding fingerprint (stable across deploys), for this subject or every subject of the client,
  1-365 days, with a reason; critical findings only by admins. Suppressed findings don't count in summaries or scores.
- **Commit status:** with a per-client token (`git_status_token`, encrypted), the code checks are posted to GitHub or
  GitLab as `launchpad/code-checks`: failure with a critical finding, success otherwise. The description says deploys
  are never blocked. Pull requests get it through preview deployments (a PR without previews isn't checked yet).
- **Pinned tools:** scanner images in `ansible/versions.yml` `shield.scanners` (pulled when a hosting server is
  prepared, except ZAP, which the first DAST scan pulls). The worker gets trivy and gitleaks by copying the binaries
  from those same images in `backend/Dockerfile`; bandit is pinned in `requirements.txt`; nmap and git come from
  Debian. A test keeps them in step. trivy's vulnerability database is cached in the `trivycache` volume.
- **Audit:** `auth.new_location`, `shield.lookup`, `shield.scan_started`, `shield.scan_refused`, `shield.scope_added`,
  `shield.scope_removed`, `shield.schedule_updated`, `shield.finding_suppressed`, `shield.suppression_removed`,
  `shield.code_check_started`, `shield.dast_approved`, `shield.status_token_set`; report and SBOM downloads as
  `report.downloaded`.
- **Not yet:** a full-range scan holds one of the worker's two slots for up to an hour (a separate queue would fix
  it if it bites); pull requests without previews aren't checked.

### D33. Client portal and self-service site launch (Phase 21, planned 2026-12-01)

Requested by the user: after 8848 Digital sets up a client's servers, a "Client admin" should be able to create
websites from Launchpad itself and see a small dashboard; site launch should be as easy as possible.

Decided with the user (2026-12-01):
- **Approval: launch policy.** An engineer's (admin's, on production) saved launch policy is the recorded approval for
  requests that fit it. This refines "never execute without an explicit recorded approval": the approval is recorded on
  the policy and referenced by every run it covers.
- **Domains: per bench.** The parent domain(s) for subdomains are set in each bench's policy (the client's own or one
  of ours), plus custom domains when the policy allows them.
- **Client admins may also add apps and delete sites** (both switchable per policy), besides launching, backups and the
  dashboard. (The user ticked "Nothing more" too; read as "nothing beyond these two".)

As built (2026-12-01):
- **Roles:** `client_admin` and `client_viewer`, with `users.client_id`. `get_current_user` lets client users reach only
  `/api/portal/...` and the account setup paths, and sets their data scope to their client: the existing scope filter
  (D31) then hides everything else. Client admins must use 2FA (`REQUIRE_CLIENT_ADMIN_2FA`, default on). Staff add
  portal accounts on the client page (engineers for their assigned clients); client admins add viewers only.
- **Policy (`launch_policies`, one per bench):** label, allowed apps (must be on the bench), most added sites, free disk
  to keep, parent domains (wildcard DNS checked on save), custom domains, add apps, delete sites, run any time
  (production, admin). Saving bumps the revision and records approver and time. If the approver is later disabled, or
  isn't an admin on a production bench, the policy stops counting until approved again.
- **Requests (`portal_requests`):** launch, add app, delete, back up now. Each is a Phase 16 day-2 plan; when the plan
  comes back clean, `portal.after_run` checks the policy again (apps, disk, approver) and approves the change with
  `day2.approve` as the policy's approver (production rules and maintenance windows apply as usual; backups don't wait
  for the window). The run records `approved_by` = approver, `approved_at` = the policy's approval time and
  `params.approval` = {via: launch_policy, policy, revision}. Added and deleted sites go to `deployments.extra_sites`.
- **Not in the portal:** the bench's main site can't be deleted or get apps from the portal (backups yes); restores and
  updates stay with the team.
- **First user:** created by `lp_portal_user.py` (day-2 role) as System Manager, without Frappe's welcome email; time zone
  and country set if given. Launchpad generates the set-password key, passes it to the script (no_log) and emails the
  link `https://<site>/update-password?key=...` itself (alert SMTP settings). The key is never stored or logged. Frappe's
  setup wizard (company, currency) runs at their first sign-in.
- **Wildcard certificate: not used.** Each site gets its own Let's Encrypt certificate (HTTP-01, as in Phase 16), so
  no DNS provider credentials are needed; the wildcard DNS record is enough.
- **Delete:** backup first, then `bench drop-site --no-backup --archived-sites-path <bench>/../lp-deleted-sites/<run>`;
  the folder (with the backup) stays on the server; on failure it's moved back and the database restored.
- **Dashboard data:** Launchpad checks `/api/method/ping` on every installed site every 5 minutes (`site_uptime`, 90
  days kept); SSL days from the daily certificate check; last backup from backup intelligence; users, active users and
  storage from the Frappe probe 1.3.0 (`frappe_sites.usage`; older probes show "–" until the monitoring plan runs again).
  Backup download is the site's own Backups page (signed links from Frappe), so backups never pass through Launchpad.
- **Failures:** the client gets plain language only; a DNS problem is theirs to fix (refused, no incident); anything
  else is failed and raises a critical incident (rule `portal_request`) until an engineer retries it successfully or
  closes it.
- **Audit:** `portal.policy_saved`, `portal.policy_disabled`, `portal.request_created`, `portal.request_started`,
  `portal.request_completed`, `portal.request_failed`, `portal.request_refused`, `portal.request_retried`,
  `portal.request_closed`, `portal.user_invited`, `portal.user_updated`; report downloads as `report.downloaded`.

Proposed by Claude before building (kept for the record):
- **Standing approval (rule change).** "Never execute against servers without an explicit recorded approval"
  stays, but an admin's recorded approval of a bench's **launch policy** (allowed apps, site quota, domains, disk
  headroom) counts as the approval for site launches that fit it. Each launch records the policy approval it ran
  under. Launches outside the policy, and every other change, need normal engineer/admin approval.
  Alternative: each launch waits for an engineer to approve (slower; requesting is still self-service).
- **Scope:** only "add a site" (Phase 16 `day2` role, `site_add`) plus SSL. Delete, restore, update and app
  removal stay with the team; the client requests them from the portal.
- **Domains:** a wildcard subdomain per launch-ready bench (parent domain: the client's own, or one owned by
  8848 Digital?) and custom domains verified by a DNS check before SSL is requested.
- **Roles:** `client_admin` (launch, backups, dashboard) and `client_viewer` (dashboard only), each tied to one
  client. Client users never see servers, IPs, keys, inventories or raw logs.
- **No billing** in this phase; quotas are set by the admin.

### D34. Kubernetes tier (Phase 22, planned 2026-12-01)

Requested by the user: bring Kubernetes into the platform.

Proposed by Claude, **to confirm with the user**:
- **Cluster types:** managed (EKS, AKS, GKE through Phase 13 Terraform) and k3s on VMs (Ansible) for Contabo, bare
  metal and small clients. Client workloads always run in the client's own cluster, never Launchpad's.
- **Chart:** the official `frappe/helm` ERPNext chart and frappe_docker images, pinned; values generated from records.
- **Database:** MariaDB outside the cluster at first (dedicated DB server or managed MariaDB); an in-cluster
  operator can come later. Backups, Shield and monitoring keep working as they do today.
- **Images:** built per client app set, scanned (Phase 20D), stored in the client's registry.
- **When to recommend it:** above thresholds to be agreed before the sizing change (for example many sites per
  client, or load beyond a Tier 3 with two app servers).
- **Order:** Phase 21 first on VM benches (quickest value), then Phase 22, which reuses the portal's launch flow.
