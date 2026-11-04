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
6. Click **Sign out**. You're back on `/login`, and visiting `/` redirects to login.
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
