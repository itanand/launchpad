# Test plan

Automated tests: `docker compose exec backend pytest` (or `cd backend && pytest` locally).
Manual checks per phase are listed below. Only test automation against throwaway VMs.

## Phase 1 — Foundation

Automated (`backend/tests`):
- [x] Login sets an httpOnly cookie; `/api/auth/me` works with the cookie or a Bearer token
- [x] Login email is case-insensitive
- [x] Wrong password and unknown user get the same 401 message
- [x] Failed logins are audited, without the attempted password
- [x] Inactive users can't log in; deactivating a user revokes their existing token
- [x] Login and logout are audited; logout without a session is harmless
- [x] Admin-only user management; engineers get 403
- [x] Duplicate email → 409; short password → 422; last admin can't be removed
- [x] Migrations match the models (no drift); full object graph round-trips
- [x] Secrets are encrypted at rest and absent from `repr`

Manual:
1. `cp .env.example .env`, fill it in, then run `docker compose up --build`. All 5 services
   start; the backend log shows `Running upgrade -> 0001` and `Created admin user ...`.
2. Run `docker compose restart backend`. Migrations are a no-op and the log says
   "Admin user already exists".
3. Open http://localhost:3000. You're redirected to `/login`.
4. Log in with a wrong password: "Invalid email or password" is shown.
5. Log in with the first admin. The dashboard shows your name and role `ADMIN`.
6. Click **Sign out**. You're back on `/login`. Visiting `/dashboard` redirects to login; `/` shows the public landing page.
7. Run `docker compose exec worker celery -A app.workers.celery_app call launchpad.ping`.
   It returns a task id, and the worker log shows `pong`.
8. Run `docker compose exec postgres psql -U launchpad -c "select action, actor_email from audit_logs"`.
   Login, failed login and logout rows are there.

## Phase 2 — Deployment wizard + inventory validation

Automated (`backend/tests/test_inventory.py`, `test_clients_deployments.py`):
- [x] A valid layout for each tier passes (including Tier 3 with 3 app servers)
- [x] Each tier rejects wrong server counts or roles, with a message naming the expected layout
- [x] Tier 2/3 servers without a private IP are rejected
- [x] Below 1 vCPU / 2 GB RAM / 24 GB disk is rejected with the server's name in the message; below 4 GB RAM warns
- [x] Field errors are located (`servers[1].ram_gb`, `apps[0].name`, …): versions, domains, IPs, hostnames,
      SSH user, custom apps without repo/branch, HRMS without ERPNext, duplicates
- [x] CSV/YAML uploads parse; bad files give clear errors (unknown columns, bad YAML, size, encoding)
- [x] All six shipped templates validate
- [x] API: create/list clients, create a deployment per tier, invalid → 422 and nothing saved,
      duplicate site → 409, S3 keys encrypted and never returned or audited in plaintext

Manual (browser):
1. Clients → **New client** → "Acme Pvt Ltd" (code auto-fills `acme`) → opens the client page.
2. **New deployment** → step 1: pick the client, name, site `erp.acme.example`, v15, ERPNext + HR.
   Click Continue with the site name empty: inline "Required" errors appear and you stay on the step.
3. Step 2: pick each tier in turn. The diagram updates. Pick Tier 2.
4. Step 3: two server cards appear (web+app, db). Enter 1 GB RAM: Continue is blocked with
   "has 1 GB RAM; every server needs at least 2 GB". Enter 2 GB: you get a warning, not an error.
5. Download the Tier 2 YAML template, upload it: both servers and the site settings fill in.
6. Remove the db server's private IP: you get "needs a private IP". Restore it → Review → **Save**.
   The deployment page shows status **Validated**.
7. Repeat for Tier 1 and Tier 3 (upload the CSV templates).

## Phase 3 — SSH access + preflight

Automated (`backend/tests/test_preflight.py`):
- [x] The generated key is ed25519/OpenSSH and the fingerprint matches the `ssh-keygen -lf` format
- [x] A client gets a key on create. The API returns only the public key; the private key is encrypted
- [x] Rotation is admin-only and changes the key
- [x] Masking: known secrets, private key blocks and `*password*=` assignments
- [x] Every rule: unreachable (with hints), OS, sudo, CPU, RAM (incl. the ~1.9 GiB "2 GB" case),
      disk (incl. the df fallback and unmeasurable disk), ports by role, private network, DNS
- [x] API flow with a fake runner: pass → `preflight_passed`, fail → stays `validated`;
      the log contains no private key; `run.started` and `secret.accessed` are audited;
      queue down → 503; concurrent preflight → 409

Real run (2026-11-04, on the Launchpad host against throwaway Ubuntu 24.04 SSH containers):
- Tier 2 (app + db): all checks correct. RAM 1.9 GB → warning; disk 22 GB; ports free;
  private network both ways; DNS warning (no public IP). Passed → `preflight_passed`.
- Target without the key: SSH fails with the authorized_keys hint and the rest is skipped;
  an unresolvable domain with SSL on fails the DNS check.

Manual against your own test VM (Ubuntu 22.04/24.04, ≥ 2 GB / 24 GB):
1. Open the client page and copy the public key. On the VM, run the "Add the key" commands.
2. Create a Tier 1 deployment with the VM's public IP and **Save**.
3. **Run preflight**. You're taken to the results page, which polls until done.
4. Every check shows pass/warn/fail with a reason. Fix anything failing and use **Run again**.
5. Remove the key from the VM and run again: SSH fails with the "Add the client's public key" hint.

## Phase 4 — Tier 1 end to end

Automated (`backend/tests/test_deploy.py`, fake ansible runner):
- [x] Plan needs a passed preflight; Tier 2/3 refused until Phase 6
- [x] Plan runs in check mode; per-role steps; predicted changes with diffs; deployment → `planned`
- [x] DB root and Administrator passwords are generated once per deployment, encrypted, reused,
      and masked in every log, stream frame and API response
- [x] Approval records user + timestamp + plan; the same plan can't be approved twice; only the
      latest successful plan can be approved; production needs an admin
- [x] Execute refuses to run without a recorded approval (the runner is never called)
- [x] Failure stops at the failing step, reports "Failed at step N (name): …", later steps stay pending
- [x] Second install with no changes → `noop: true`
- [x] SSE stream emits log/state/end frames; `reveal-secret` CLI is audited

Real dry runs (2026-11-04, on the Launchpad host, against throwaway Ubuntu 24.04 containers
that mirror a cloud image: python3-apt, gnupg, ufw):
- Plan for v16 Tier 1 succeeds on a fresh server: 8/8 steps, 16 predicted changes, 47 decided at
  install time.
- Fixed along the way: an empty extra-packages list became a literal '[]' package (bug);
  deb822_repository needs python3-debian (switched to apt_repository); packages from a repo
  added in the same run can't be resolved in check mode (deferred to install time); plan mode
  now stops early with a clear message if python3-apt is missing.
- SSE through the public HTTPS URL (nginx → Next.js → FastAPI) delivers events live, unbuffered.

Still to do for "Done when" (needs throwaway VMs, ≥ 2 GB RAM; the Launchpad host is too small):
1. On a fresh Ubuntu 24.04 VM: preflight → **Create plan** → review → **Approve & install**.
   Watch the steps and the live log. The site must load at http://<site> (or https if SSL is on).
2. Install again on the same server: the result must be "Already up to date" (`noop`).
3. Repeat step 1 on two more fresh VMs (three successful installs in a row).
4. Log in as Administrator. The password is
   `docker compose -f docker-compose.prod.yml exec backend python -m app.cli reveal-secret <site> site_admin_password <your-name>`,
   run on the Launchpad host. It's audited and never shown in the UI.

Fixes from the first real v16 install on the 8848 test server (2026-11-04):
- Plans on a fresh server: `apt update` is now real even in plan mode.
- `install-app` needs bench's Redis queue (:11000), so production setup now runs before the site.
- Ansible module crash (`_cffi_backend` / `_distutils_hack`, "Module result deserialization
  failed") once python3.14 was installed: interpreter discovery picked deadsnakes 3.14 for
  Ansible's own modules. Pinned `ansible_python_interpreter=/usr/bin/python3`. Reproduced on a
  throwaway container with python3.14 pre-installed (old code fails at step 1, new code plans 9/9).

## Phase 5 — Verification, history, reports

Automated (`backend/tests/test_phase5.py`):
- [x] Install passes backup settings (prefix `<client>/<site>`, 30/7-day retention, 02:00) and
      monitoring vars; S3 keys reach Ansible but never appear in a run, log or stream
- [x] A successful install queues a verification run automatically
- [x] A failed install stores the failing step, a masked log excerpt and a suggested fix
- [x] Resume runs `--tags` from the failed step on, skips earlier steps, records the approval,
      refuses to skip the failed step or resume an old run; production needs an admin
- [x] Verification rules: bench processes (primary vs secondary app server), MariaDB binding per
      tier, backup status (ok / local only / failed / missing / off), scheduler, Redis, DB
- [x] Site checks from Launchpad (ping, certificate, login, socket.io), against a mock HTTP server
- [x] Handover report: 409 before an install; JSON, Markdown and PDF never contain a secret value;
      downloads are audited
- [x] Audit log API is admin only and filters by action prefix and actor
- [x] Full log download

Manual (needs a throwaway VM, ≥ 2 GB RAM, plus a test S3 bucket and keys):
1. Create a Tier 1 deployment with backups on, bucket + region + keys. Preflight, plan, approve.
   The **Backups** step runs a test backup: check the files under
   `s3://<bucket>/<client>/<site>/<today>/`.
2. Verification starts by itself. Every check passes (site loads, certificate, login, processes,
   scheduler, socket.io, Redis, DB, backup, node_exporter).
3. On the server: `curl -s 127.0.0.1:9100/metrics | head` works; `curl <public-ip>:9100` from
   outside doesn't (no port opened). `sar -u` shows samples after 10 minutes.
4. Break a run on purpose: e.g. `sudo systemctl stop mariadb && sudo chattr +i /etc/mysql/mariadb.conf.d/50-server.cnf`
   before installing on a fresh server, so the MariaDB step fails. The run shows the step, the log
   excerpt and a suggestion. Undo the cause (`chattr -i`), click **Resume install**: steps 2–… are
   skipped up to MariaDB, and the install completes.
5. Open **Reports → the site**: the report shows servers, versions, verification, backups,
   monitoring and credential *references*. Download Markdown and PDF; neither contains a password.
6. As admin, open **Audit log**: logins, the approval, the resume, secret access and the report
   downloads are listed. As an engineer, the page and API are refused.
7. `sudo -u frappe crontab -l` on the server shows the `launchpad-backup` entry at 02:00.

## Phase 6 — Tier 2 and Tier 3

Automated (`backend/tests/test_phase6.py`, `test_deploy.py`):
- [x] Tier 2 plan uses `tier2.yml`; DB host/bind = DB private IP; login scope = app private IP;
      inventory groups app/web/db
- [x] Tier 3 with 3 app servers: shared files on, primary = first app by hostname, secondary IPs,
      web private IPs, login scope `%`, `host_name` URL; with 1 app server, no shared files
- [x] Production approval needs an admin on Tier 3 too
- [x] Every role in every tier playbook maps to a step and is tagged with that step (resume works)

Manual (throwaway VMs on one private network, ≥ 2 GB RAM each):
1. **Tier 2** (app + db): preflight → plan → approve. Then on the DB server: `ss -tlnp | grep 3306`
   shows only the private IP; `sudo ufw status` allows 3306 from the app server only. From the app
   server, `mysql -h <db private IP> -u root -p` works; from any other host it times out.
   Verification passes; a second install is a no-op.
2. **Tier 3, one app server**: the web server holds the certificate (`/etc/letsencrypt/live/<site>`);
   `curl -I http://<app public IP>` from outside times out (port 80 only open to the web server);
   the site loads, logs in and socket.io works through the web server.
3. **Tier 3, two or three app servers**: on app-02, `mount | grep sites` shows the NFS mount from app-01,
   `sudo supervisorctl status` has no redis and no schedule; on app-01 both are running.
   Upload a file in the desk while connected through one app server; open it again after stopping
   nginx on that app server (the web server fails over, and the file is there).
   Realtime updates keep working (sticky sessions).
4. Re-run each tier: "Already up to date".

## Phase 7 — Sizing and tier recommendation

Automated (`backend/tests/test_phase7.py`):
- [x] Small / mid / large / high-availability intakes → Tier 1 / 2 / 3 / 3 with two app servers
- [x] Production sizes meet the runbook recommendation; non-production stay above the minimums
- [x] Every tier's recommended layout passes the deployment inventory validation
- [x] Intake API: create, list, preview, prefill (recommended tier or a chosen one), 422 on bad data
- [x] Claude extraction request: `claude-opus-5-5`, strict JSON schema, `fallbacks: "default"`, no
      sampling/thinking params, secrets masked out of the notes; unknown modules dropped
- [x] Refusal → 422 with "fill it in by hand"; missing/invalid key → 503 naming `ANTHROPIC_API_KEY`
- [x] Extraction is audited without logging the notes

Manual (needs `ANTHROPIC_API_KEY` in `.env`):
1. **Sizing → New intake**: paste a real (anonymised) client email. **Draft with Claude** fills
   the fields and lists anything it couldn't find. Correct the fields, then **Save intake**.
2. The recommendation names a tier and its reasons; the three tier cards show servers and sizes.
3. **Create Tier N deployment** opens the wizard with the client, tier, apps and server sizes
   filled in. Add hostnames/IPs and save: validation passes.
4. Without `ANTHROPIC_API_KEY`, **Draft with Claude** shows "Claude isn't configured…", and
   the manual form still works.

## Phase 8 — Multi-cloud cost comparison

Automated (`backend/tests/test_phase8.py`), against recorded-shape mock API responses:
- [x] AWS (fake pricing client): Linux on-demand parsed, Graviton excluded, gp3 price
- [x] Azure: pagination, spot/low-priority skipped, specs from SKU names, Premium SSD tiers
- [x] GCP: shapes built from E2/N2 core + RAM rates, preemptible ignored, balanced PD price;
      missing key → clear error
- [x] DigitalOcean: region filter, MB→GB; Hetzner: arm excluded, EUR
- [x] Refresh converts EUR→USD with the ECB rate; a failed refresh keeps old prices and never
      shows the API token
- [x] Nearest-instance mapping, storage modes, cheapest complete provider per tier, CSV/Markdown export
- [x] API: estimate with uncached providers shown as "not fetched", catalog status, refresh queued,
      unknown provider rejected

Manual (needs the credentials in `.env`; Azure needs none):
1. **Cloud costs → Refresh prices**. Within a minute each catalog shows a count and a time (Azure
   works with no setup). A provider without credentials says so.
2. Pick an intake: the table shows a monthly total per provider for Tiers 1–3, with the cheapest
   marked. Check one line against the provider's own pricing page: same instance, same hourly ×730.
3. Change a region (e.g. aws `us-east-1`), **Refresh prices**: the estimate updates.
4. Download CSV and Markdown and check they match the screen.
5. `docker compose logs beat` shows the daily `launchpad.refresh_pricing` schedule.

## Phase 9 — Cost optimization

Automated (`backend/tests/test_phase9.py`):
- [x] `sadf -d` CPU/memory/network sections and node_exporter counters parse into avg/p95/max
- [x] Oversized server → smaller spec with the measurements in the notes; spikes keep CPU (p95 rule);
      production floor respected; idle, undersized and insufficient-data cases
- [x] Savings from an entered cost or the provider's list price; same-provider and cheapest options;
      unknown cost is reported as unknown, not as zero
- [x] Usage run end to end with a fake runner (raw samples not in the log); hosting edit validation;
      client report totals and Markdown export

Manual (a server Launchpad installed at least a day ago):
1. **Optimization → client → Collect usage**. The run page shows CPU/memory/network averages and
   p95 per server, and the window (days).
2. Enter each server's provider, region and instance type (or its monthly cost). Refresh prices on
   **Cloud costs** if needed.
3. The page shows the flags, a right-sized spec, and savings on the same provider and on the cheapest.
   Check one: the instance and price match the provider's pricing page, and the measurements match
   `sar -u` / `sar -r` on the server.
4. Download the Markdown report; it has the same figures with their basis.

## Integration settings (per client / all clients)

Automated (`backend/tests/test_integrations.py`):
- [x] All-clients settings: admin only; secrets encrypted, never returned, not in audit details
- [x] Client value overrides all clients, which overrides `.env`; clearing falls back; secret use is audited
- [x] Client regions reach the cost page catalogs; client scrape IPs reach the deployment's monitoring vars
- [x] Intake draft uses the selected client's Anthropic key and model

Manual:
1. As admin, **Settings**: enter the Anthropic key and a pricing token, then Save. The fields show
   "set" and the value is never displayed again.
2. Open a client: **Integrations** shows "Otherwise uses the all-clients setting". Enter a different
   region for that client and save.
3. **Sizing → New intake** for that client → **Draft with Claude** works with the key.
4. **Cloud costs** with that client's intake lists the client's region.
5. As an engineer, the Settings page is read-only, but client pages can be edited.

## Phase 10 — Monitoring architecture

Automated (`backend/tests/test_phase10_agent.py`, `test_phase10_monitoring.py`):
- [x] Agent parsing: CPU deltas, meminfo, network without loopback, supervisor status, MariaDB
      handshake version, Redis ports from common_site_config, services by role
- [x] Register → report → online; only the token prefix is ever returned; the DB holds a hash
- [x] Bad samples rejected (too old, out of range); heartbeat without data doesn't move "last collection"
- [x] Rotate rejects the old token at once; revoke rejects all; re-register issues a fresh token; audited
- [x] Agent endpoint rejects user sessions and unknown tokens; agent tokens can't call user endpoints;
      oversized batches rejected
- [x] Interval from all-clients setting, overridden per client, validated (15–3600)
- [x] Hourly rollups (avg/max, service-down counts), idempotent; per-client raw/rollup retention purge;
      raw vs hourly history ranges
- [x] Monitoring-only plan: `--tags monitoring`, per-host token in the inventory, URL/interval extra vars,
      token masked in the run, approval carries the scope; no public URL → no agent
- [x] Local end-to-end (2026-11-05): real HTTP report from the agent's request format to a running
      backend → online with correct values; revoked token → 401

Manual (needs `LAUNCHPAD_PUBLIC_URL` set on the Launchpad host, and test servers):
1. **Monitoring → Install / update agent** on an installed deployment: plan shows only the monitoring
   step; approve. On the server: `systemctl status launchpad-agent` is active and runs as `lp-agent`;
   `/etc/launchpad/agent.json` is mode 600.
2. Within a minute the server shows **Online** with CPU, memory, disk and service chips. Compare with
   `top`, `free -m`, `df -h /` on the server.
3. `sudo systemctl stop redis-server` (or a bench Redis): the next report shows redis down. Start it again.
4. Block outbound HTTPS from the server for a few minutes: the server turns **Late**, then **Offline**;
   unblock it and the queued samples arrive.
5. **Rotate** the token: the server stops reporting (401) until **Install / update agent** runs again.
   **Revoke**: reports are rejected.
6. Set a client's interval to 30 s on its page: the agent switches on its next report.
7. After an hour, the 7d range shows hourly rollups; `docker compose logs beat` shows
   `launchpad.monitoring_maintenance`.

## Phase 10 — Frappe-specific monitoring

Automated (`backend/tests/test_phase10_frappe.py`):
- [x] The probe's real `main()` against fake `frappe`/`rq` modules: discovers sites (skips `assets`),
      apps + versions, scheduler last run, Error Log and failed scheduled jobs, queues, workers,
      failed jobs (last error line), long-running jobs (> 10 min only); a broken site reports its error
- [x] Site time zone (Asia/Kolkata) → filters in local time, reports UTC
- [x] Agent reads the probe's JSON past warnings; a failed probe becomes an error, not a crash
- [x] Ingestion: sites/bench stored, secrets masked; first sighting isn't a version change; upgrade
      and install recorded; failed connect keeps last known apps; bad probe data doesn't drop metrics
- [x] Health: backlog, workers, failed jobs, scheduler stale/disabled/maintenance, errors, freshness
- [x] Frappe samples follow raw retention; install vars carry the probe interval

Manual (on a test server Launchpad installed, with the agent from **Install / update agent**):
1. Within 5 minutes, **Monitoring** shows the site with its Frappe/ERPNext versions and Healthy.
2. `bench --site <site> disable-scheduler`: the next probe shows Scheduler failing; re-enable it.
3. `sudo supervisorctl stop all` for the workers group: Workers fails and the backlog grows
   (`bench --site <site> execute frappe.enqueue --args "['frappe.ping']"` a few times); start them again.
4. Trigger an error (e.g. a bad API call) and check it shows under Recent application errors.
5. `bench update` (or install an app): the Version history lists the change.
6. Set a client's probe interval to 60 s: the next report switches.

## Phase 10 — Central monitoring dashboard, alerts and incidents

Automated (`backend/tests/test_phase10_alerts.py`):
- [x] CPU rule: a warning opens an incident; repeats are deduplicated (occurrences counted); escalation to
      critical is an event and a notification; clearing resolves automatically; returning within 30 min
      reopens the same incident; after the window a new one opens
- [x] No data leaves an incident open; turning a rule off resolves it as "no longer evaluated"
- [x] Service down only when down in every sample in the window, one incident per service
- [x] Agent heartbeat critical after 15 min; revoking the agent resolves it
- [x] Frappe and backup rules: no workers, backlog, scheduler disabled, errors/hour, failing backups;
      a stale probe makes them unknown and fires the probe rule
- [x] Thresholds: engineers can't change all-clients rules; validation (warn ≤ crit, 0-100 for %, window
      1-60, something must be able to fire); a client row overrides the all-clients row until reset; state
      rules ignore threshold input; changes audited with before/after
- [x] Incidents API: list/filters/counts, acknowledge (once), notes, manual resolve, reopen when still
      firing, all audited
- [x] Notifications: below min severity not sent; resolution only after a sent notification; per-channel
      result recorded on the timeline; Slack webhook and SMTP password masked out of stored errors; test
      endpoint audited; nothing sent when no channel is configured
- [x] Overview: totals, agent states, 6 h sparklines, benches, sites, backups, incidents; client filter

Manual (three test servers with agents installed; `docker compose logs beat` shows
`launchpad.evaluate_alerts` every minute):
1. **Monitoring** shows all three servers Online with sparklines, plus sites with versions, backups and
   workers. Compare CPU/memory/disk with `top`, `free -m`, `df -h /`.
2. **Settings → Alert notifications**: set recipients + SMTP, and a Slack webhook. **Alert rules → Send
   a test**: both arrive.
3. `stress-ng --cpu 0 --timeout 15m` on one server: within ~10 min a CPU incident opens (warning, then
   critical) and email/Slack arrive for critical. Stop it: the incident resolves and "Resolved" is sent.
4. `sudo systemctl stop redis-server` for 4 minutes: "redis down" opens; start it again: it resolves.
5. Fill the disk past 90% (`fallocate -l <size> /tmp/fill`): Disk critical. Remove the file.
6. `bench --site <site> disable-scheduler`: within 5-10 min the Scheduler incident opens.
7. `systemctl stop launchpad-agent` for 16 min: "Agent not reporting" opens critical.
8. Acknowledge one incident with a note; resolve another by hand while it still fires (it reopens at the
   next minute). **Audit log** shows the rule changes, acknowledgements and resolutions.
9. On a server page, the History charts match the Collected data table; the dashed lines are the
   client's thresholds.

## Phase 11 — AI incident investigation

Automated (`backend/tests/test_phase11_ai.py`, fake Claude client, no network):
- [x] Done when: a CPU spike on a production server opens a critical incident; an investigation is queued
      (one at a time), run, and shows a summary, causes, recommendations, confidence and the evidence behind them
- [x] Request: model, structured output schema (strict), refusal fallback, effort high, remediation catalog
      as an enum; secrets in error logs and run logs never reach the prompt
- [x] Evidence package: alert, timeline, config, metrics, services, Frappe, site, backups and failed-run log items
- [x] Unknown evidence ids dropped and listed; unsupported claims marked and set to low confidence; overall
      confidence capped; off-catalog remediations become "none"
- [x] Feedback per item (right/partly/wrong + comment), one per engineer per item, summary endpoint
- [x] Prepared remediation is a pending dry-run plan from the right step, never an execute run; production
      still needs an admin; second prepare refused while one is pending; timeline + audit
- [x] AI_AUTO_INVESTIGATE: off by default; "critical" starts one on escalation, once per 30 min
- [x] API errors and refusals recorded on the investigation, not raised

Manual (needs an Anthropic API key in Settings and a monitored test server):
1. `stress-ng --cpu 0 --timeout 15m` on the server. When the CPU incident opens, click **Investigate**.
   Within a minute: a summary, causes with E-numbers, confidence badges. Click an E-number: the data matches
   the server page.
2. Rate a cause **Wrong** with a comment; reload: the rating stays. Check **Audit log**.
3. If a recommendation offers **Prepare plan**, click it: a plan run opens; nothing changes until approved.
4. Set **Settings → AI → Investigate automatically** to `critical`, repeat step 1: an investigation starts by itself.

## Phase 12 — Multi-cloud operations and optimisation

Automated (`backend/tests/test_phase12_ops.py`):
- [x] Done when: an existing (monitor-only) production server with 21 days of agent data on Contabo gets a
      high-confidence oversized finding, a right-sized spec above the production floor, savings on Contabo
      (entered prices) and the whole-environment comparison against AWS, in the Markdown report
- [x] Entered price lists: admin only, validated (provider, source, unique plans, ranges), audited, never
      auto-refreshed, stale after 90 days, deletable
- [x] Hosting accepts contabo and bare_metal; bare metal needs an entered cost
- [x] Monthly aggregates survive the rollup purge; hourly maintenance computes them
- [x] Disk forecast: growth per day/month and days to 90%
- [x] Monthly report: incidents and median ack/resolve times, cost, coverage, recommendations, no IPs;
      JSON / Markdown / PDF, bad or future months refused, downloads audited

Manual:
1. **Cloud costs → Price lists you maintain → Add price list**: Contabo, EU, the plans from contabo.com with the
   page and date as source.
2. On **Optimization**, set a monitored server's provider to `contabo` and its monthly cost. **Expect** "Usage from
   the monitoring agent", findings, and a row per provider in "The whole environment on each provider".
3. **Monthly reports**: pick the client and last month. Check the incidents, backups and utilisation against
   **Incidents** and **Monitoring**. Download the PDF and read it as the client would.

## Phase 13 — Cloud infrastructure as code

Automated (`backend/tests/test_phase13_iac.py`, Terraform replaced by a fake that records calls):
- [x] Roots and modules share one variable interface; provider pins match `terraform/versions.json` and the
      Dockerfile's Terraform; the SSH rule is never open to the world
- [x] Cloud accounts: per-cloud validation (key formats, service account JSON, project match), secret
      encrypted, never returned or audited in clear, kept on update without a new one
- [x] Stack validation: tier layout (same rules as inventories), duplicate hostnames, 0.0.0.0/0 SSH refused,
      private network only, DNS record inside its zone, Azure/GCP zone reference, disk minimum, account owner
- [x] Rendering: everything except `terraform.tfvars.json` and `backend.hcl` is the repo's code byte for byte;
      values (prefix, CIDRs incl. Launchpad's, servers, DNS, client key); GCP labels cleaned; no credential in
      any file or the download
- [x] Plan: init/plan/show called with the backend config; credentials only in the environment, which has
      none of Launchpad's own variables; secret masked in the log; data reads don't count as changes; plan
      file stored encrypted
- [x] Approval: refused after the stack changed, twice, with nothing to change; admin needed for production,
      replace and destroy; applies exactly the saved plan once; outputs stored; wizard pre-fill; deployment
      linked; later IP changes copied to its servers
- [x] Destroy: engineers can't plan it; removal refused while resources exist, allowed once destroyed
- [x] Failures (init, apply) end cleanly; a second run is refused while one is active; an apply without an
      approval is refused by the executor; a run left by a dead worker stops blocking after 2 h
- [x] Stack from a sizing intake picks the cheapest fitting instance from the price catalog

Manual (a throwaway account per cloud; set `IAC_SSH_ALLOWED_CIDRS` to Launchpad's egress IP):
1. `docker compose exec worker sh /terraform/validate.sh` passes (fmt, init with the pinned providers,
   validate) for aws, azure and gcp.
2. Create the state bucket and credential (docs/cloud-accounts.md); add the account under Infrastructure.
3. New stack, Tier 1, a small instance type: Plan. The log streams; the plan lists the VPC/network, firewall,
   key pair, instance, IP. Approve: the apply completes and the IP appears.
4. **Create the deployment** from the stack: the wizard has the server and its IP. Preflight passes (SSH works
   with the client key, no manual authorized_keys step); plan and install Frappe.
5. Plan again with no changes: "no changes", nothing to approve.
6. Tier 2: the DB server has no public 3306/6379; the app server reaches MariaDB over the private IP.
7. Change an instance type: the plan shows update (or replace) and replace needs an admin.
8. As admin: Plan destroy → approve. Everything is gone in the console; the state bucket keeps the history.
9. Download the Terraform project, run `terraform init -backend-config=backend.hcl && terraform plan` with
   the client's credential: it reads the same state and shows no changes.

## Phase 19A — Security scan

Automated (`backend/tests/test_phase19_security.py`):
- [x] Fact script parsers: `sshd -T`, `ufw status verbose` (profiles with spaces), `ss -Htlnp`, `apt list
      --upgradable` (security pocket), sudoers NOPASSWD, UID 0 and empty-password accounts
- [x] Rules: a hardened server passes everything; weak SSH, no firewall, public MariaDB/Redis, unexpected
      ports, pending security updates, stale package lists, extra UID 0, broad sudo, Frappe developer mode,
      readable site_config.json and weak System Settings are flagged with a fix
- [x] Production update policy (D27): unattended upgrades warn, automatic reboot fails
- [x] Score weighted by severity, skips ignored, grade A-F
- [x] OSV.dev and GitHub lookups (faked): only package names and versions are sent; offline → skipped;
      `SECURITY_ONLINE_CHECKS=false` turns them off
- [x] Site checks (faked HTTP): redirect, TLS 1.0/1.1, certificate, HSTS, headers, server version, private
      files listing
- [x] Scan run end to end, one at a time, audited; overview worst first; unreachable servers fail the run
- [x] Reports: Markdown and PDF, client version without IP addresses, downloads audited
- [x] The playbook and script are read-only (no installs, no ufw/chmod/restarts, DB password not on a command line)

Manual (on a throwaway VM, then on one real server):
1. Deployment page → **Security scan → Run security scan**. **Expect** three steps (server, vulnerability lookups,
   site), a score and grade, and findings sorted most severe first, each with a fix.
2. Weaken a test VM: `PasswordAuthentication yes`, `ufw disable`, bind MariaDB to 0.0.0.0, `developer_mode: 1`,
   `chmod 644 site_config.json`. Scan again. **Expect** those findings, critical first, and a lower score.
3. Check the numbers against the server: `apt list --upgradable`, `ss -tlnp`, `ufw status verbose`, `sshd -T`.
4. **Security** in the sidebar: every deployment, worst first. Download the **Client version** PDF and check
   there are no IP addresses in it.
5. Run the scan on an existing (not Launchpad-built) setup. **Expect** the same checks, and nothing changed on
   the server (`find / -newer <timestamp file> -xdev` shows only logs and Ansible's temp folder).

## Phase 19B-D — Hardening, patches, continuous security monitoring

Automated (`backend/tests/test_phase19_ops.py`):
- [x] Every scan fix has a tag in the hardening role; the Frappe settings block carries no tags (so one fix runs alone)
- [x] SSH lock-out safety present (authorized key, sshd -t, revert timer, fresh login, disarm); installs use profile `install`
- [x] Hardening: plan in check mode with only the picked tags, diffs and notices; approval recorded; run with the
      same tags; re-scan queued; approving twice refused; production needs an admin; failures reported
- [x] Existing setups refuse firewall/redis/mariadb; suggested fixes come from the latest scan
- [x] Patch plan: security-only vs all, expected reboot, estimate; non-production runs now with backup first and
      queues verification
- [x] Production patch: admin only, window required, too short / ended / over 14 days ahead refused, queued for
      the window's start, refused before it opens and after it ends, runs inside it
- [x] Patch order (database last), never alongside an install; patch playbook serial with health checks
- [x] Agent facts: fail2ban and failed-login parsing, sent only when the file changes, stored and evaluated,
      "pending since" kept until cleared, bad facts recorded on the agent
- [x] Alerts: updates pending 9 days (warning), public MariaDB (critical), failed logins, certificate 10 days
      (warning) / 2 days (critical) / failed check, stale facts = unknown, regression between scans
- [x] Daily job: certificates and due scans; interval 0 turns scans off; SECURITY_AUTO_UPDATES reaches scan and role
- [x] Monthly report: Security section, recommendations, hardening listed under Changes

Manual (throwaway VM first; the phase "Done when"):
1. Weaken a VM (see 19A step 2) and scan. On the scan page open **SSH password login off → Plan fix**. **Expect** a
   plan with the sshd drop-in diff and "Password logins stop working". Approve. **Expect** the run to finish, a new
   scan queued, and the finding gone. `ssh -o PreferredAuthentications=password` to the VM must now be refused, and
   Launchpad must still connect (run preflight).
2. Lock-out test: on the VM, before approving an SSH fix, break key login for Launchpad's user (move
   authorized_keys away). **Expect** the run to stop at "must have an authorized key" with nothing changed.
3. Deployment → **Fix** → tick every suggested fix → plan → approve. **Expect** the re-scan near 100.
4. **Patches** → security only → plan. Compare the list with `apt list --upgradable` on the VM. Approve now
   (staging). **Expect** backup, updates, reboot if a kernel was in the list, health checks, verification queued.
5. Mark a server production. Plan patches; as an engineer the approval is refused; as an admin without a window it
   is refused; with a window 10 minutes ahead it waits (status Approved, "Waiting for the window") and starts then.
6. Install agent 1.3 (plan with scope monitoring). After an hour (or `systemctl start launchpad-security-facts`),
   **Expect** live data on the Security card. Bind MariaDB to 0.0.0.0 with ufw off: a critical "Database or Redis
   public" incident within the hour, resolved after the firewall fix.
7. **Security** in the dashboard and the monthly report: the card lists the weakest sites; the report has a
   Security section.

## Phase 18 — App hosting (Vercel-style)

Automated (`backend/tests/test_phase18_hosting.py`, fake Ansible runs):
- [x] Hosting setups: hosting-only servers, kind `hosting`, hosting.yml + steps, no Frappe credentials; kept out of
      the deployments list, verify, restore tests and security scans; Frappe inventories reject the hosting role
- [x] Preflight needs 80/443 free and the hosting Ubuntu list; playbook/role wiring; Dockerfile per platform; secrets no_log
- [x] Apps: prepared server required; name/repo/branch/commands/root dir/domains validated; domain and name clashes;
      port pairs allocated; presets fill defaults; private repo creates the client's deploy key
- [x] Variables: write-only, encrypted, build-time flags, keep-by-blank, removal, .env paste, reserved names
- [x] Deploy: blue/green slots, build vs runtime variables, values masked in logs, release live with its commit,
      second deploy to the other slot, kept images for rollback
- [x] Failed health check: run fails at "Health check", previous release still live
- [x] Rollback reuses a kept image (clone/build skipped); can't roll back to the live release
- [x] Production: deploy waits for an admin, engineers can't approve/change settings/variables/restart; cancel
- [x] Actions: logs (masked), stop/start status, remove with name confirmation and data flag; name/domain/port freed
- [x] Private repo: deploy key passed to the run and masked
- [x] Webhooks: bad signature refused; push deploys only the app's branch with auto-deploy on; production waits;
      ping; PR opened -> preview with parent's variables; synchronize reuses it; closed -> removed; branch preview
- [x] Previews refused on production; add-ons: password, DATABASE_URL injected and never returned
- [x] App facts -> app_down (critical) / app_memory alerts, stale = unknown, stopped = ok; monthly report section
- [x] Agent 1.4.0 sends app facts and watches docker/caddy; facts script parses docker stats

Manual (throwaway Ubuntu 24.04 VM with a public IP and a few DNS names pointing at it; the phase "Done when"):
1. **App hosting → New hosting setup** (client, project, stage Staging, server with role hosting). Run preflight
   (expect ports 80/443 free), **Plan prepare**, approve. **Expect** Docker, Caddy, ufw (22/80/443), timers
   (`systemctl list-timers 'launchpad-*'`), and the agent reporting. A second prepare run changes nothing.
2. Create five apps on the server, each with its own domain: a static site (plain HTML repo), a React/Vite app, a
   Next.js app (with a NEXT_PUBLIC_ variable marked build-time and a secret runtime variable), a Node.js API and a
   Python FastAPI app (`uvicorn main:app --host 0.0.0.0 --port "$PORT"`). Deploy each. **Expect** HTTPS on every
   domain (Caddy certificates), all running side by side (`docker ps`), variable values absent from the run logs,
   and `/srv/launchpad/apps/<app>/secret` files gone except runtime.env (0600).
3. Zero downtime: run `while true; do curl -s -o /dev/null -w "%{http_code}\n" https://<next-domain>; sleep 0.2; done`
   while redeploying the Next.js app. **Expect** only 200s. Then push a commit that breaks start-up and deploy:
   **expect** the run to fail at Health check and the site to keep answering 200 from the old release.
4. Roll back to an earlier release from the history. **Expect** no build, the old commit live.
5. Move the setup to a Production stage. As an engineer, deploy: **expect** "Awaiting approval" and nothing on the
   server; approve as an admin: **expect** the deploy.
6. Logs, stop (visitors get 502, `app_down` stays ok), start, restart. Add PostgreSQL, redeploy, check the app sees
   DATABASE_URL; next morning check `/srv/launchpad/backups/lp-<app>-postgres/`.
7. Webhook on a GitHub repo: push to the branch with Deploy on push on → a deploy run "from webhook". Turn on
   previews (wildcard DNS for the preview domain), open a PR → `pr-<n>-<app>.<preview domain>` serves the branch;
   close the PR → the preview is removed.
8. `docker stop lp-<app>-<slot>` by hand: within ~10 minutes a critical "App … is down" incident; start it again:
   the incident resolves. The Monitoring page shows the Hosted apps card; the monthly report has "Hosted apps".
9. Remove an app with "also delete add-on data": containers, images, volumes, Caddy file and certificates gone.


## Phase 14 — Field sign-off record

Phase 14 adds no code. It runs the "Done when" checks above on real, throwaway servers, in the rounds of
[launch-testing.md](launch-testing.md), and records the result here. Fixes go in as small commits, one role or
file at a time, and the round is run again.

How to record a result: tick the box, then add a line `YYYY-MM-DD, <who>: <what was run> → <result>; run <id>`.
Failures get a line too, with the fix commit once there is one.

### 14.1 Terraform (rounds 2, 11, 12)
- [ ] `terraform validate` for aws, azure and gcp
  - 2026-11-17, Claude: `docker compose exec worker sh /terraform/validate.sh` on the Launchpad host → passed
    for aws, azure and gcp, fmt clean (commit 796b99f). Run it again after any change under `terraform/`.
- [ ] Tier 1 stack applied, used for an install, destroyed (AWS)
- [ ] Tier 2 stack applied, used for an install, destroyed (AWS)
- [ ] Tier 1 stack applied and destroyed on Azure and on GCP
- [ ] After every destroy, the cloud console shows no instances, disks, IPs or networks left behind

Steps: Phase 13 manual steps 2–9 above. Record the stack name, the plan and apply run IDs, and the time
the console was checked.

### 14.2 Tier 1 three times, second run a no-op (rounds 3, 4)
- [ ] Install 1 on a fresh VM (verification all green)
  - 2026-11-19: erplaunchpadtesting.8848digital.com Tier 1 install succeeded and verified, after the
    nginx_ssl fixes 511cf55, e858891 and 6632358. It counts as install 1 only if it ran from the UI on a fresh VM;
    otherwise repeat it.
- [ ] Install 2 on a fresh VM
- [ ] Install 3 on a fresh VM
- [ ] Second install on the same server: "Already up to date" (`noop`)

Steps: Phase 4 "Still to do" 1–4. Destroy and re-apply the stack between installs so each VM is fresh.

### 14.3 Backup to S3 and a restore test (round 6)
- [ ] The install's Backups step leaves files under `s3://<bucket>/<client>/<site>/<date>/`
- [ ] The Backup health card shows the backup as offsite and verified
- [ ] A restore test passes (all `rt_*` checks green) and the live site is unchanged afterwards

Steps: Phase 5 manual 1, then Phase 10 backup intelligence manual steps. Record the bucket and prefix,
not the keys.

### 14.4 A deliberately broken run, fixed and resumed (round 5)
- [ ] Break one step on purpose (for example stop MariaDB, or point a custom app at a branch that doesn't exist)
- [ ] The run stops at that step and shows the log excerpt and a suggested fix
- [ ] After the fix, **Resume** continues from the failed step; earlier steps show as skipped

Steps: Phase 5 manual "broken run". Record both run IDs.

### 14.5 Tier 2 and Tier 3 (rounds 8, 9)
- [ ] Tier 2: installed, verified (MariaDB on the private IP only, 3306 closed to the world), report downloaded
- [ ] Tier 3 with two app servers: installed, verified (NFS sites directory, one scheduler, sticky socket.io),
      report downloaded

Steps: Phase 6 manual steps.

### 14.6 Monitoring and alerts on three servers (round 7)
- [ ] Three servers report to one dashboard with correct CPU, RAM and disk figures (compare with `top`/`df`)
- [ ] An email alert and a Slack alert arrive for a real incident (for example fill the disk past the threshold)
- [ ] The incident resolves when the condition clears

Needs launch-testing step 0.4 first: SMTP details and a Slack webhook for a test channel in **Settings**.

### 14.7 Existing setup (round 10)
- [ ] A Frappe bench installed by hand (not by Launchpad) is registered as an existing setup
- [ ] The read-only scan finds the bench, sites, versions and ports
- [ ] The agent-only install (plan → approval → execute) reports from that server

Steps: docs/existing-setups.md.

When every box in 14.1–14.7 is ticked, tick the Phase 14 items in CLAUDE.md.

## Phase 15 — Site migration onto Launchpad

Automated (`backend/tests/test_phase15_migration.py`, fake Ansible runs of `migration.yml`):
- [x] Playbook order (source backup, target, source cleanup), abort on a failed source backup, role files present;
      root password and keys only in `no_log` tasks; staged dump removed in `always`; key restricted to target IPs
- [x] `lp_migrate.py`: backup file kinds, checksum and missing-file verification
- [x] Create: same client only, not the same site, target installed, target site exists; S3 source needs the
      declared version, a prefix and keys; root password needed when Launchpad doesn't hold it
- [x] Check: downgrade, missing app, two majors up and disk are blockers; one major up is a warning; blocked checks
      can't be approved
- [x] Trial -> final: final refused before a trial; trial with direct transfer (fresh key, target IPs, source
      address), secrets masked in every log, all checks pass, verification queued; final with a count mismatch
      fails; final with matching counts -> migrated, checklist auto items ticked; handover report section
- [x] Failure stops at the failing step (later steps skipped); checksum mismatch fails the transfer step
- [x] Approval: newer check wins, production needs an admin, checks older than 24 h refused, approval audited
      with the plan and production flag; execute refuses without an approval
- [x] Rollback: refused before any migration; source out of maintenance, target in maintenance, status rolled_back
- [x] S3 source with the migration's own keys: stored client-wide (no clash with backup keys), never returned or
      logged; counts check skipped; no final/rollback for S3 sources
- [x] Cutover ticks (manual only, audited), DNS check; exclusive with a running install; delete removes own keys

Manual (two throwaway VMs; the phase "Done when"):
1. VM A: a Frappe v15 site with real-sized data (for example restore a large demo backup, or generate a few
   thousand invoices with a script), installed by hand. Add it as an existing setup and scan it.
2. VM B: a Launchpad Tier 1 v15 install for the same client.
3. **Migrations -> New migration**: target VM B, source VM A, server to server. Run the check: no blockers;
   both sides' versions, apps and counts shown.
4. Approve the trial. Watch the steps. Expect all checks to pass and the verification run green. Sign in on VM B
   with a user from VM A (passwords came with the data). Open a document with an attachment (private file).
5. Check again, approve the final migration. Expect VM A in maintenance mode, counts equal.
6. Tick the manual cutover items; point DNS to VM B, then use **Check DNS**.
7. Rollback: point DNS back, **Roll back to the source**. Expect VM A serving again (maintenance off,
   scheduler resumed) and VM B in maintenance mode.
8. Repeat 3-4 with transfer through S3 (a test bucket), then with an S3 source (upload a backup set by hand).
9. On VM A: `grep launchpad-migration ~frappe/.ssh/authorized_keys` finds nothing; no `lp-migration-*`
   directories remain on either VM.

## Phase 16 — Day-2 operations

Automated (`backend/tests/test_phase16_day2.py`, fake Ansible runs):
- [x] Role wiring: backup before any change, `rescue` with the rollback and a final fail, cleanup in `always`, every task
      with the root or admin password `no_log`; shared-server mode in tier1.yml, resolve_versions, backups, bench
- [x] Git helper on a real repository: records commits, resets moved apps, takes new apps off the bench, strips
      credentials from messages
- [x] Inputs: custom app needs repo + branch, frappe protected, repo URL, sites of the bench, apps on the bench,
      no site_add on Tier 3
- [x] App install: plan (no root password), approval, change, dep.apps updated, verification queued, secrets masked,
      plan can't be approved twice
- [x] Blockers (already installed, local changes) and "Nothing to change" refuse the approval; minor update lists
      the commits per app
- [x] Failure -> automatic rollback: run failed with "Rolled back", failing step failed, rollback step succeeded, apps
      list unchanged; execute refuses without an approval
- [x] Add a site: DNS blocker for SSL, success adds it to extra_sites with its own admin password (encrypted, never
      shown), its certificate on the dashboard with renewal state
- [x] Production needs an admin; maintenance windows: validation, IST math across midnight, admin-only editing (audited),
      approval outside the window waits (eta = next start), refuses after the window, admin override recorded and audited,
      engineers can't override; install approval also waits
- [x] Second bench: host's server and root password, own bench directory, shared-server extravars only on it, preflight
      ports pass with the first bench's ports busy, duplicate directory and bench-of-a-bench refused
- [x] Major upgrade into production refused until the same source passed a trial into a non-production setup on the
      new version; allowed after it
- [x] Renewal states

Manual (one throwaway Tier 1 VM with a v15 install; the phase "Done when"):
1. **Install an app**: plan `hrms`, review, approve. Expect HR on the site and in the deployment's apps.
2. **Minor update**: plan, check the commit list, approve. Expect the site up and `bench version` newer. Then break
   it on purpose (for example install a custom app whose `after_install` raises) and approve: expect the run to fail,
   "Rolled back", the site working with the previous commits (`git -C apps/<app> log -1`), and the backup listed.
3. **Second bench**: on the deployment page, **Second bench on this server**, site `erp16.<domain>`, v16 (on
   Ubuntu 24.04). Preflight (ports pass), plan, approve. Expect `/home/frappe/frappe-bench-v16`, both sites answering,
   two supervisor groups, `crontab -l -u frappe` with `launchpad-backup` and `launchpad-backup-frappe-bench-v16`.
4. **Major upgrade**: migrate the v15 site into the v16 bench (non-production stage) as a trial; then, with a
   production v16 target, the approval is refused until that trial exists. Roll back: the v15 bench still serves.
5. **Add a site** with SSL; then remove an app from a site.
6. **Maintenance window**: mark the stage production, set a window starting in 10 minutes, approve a change: it waits
   ("waits for ..."), then starts in the window. Approve another as admin with "Run now": it starts at once and the
   audit log shows the override.
7. Dashboard: the SSL card lists each site with days left.

## Phase 17 — Access and accounts

Automated (`backend/tests/test_phase17_access.py`):
- [x] TOTP against the RFC 6238 vectors; a used step can't be replayed
- [x] New user and admin password reset: must change password first, everything else 403 with `X-Account-Setup`,
      wrong/same password refused, other sessions signed out
- [x] 2FA login: password then code, the 2FA token isn't a session, replay refused, recovery code works once,
      lockout after too many wrong codes; secret encrypted and never returned
- [x] Admins must set up 2FA before anything else and can't turn it off; engineers can; admin reset signs out
- [x] Admin network allowlist at sign-in and on every request; engineers not limited
- [x] Sessions: list, sign out one, other devices, everywhere; admin signs a user out; logout ends the session;
      tokens without a live session refused; disabling a user signs them out
- [x] Per-client access: unassigned clients, deployments, runs and log streams are 404 and missing from lists;
      assign and unassign take effect at once; engineers' own clients auto-assigned; name/code uniqueness across all
      clients; admin-only endpoints; migration 0020 assigns existing engineers to existing clients
- [x] Google sign-in with a fake Google (signed ID token): success, then-2FA, and refusals (no account, other domain,
      unverified email, wrong audience, wrong state, turned off)

Manual (the phase "Done when", on the Launchpad host):
1. In Google Cloud (8848 Digital's Workspace), create an OAuth client (Web application) with redirect URI
   `https://launchpad.8848digital.com/api/auth/sso/google/callback`; put the ID and secret in `.env` and restart backend.
2. As admin, create a new engineer with a temporary password and assign one client.
3. The engineer signs in with **Sign in with Google** (or the password first, which they must change), turns on 2FA,
   signs out and back in with Google + code. Expect only the assigned client in Clients, Deployments, Runs and
   Monitoring, and a 404 when opening another client's deployment URL.
4. Expect in the audit log: `user.created`, `user.client_access_changed`, `auth.login` with method google and mfa true,
   `user.password_changed` / `user.2fa_enabled`.
5. Optional: set `ADMIN_ALLOWED_CIDRS` to the office IP and check an admin sign-in from elsewhere is refused.

Record: _not run yet_

## Phase 20 — Shield: security centre, exposure scans, DevSecOps

Automated (`backend/tests/test_phase20_shield.py`):
- [x] New country flagged, audited and emailed (admins too for admin accounts); a new network counts without GeoIP
      data; never on the first sign-in or for private addresses; `/auth/me` and `/auth/sign-ins` feed the corner badge
- [x] GeoIP lookups are local and survive missing files; the monthly download falls back to last month and never
      replaces a file with an older one
- [x] Real client IP only from trusted proxies (uvicorn's middleware with the production `FORWARDED_ALLOW_IPS`):
      a spoofed `X-Forwarded-For` doesn't change the address
- [x] IP/hostname lookup: reverse DNS, provider from the ASN, registered servers, audited; junk refused
- [x] Scope guard: registered servers and admin-recorded scope only (with authorisation), re-checked when the worker
      runs; arbitrary, private and loopback addresses refused and audited; hostnames in the scope work
- [x] nmap XML parsed; MariaDB/Redis critical with the hardening tags, gunicorn high, expected ports ignored,
      certificate expiry; changes since the last scan; incidents open and resolve; fixed nmap arguments
- [x] Rate limit, one scan per IP at a time, schedules (off/daily/weekly/monthly), per-client access
- [x] Normaliser: every scanner's report, secrets never copied, stable fingerprints, standard library only
- [x] Hosted-app deploy with checks: a critical finding doesn't block, results stored with the commit, SBOM download,
      per-app switch; suppressions (reason, expiry, admin for critical) carry over to the next deploy; commit status to
      GitHub; DAST automatic after a non-production deploy and admin-only on production
- [x] Custom Frappe apps checked on the worker when a plan starts (clone deleted, private repo needs the deploy key,
      bad branch names refused); Terraform checked before plan
- [x] Overview, client score, daily snapshot, internal and customer reports (no IPs in the customer copy), monthly
      report section; sign-in activity (admins: everyone, engineers: themselves)
- [x] Scanner images pinned and in step with the Dockerfile and requirements; check tasks can't fail a deploy

Manual (the phase "Done when", needs a throwaway VM and a test repo):
1. Header: the badge shows your public IP and place (after the worker has downloaded the GeoIP files, a minute after
   it starts) and your last sign-in. Sign in from a different country (VPN): expect an `auth.new_location` entry, the
   email, and the sign-in flagged on **Shield → Sign-ins**.
2. Exposure: on a throwaway Tier 1 VM registered under a test client, open MariaDB and Redis to the world
   (`bind-address = 0.0.0.0`, `ufw allow 3306,6379`). **Shield → Exposure → Scan** (top 1000). Expect 3306 and 6379
   critical, an incident each, and a **Fix** button. Fix (plan -> approve), scan again: expect a pass, "closed: 3306,
   6379", and the incidents resolved.
3. Scan an IP outside every client's scope (e.g. a public DNS resolver): expect a refusal and `shield.scan_refused`.
4. DevSecOps: a test repo with a planted fake AWS key and an old vulnerable dependency (e.g. `lodash@4.17.15`)
   deployed through App hosting. Expect both as critical/high on the deploy page and on **Shield → Code checks**, the
   deploy still live, and an SBOM to download. Remove the key and upgrade, redeploy: both clear.
5. Expect all of it on the **Shield** overview and in the client's security report (customer PDF without IPs).

Record: _not run yet_

## Phase 21 — Client portal: self-service site launch

Automated (`backend/tests/test_phase21_portal.py`):
- [x] Client users reach only `/api/portal/` (and their own account): clients, deployments, runs, policies, users,
      incidents and the staff retry endpoint are 403; staff can't use the portal API
- [x] Tenant isolation: another client's admin gets 404 for every request, site and policy, and an empty dashboard
- [x] Launch policy: apps must be on the bench, a domain or custom domains required, wildcard DNS checked, every save a
      new revision and approval; production needs an admin; unfinished installs refused
- [x] Launch: plan -> change approved by the policy (approver, approval time, revision recorded on the run) -> site
      recorded; the set-password key reaches Ansible but no stored result, log or request; audit trail
- [x] Refusals: app outside the policy, bad names, other parent domains, taken names, quota; custom domain DNS
      instructions; viewers can't act
- [x] A failed launch rolls back, tells the client the team was notified, raises a critical incident; an engineer's
      retry succeeds, closes the old request and resolves the incident; a DNS problem is the client's to fix (no
      incident)
- [x] Delete (typed confirmation, launched sites only), add an app (launched sites, allowed apps), back up now;
      disabled in the policy -> refused; a disabled approver stops launches
- [x] Production waits for the maintenance window
- [x] Uptime checks, probe usage (users, storage) ingested, dashboard data
- [x] Day-2 role: drop-site with the folder kept and moved back on rollback, first-user task, every task that sees a
      secret has `no_log`; the first-user script makes Frappe use Launchpad's key

Manual (the phase "Done when", needs a throwaway Tier 1 VM and a test domain with a wildcard record):
1. Install Tier 1 on the VM (staging). Add `*.sites.<test domain>` -> the VM's IP.
2. On the deployment, approve a launch policy: parent domain `sites.<test domain>`, apps erpnext, 3 sites, custom
   domains on. On the client page add a portal admin. Set SMTP in Settings (alert notifications).
3. Sign in as the portal admin in a private window: password change, 2FA. Expect only **Your websites** and **People**;
   `/clients` and a deployment URL bounce back to `/portal`.
4. Launch `hr` with ERPNext. Expect the progress bar, ready within 10 minutes, the email with a working set-password
   link, the setup wizard on first sign-in. Time it.
5. Launch a custom domain (A record to the VM first). Expect SSL on both.
6. Try a fourth site (quota), an app outside the policy, and a name already taken: clear refusals.
7. Break a launch on purpose (e.g. stop MariaDB just after the plan): expect "Our team has been notified", an incident,
   and a rolled-back site. Start MariaDB, **Retry** on the deployment card: success, incident resolved.
8. Add HRMS to `hr`, back it up now, delete it (typed confirmation). Expect the folder in `lp-deleted-sites`.
9. Sign in as another client's portal admin: none of the above is visible.
10. A day later: uptime, SSL days, last backup and user counts on the dashboard (users need the 1.3.0 probe: rerun the
    monitoring plan).

Record: _not run yet_
