# Launchpad: user guide and test walkthrough

This guide walks through Launchpad in the browser, in the order a real client setup uses it. Follow it
from top to bottom to test the whole flow. Each step says **what to do** and **what you should see**.
If you see something else, note the step number and the page, and report it.

> **Use throwaway servers only.** Never point Launchpad at a client's real server while testing.
> Use cheap cloud VMs or local Multipass/Vagrant VMs that you can delete afterwards.

---

## 0. Before you start

You need:

| What | Details |
|---|---|
| Launchpad URL | <https://launchpad.8848digital.com>, or <http://localhost:3000> on your own machine (see README) |
| An account | An admin creates it for you (section 1). Testing approvals on production needs a second, admin account. |
| Test VMs | Ubuntu 22.04 or 24.04, **at least 2 GB RAM, 24 GB disk, 1 vCPU** (4 GB RAM recommended). Tier 1 needs 1 VM, Tier 2 needs 2, Tier 3 needs 3 or more on one private network. |
| SSH access to the VMs | A user with passwordless `sudo` (for example `ubuntu`). You will add Launchpad's key to it. |
| A domain (optional) | A DNS name pointing to the VM's public IP if you want to test SSL. Without one, turn SSL off. |
| S3 bucket + keys (optional) | Only to test offsite backups. |

Roles:

- **Engineer**: creates clients and deployments, runs preflight, plans and installs on non-production servers.
- **Admin**: everything an engineer can do, plus Users, Settings, Audit log, and approving anything on production.

---

## 1. Sign in and create users (admin)

1. Open Launchpad. You land on the login page. Sign in with the admin email and password.
   - **Expect:** the Dashboard, with your name and the role `ADMIN` in the sidebar.
   - Try a wrong password first: **expect** "Invalid email or password".
2. In the sidebar, click **Users** (admins only).
3. Under **Add a user**, enter a full name, email, a password of **12+ characters**, and a role. Click **Add user**.
   - **Expect:** the user appears in the list below with "Last login: never".
   - Try an email that already exists: **expect** "A user with this email already exists".
   - Try an 11-character password: the button stays disabled.
4. Create at least one **Engineer** for testing. Give them their password in person or over chat, not email.
5. In the list you can also:
   - **Change role** with the drop-down (Engineer / Admin).
   - **Reset password**: enter a new one and click **Save password**.
   - **Disable**: the user is signed out immediately and can't log in. **Enable** brings them back.
   - **Expect:** you can't disable yourself, and the last active admin can't be demoted or disabled
     ("Cannot remove the last active admin").
6. Sign out, then sign in as the engineer.
   - **Expect:** no Users, Settings or Audit log in the sidebar. Opening `/users` directly says "Admins only".

### 1a. Your account, two-factor sign-in and client access (Phase 17)

1. **First sign-in of a new user:** they sign in with the temporary password and land on **Your account**, which asks
   them to choose their own password. Nothing else opens until they do.
2. **Admins must turn on two-factor sign-in.** On **Your account**, click **Set up two-factor sign-in**, scan the QR
   code with an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password), type the 6-digit code and
   click **Turn on**. **Save the ten recovery codes** shown once: each signs you in one time if you lose your phone.
   Engineers can turn it on the same way (recommended).
3. **Signing in with 2FA:** after the password (or Google), enter the code from the app. Five wrong codes lock the step
   for 15 minutes.
4. **Sign in with Google:** when an admin has set it up, the login page shows **Sign in with Google**. Use your
   company account. It works only for users that already exist in Launchpad.
5. **Where you're signed in:** **Your account** lists your sessions (device, IP, when). **Sign out** one, **Sign out
   other devices**, or **Sign out everywhere**. Changing your password signs out your other devices.
6. **Admins, on the Users page:**
   - **Clients**: tick the clients an engineer may see, then **Save access**. Engineers see only those, plus clients
     they create. Admins always see every client.
   - **Reset password**: they're signed out and must choose a new one at next sign-in.
   - **Reset 2FA** (lost phone) and **Sign out** (every device).
   - Every change appears in the **Audit log**.

---

## 2. Create a client

1. **Clients → New client**. Enter the name (for example "Acme Test"). The code fills itself in.
2. Open the client.
   - **Expect:** an **SSH access** panel with a public key (`ssh-ed25519 …`) and a **Copy** button.
     Launchpad made this key for the client. Nobody uploads a private key.
3. On **each** test VM, add the key for your SSH user (the panel shows the exact commands):

   ```bash
   mkdir -p ~/.ssh && chmod 700 ~/.ssh
   echo '<paste the public key>' >> ~/.ssh/authorized_keys
   chmod 600 ~/.ssh/authorized_keys
   ```
4. Optional: on the client page, create a **Project**. It gets the stages Production, UAT, Staging and
   Development. Runs on a **Production** stage need an admin to approve.

---

## 3. (Optional) Size the client and compare cloud costs

Skip this section if you already know the tier and server sizes.

1. **Sizing → New intake**. Pick the client, then fill in users, concurrent users, modules,
   integrations, background jobs, data volume and growth.
   - With an Anthropic key set in **Settings**, paste client notes or an email and click
     **Draft with Claude**. The fields fill in, and anything it couldn't find is listed. Check every field.
2. **Save intake**.
   - **Expect:** a recommended tier with reasons, and server sizes (vCPU / RAM / disk) for Tiers 1–3.
3. **Cloud costs**: pick the intake.
   - **Expect:** a monthly cost per provider (AWS, Azure, GCP, DigitalOcean, Hetzner) per tier, with the
     cheapest marked. Click **Refresh prices** if a catalog is empty. Download CSV or Markdown to share.
4. From the intake, click **Create Tier N deployment**: the wizard (section 4) opens already filled in.

---

## 4. Create a deployment (the wizard)

**Deployments → New deployment** (or the **New deployment** button at the top of the sidebar).

**Step 1: Site**
- Client, deployment name, site name (for example `erp.acme.example`), Frappe version, apps
  (ERPNext, HRMS, or a custom app with repo URL and branch), SSL on/off, backup settings.
- Turn **SSL off** unless the site name already points to the VM in DNS.
- **Test:** leave the site name empty and click Continue. **Expect** "Required" and you stay on the step.

**Step 2: Tier**
- Pick Tier 1, 2 or 3. The diagram changes for each.
  - Tier 1: everything on one server.
  - Tier 2: app server + separate database server.
  - Tier 3: web/proxy server + one or more app servers + database server.

**Step 3: Servers**
- Fill in one card per server (hostname, public IP, private IP, SSH user, vCPU, RAM, disk, environment),
  **or** download the template for your tier, fill it in, and upload it (YAML or CSV).
- **Tests (these should be rejected or warned):**
  - 1 GB RAM: **expect** an error that every server needs at least 2 GB. 2–3 GB: a warning only.
  - Tier 2/3 server without a private IP: **expect** "needs a private IP".
  - Wrong number of servers for the tier: **expect** a message naming the expected layout.
- Click **Review → Save**. **Expect** the deployment page with status **Validated**.

---

## 5. Preflight (read-only checks)

1. On the deployment page, click **Run preflight**. You go to the run page, which updates by itself.
2. **Expect** one line per check per server, each pass / warn / fail with a reason:
   SSH reachable, OS version, sudo, CPU, RAM, disk, required ports free, private network (Tier 2/3),
   DNS for the site name (if SSL is on).
3. If something fails, fix it on the VM and click **Run again**.
4. **Test:** remove the key from a VM's `authorized_keys` and run preflight again. **Expect** SSH to fail
   with a hint to add the client's public key. Put the key back.
5. When everything passes, the deployment status becomes **Preflight passed**.

---

## 6. Plan, approve, install

1. On the deployment page, click **Create plan**. This is a dry run (`--check --diff`): nothing changes
   on the server.
   - **Expect:** the steps (common, MariaDB, Redis, bench, site, nginx/SSL, supervisor, backups,
     monitoring) and the changes each one would make. Status becomes **Planned**.
2. Read the plan, then click **Approve & install**.
   - **Expect:** your name and the time recorded as the approver. The install starts.
   - On a **Production** server or stage, an engineer can't approve: an admin must.
3. Watch the run page:
   - Steps turn green one by one, and the log streams live.
   - **Expect:** no password or key ever appears in the log (they show as `********`).
4. When it finishes, status is **Live**, and verification starts by itself (section 7).
5. Open the site at `http://<site name>` (or `https://` with SSL). The Frappe login page loads.
6. **Idempotency test:** create a plan and install again on the same server.
   **Expect** "Already up to date" (nothing changed).

**Administrator password:** it's never shown in the UI. An admin gets it on the Launchpad host
(the request is recorded in the audit log):

```bash
docker compose -f docker-compose.prod.yml exec backend python -m app.cli reveal-secret <site> site_admin_password <your-name>
```

---

## 7. Verification

Runs automatically after a successful install. You can also click **Verify site** on the deployment page.

**Expect** each of these to pass: site loads, certificate (if SSL), login works, gunicorn / workers /
scheduler / socket.io running, Redis reachable, database reachable, backup status, monitoring.

If a bench process is down, the run page offers **Repair**, which restarts it with your approval.

---

## 8. Test a failure and resume

1. On a **fresh** VM, break something on purpose before installing, for example:

   ```bash
   sudo apt-get install -y mariadb-server
   sudo systemctl stop mariadb
   sudo chattr +i /etc/mysql/mariadb.conf.d/50-server.cnf
   ```
2. Preflight, plan, approve and install.
   - **Expect:** the run stops at the MariaDB step, shows "Failed at step N", a log excerpt and a
     suggested fix. Later steps stay pending.
3. Undo the cause: `sudo chattr -i /etc/mysql/mariadb.conf.d/50-server.cnf`.
4. Click **Resume** and approve.
   - **Expect:** earlier steps are skipped, the install continues from MariaDB and finishes.

---

## 9. Handover report

1. **Reports → the site**.
2. **Expect:** servers, versions, verification results, backups, monitoring, and **references** to
   credentials (where they are kept), never the passwords themselves.
3. Download **Markdown** and **PDF**. Open both and check there is no password or key in them.

---

## 10. Monitoring, alerts and incidents

1. On an installed deployment, open **Monitoring** and click **Install / update agent**. It shows a plan
   with only the monitoring step. Approve it.
2. Within about a minute, **Monitoring** shows the server **Online** with CPU, memory, disk and services.
   Compare with `top`, `free -m` and `df -h /` on the VM.
3. Within about 5 minutes, the site shows its Frappe/ERPNext versions, workers, scheduler and backups.
4. **Alert tests** (one at a time):
   - `sudo systemctl stop redis-server` for 4 minutes: a "redis down" incident opens under **Incidents**.
     Start it again: the incident resolves.
   - `bench --site <site> disable-scheduler`: a Scheduler incident opens within 5–10 minutes. Re-enable it.
   - `sudo systemctl stop launchpad-agent` for 16 minutes: "Agent not reporting" opens.
5. Open an incident: **Acknowledge** it, add a note, then check the timeline.
6. Admin: **Settings → Alert notifications**, enter email (SMTP) and/or a Slack webhook, then
   **Monitoring → Alert rules → Send a test**. **Expect** the test message to arrive.

---

## 11. Backups and restore test (optional, needs S3)

1. Create a deployment with backups on and an S3 bucket, region and keys.
2. After install, check `s3://<bucket>/<client>/<site>/<today>/` has the files.
3. On the server page under **Monitoring**, backups show age, size, **Verified** (integrity) and **In S3**.
4. Start a **Restore test** for the site. **Expect** it to restore the latest backup into a temporary
   site, check it, and remove it.

---

## 12. Existing client setups (monitor only)

For a site that's already running somewhere. Launchpad changes nothing except adding its agent.

1. Add the client's public key to the server (section 2).
2. **Existing setups → Add existing setup**: client, project, stage, servers and their roles.
3. **Run scan**. **Expect** each bench, its sites, apps, versions and ports, read-only.
4. **Plan the agent install** → **Review plan & approve**. The server appears on **Monitoring**.

Details: [existing-setups.md](existing-setups.md).

---

## 13. Build servers in the client's cloud (Terraform, optional)

Needs a throwaway AWS, Azure or GCP account. Set it up first with [cloud-accounts.md](cloud-accounts.md).

1. **Infrastructure → Cloud accounts**: add the account (credential and state bucket).
2. **Infrastructure → New stack**: tier, servers, instance types (or start from a sizing intake).
3. **Plan**: **expect** the list of resources to create. **Approve & apply**: the servers come up and
   their IPs appear.
4. **Create the deployment** from the stack: the wizard is filled in with the servers and IPs.
   Continue with sections 5–7.
5. Clean up: as admin, **Plan destroy** → **Approve destroy**. Everything is removed from the cloud account.

---

## 14. AI incident investigation (needs an Anthropic API key)

Admin: **Settings → AI (Claude)**, set the Anthropic API key.

1. Open an incident (section 10 shows how to cause one). In **AI investigation**, click **Investigate**.
2. **Expect** within about a minute: a short summary, the impact, probable causes with a confidence each,
   and recommendations. Each one cites evidence numbers (E1, E2…); click one to see the data it rests on.
   "N of M claims backed by evidence" should be close to M of M.
3. Rate the answer and individual causes **Right / Partly / Wrong**, and leave a comment.
4. If a recommendation shows **Prepare plan**, click it. **Expect** a dry-run plan on a run page and a
   "Fix prepared" entry on the timeline. Nothing changes on the server until someone approves that plan
   (an admin on production).

---

## 15. Cost optimisation and the monthly report

1. Admin: **Cloud costs → Price lists you maintain**, add Contabo (or your bare-metal costs) if the client
   uses them. Other clouds come from their pricing APIs (**Refresh prices**).
2. **Optimization**: pick the client, and for each server set where it's hosted and what it costs.
   **Expect** findings (oversized, idle, undersized) from the monitoring agent's last 30 days, a right-sized
   spec, savings, and the whole environment priced on each provider.
3. **Monthly reports**: pick the client and a month. **Expect** coverage, incidents and response times,
   backups, utilisation against the month before, a disk forecast, changes, costs and recommendations.
   **Download the PDF**: this is what goes to the client.

## 15a. Security scan

1. On a deployment (or existing setup), **Security scan → Run security scan**. It only reads: SSH, firewall,
   open ports, pending updates, accounts and sudo, Redis/MariaDB exposure, Frappe settings (developer mode,
   2FA, login lockout, password policy, session expiry, signup, backup encryption), known vulnerabilities in
   the bench's Python packages, and the site's HTTPS.
2. **Expect** a score (0-100) and grade (A-F), and findings sorted most severe first. Open a finding to see
   how to fix it. One-click fixes come in Phase 19B; until then, fix by hand or with a patch run.
3. **Shield → Servers & sites** lists every deployment with its last score, worst first.
4. Download the report: **Report (PDF)** for the team, **Client version** (no IP addresses) for the client.
5. The vulnerability lookup sends only package names and versions to OSV.dev, and reads Frappe/ERPNext
   release tags from GitHub. Set `SECURITY_ONLINE_CHECKS=false` to skip both.
6. **Fix**: on a finding, **Plan fix**; or on the Security card, **Fix** and tick several. The plan shows what would
   change and what people will notice. **Approve** to apply (admin on production). A new scan follows.
7. **Patches**: on the Security card, pick security-only or all, and plan. Check the package list per server and
   the estimate. Approve now (non-production) or for a downtime window (required on production, admin only). The
   run backs up the site, updates one server at a time, reboots if needed, checks the site, then verifies.
8. **Live**: with the monitoring agent 1.3+, the card shows each server's pending security updates, reboot needed
   and failed logins every hour, and the certificate's days left (checked daily). Alerts for these appear under
   **Incidents** (rules in **Monitoring → Alert rules**, group Security). Scans run on their own every 7 days
   (client setting "Scan every (days)"); non-production automatic security updates are a client setting too.

## 15e. Shield: security centre (Phase 20)

Everything security-related is under **Shield** in the sidebar.

1. **Corner badge**: the header shows the public IP you're signed in from, where it is, and your last sign-in. Click
   it for your recent sign-ins. A sign-in from a new country is emailed to you (and to the admins, for admin
   accounts). Didn't recognise one? **Your account → Sign out everywhere**, then change your password.
2. **Overview**: one score per client (0-100), the worst findings across every client with **Fix** where a tested
   hardening fix exists, the 90-day trend, and the security report per client (**Customer PDF** has no IP addresses).
3. **Servers & sites**: the security scans from section 15a.
4. **Exposure**: pick a client, then **Scan** one of its servers (top 100, top 1000 or all ports). Only the client's
   registered servers can be scanned, plus addresses an admin adds under **Add to the scan scope** with the
   authorisation (who allowed it, ticket or email). Anything else is refused. Open a scan for its ports, findings
   (an open database or Redis is critical) and what changed since the last scan. Set **Scheduled scans** to daily,
   weekly or monthly: a newly opened unexpected port raises an incident.
5. **Code checks**: every hosted-app deploy checks the code (secrets, code, dependencies, Dockerfile) before the build
   and the image after it, with an SBOM to download. Custom Frappe apps are checked when an install or app change is
   planned, and generated Terraform before each plan. Findings never block anything. Open a check to see file and
   line (a secret's value is never shown) and the fix; **Suppress** what you accept, with a reason and an expiry
   (critical ones: admins). To see results on GitHub/GitLab commits, save a token under **Report checks to GitHub /
   GitLab**. On an app, **Checks** shows its latest results, and **Run DAST scan** runs a passive scan of the live URL
   (automatic after non-production deploys when "Passive DAST after deploys" is on in the app's settings).
6. **Sign-ins**: admins see every account's sign-ins and failed attempts with locations; engineers see their own.
7. **IP lookup**: who an IP or hostname belongs to (DNS, location, owner, cloud provider) and whether it's one of
   our servers.

---

## 15f. Client portal: the client launches their own websites (Phase 21)

After you've installed a client's bench, the client's own admin can launch Frappe websites on it from Launchpad,
without an engineer.

**Set it up (engineer; an admin on production):**
1. On the client's page, **Client portal accounts → Add**: name, email, first password, role **Portal admin** (can
   launch, add apps, delete launched sites, back up) or **Viewer** (dashboard only). Share the password safely; they
   change it at first sign-in, and portal admins must turn on two-factor sign-in.
2. Ask the client (or do it in their DNS) for a **wildcard record**: `*.sites.clientdomain.com` → the bench's public
   IP. A name under it works at once, without a DNS change per site.
3. On the deployment page, **Client portal**: the name the client sees, the parent domain(s) (`sites.clientdomain.com`),
   which bench apps they may pick, the most sites they may add, the free disk to keep, and whether custom domains,
   adding apps and deleting sites are allowed. On production: changes wait for the client's maintenance window unless
   you turn on **Run any time** (admin). **Approve launch policy** records you as the approver. Every change is a new
   approval. If you're disabled later (or demoted, on production), launches stop until someone approves again.

**What the client does:** signs in at the same address and lands on **Your websites**: each site's status, 30-day
uptime, SSL days left, last backup, users and storage. **Launch a website** is three steps (address, apps, first user).
It's usually ready in 5-10 minutes. The first user gets an email (from the alert SMTP settings) with a link to choose
their password. On launched sites they can **Add app**, **Delete** (type the address; a backup is taken first and the
folder is kept on the server in `lp-deleted-sites`) and **Back up now** on any site. The monthly and security reports
are downloadable. They never see servers, IPs (except where to point a custom domain), keys, runs or logs.

**When something fails:** the client sees "Our team has been notified". An incident opens (rule "Client portal request
failed"). On the deployment's **Client portal** card, open the plan or run, fix the cause, then **Retry** (same policy
approval) or **Close**. Closing or a successful retry resolves the incident.

---

## 15b. App hosting (Vercel-style)

For a client's web apps that aren't Frappe: static sites, React, Next.js, Node.js or Python APIs, or anything
with a Dockerfile. They run on separate **hosting servers**, never on a Frappe server.

1. **App hosting → New hosting setup**: client, project, stage, and the server(s) (Ubuntu 22.04/24.04 with the
   client's SSH key, like any other server). You can fill the servers from an applied Terraform stack.
2. On the setup page: **Run preflight**, then **Plan prepare** and approve it. This installs Docker, Caddy
   (automatic HTTPS), the firewall and the Launchpad agent.
3. **New app**: name, platform, git repo and branch, domain(s). The platform fills sensible build/start commands;
   change them if your repo needs it. Python needs a start command that listens on `$PORT`. For a private repo use
   the `git@…` URL and add the client's deploy key (Git tab) to the repo as a read-only deploy key.
4. Point each domain's DNS (A record) at the server before the first deploy, so Caddy can get the certificate.
5. **Variables**: add them one by one or paste a `.env`. Values can't be read back after saving. Tick
   **build-time** for values the build needs (NEXT_PUBLIC_*, VITE_*); they end up in the built files, so never use
   build-time for secrets. Variable changes apply at the next deploy.
6. **Deploy**. The new release starts next to the live one and only takes traffic once its health check passes;
   if it fails, the old one keeps running. The history keeps the last 5 releases: **Roll back** switches to one
   without rebuilding.
7. On a **Production** stage, deploys wait for an admin's approval, and restart/stop/settings/variables are
   admin-only.
8. **Logs / Restart / Stop / Start**, and **Remove** (type the app's name; tick "also delete add-on data" to drop
   databases too).
9. **Add-ons**: PostgreSQL or Redis for the app (DATABASE_URL / REDIS_URL), backed up daily on the server.
10. **Git & previews**: set up the webhook (copy the secret when shown) for deploy on push and pull-request
    previews (needs a wildcard DNS record for the preview domain; non-production stages only).
11. Health and memory alerts for apps appear under **Incidents** (group Hosting in Alert rules), and on the
    Monitoring page. The monthly report has a Hosted apps section, and hosting server costs count in it.

## 15c. Move a client's site onto Launchpad (migration)

Use this when a client already runs a site somewhere else and wants it on a setup Launchpad built.

1. Install the target first (sections 4-7), with the same apps as the client's site. If the client's current
   server is reachable, add it as an existing setup and scan it (section 12). Otherwise ask the client to put a
   backup set (database, files, private files, site config) in their S3 bucket.
2. **Migrations -> New migration**: pick the target, then the source. "Server to server" lets the target pull the
   backup over SSH with a temporary key (port 22 on the source must accept the target). "Through S3" uses the
   client's bucket. Backups never pass through Launchpad.
3. **Run check**. Fix any blocker it lists (for example add a missing app to the target), then check again.
4. **Approve trial migration**. The client keeps working on the old server. When it finishes, sign in on the target
   and test the key workflows. Record counts of the main document types are compared for you.
5. Agree a downtime window with the client, tick "Users told", then **Approve final migration**: the old site
   goes into maintenance mode, a final backup is restored, and the counts must match exactly.
6. Switch DNS to the target, use **Check DNS**, confirm SSL, and tick the rest of the checklist.
7. If something is wrong: point DNS back and use **Roll back to the source**. The old site comes back with all
   data up to the final backup.

Production on either side needs an admin to approve. The migration and its checks appear in the handover report.

## 15d. Changes after go-live (day-2)

On an installed deployment, **Changes after go-live** offers: install an app, update an app, remove an app, add a
site, and a minor update (bench update). Each one:

1. **Plan the change**. Launchpad reads the bench and shows exactly what would change (for an update: the new commits
   of each app). Nothing changes yet.
2. **Approve**. Production needs an admin. If the client has maintenance windows (client page), a production change
   waits for the next window; an admin can tick "Run now" to override (recorded in the audit log).
3. The change runs with a **backup first**. If anything fails, Launchpad **rolls back by itself** (code, databases,
   assets) and the run shows where it failed.

**Second bench on this server** (Tier 1): creates a new deployment for another bench on the same server, for
example a v16 bench next to v15. Run its preflight, plan and install as usual.

**Major upgrade** (for example v15 to v16): build a bench on the new version (a new deployment, or a second bench),
then use **Migrations** to move the site there. Do it first into a non-production copy: production upgrades are
refused until that trial has passed.

**Maintenance windows** (client page, admin): weekly windows in the client's time zone, for example Saturday 22:00
for 4 hours.

## 16. Audit log (admin)

**Audit log** in the sidebar. **Expect** entries for: logins (including failed ones), users created and
changed, runs started, approvals, resumes, secret access, and report downloads. No entry contains a
password or key. As an engineer, the page is refused.

---

## Quick checklist

| # | Test | Pass? |
|---|---|---|
| 1 | Admin login; wrong password rejected | |
| 1 | Create engineer; change role; reset password; disable/enable; last admin protected | |
| 1 | Engineer can't see Users / Settings / Audit log | |
| 2 | Client created; public key shown and added to the VM | |
| 4 | Invalid inventories rejected with clear messages; valid one saved as Validated | |
| 5 | Preflight passes; missing key shows the SSH hint | |
| 6 | Plan → approve → install succeeds; site loads; second install is "Already up to date" | |
| 6 | Engineer can't approve on production | |
| 6 | No secrets in the live log | |
| 7 | Verification all green | |
| 8 | Broken run shows the failing step; Resume completes it | |
| 9 | Report correct; Markdown/PDF contain no passwords | |
| 10 | Agent online; Redis-down and scheduler incidents open and resolve; test notification arrives | |
| 11 | Backup in S3; restore test passes | |
| 14 | AI investigation cites evidence; rating saved; prepared fix is a plan awaiting approval | |
| 15 | Optimisation uses agent data; Contabo/bare-metal prices used; monthly report PDF downloads | |
| 16 | Audit log shows all the above | |

## Reporting a problem

Include: the page and step number from this guide, what you expected, what you saw, the run ID (from
the run page URL), and the downloaded run log (**Download** on the run page). Don't paste passwords.
