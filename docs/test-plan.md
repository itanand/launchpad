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
