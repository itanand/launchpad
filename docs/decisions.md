# Decisions and company standards

Record design choices and confirmed company standards here. "Open" items must be
answered by 8848 Digital before the phase that needs them.

## Company standards (target servers)

| Topic | Status | Decision | Needed by |
|-------|--------|----------|-----------|
| Supported OS / versions | **Open** | — | Phase 3 (preflight) |
| SSH user for automation | **Open** | — | Phase 3 |
| Frappe system user name (e.g. `frappe`) | **Open** | — | Phase 4 |
| Bench directory path (e.g. `/home/frappe/frappe-bench`) | **Open** | — | Phase 4 |
| Supported `frappe_version` list | **Open** | — | Phase 2 (wizard) |
| Ports exposed / internal (SSH, HTTP/S, MariaDB, Redis) | **Open** | — | Phase 3 |
| SSL provider (Let's Encrypt via certbot?) | **Open** | — | Phase 4 |
| Minimum resources per tier/role (vCPU, RAM, disk) | **Open** | — | Phase 2 (validation) |
| Backup target (S3 / S3-compatible / other) and retention | **Open** | — | Phase 5 |
| Monitoring stack | **Open** | — | Phase 5 |
| Server / hostname naming convention | **Open** | — | Phase 2 |
| Tier 3 shared files: NFS or S3 | **Open** | — | Phase 6 |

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
