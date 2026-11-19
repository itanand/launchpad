# Frappe Launchpad

Internal platform for 8848 Digital LLP that automates Frappe/ERPNext server setup for
client implementations. See [CLAUDE.md](CLAUDE.md) for the full spec and phase plan,
and [docs/decisions.md](docs/decisions.md) for design choices and company standards.

**Status:** Phases 1–9 built and unit-tested (deployment flow for Tiers 1–3, verification, backups,
monitoring, handover reports, sizing, cloud cost comparison, cost optimization). The VM sign-offs
listed under each phase's "Done when" in CLAUDE.md are still to do: see docs/test-plan.md.

## Prerequisites

- Docker Desktop (or Docker Engine) with Compose v2
- For working outside Docker: Python 3.11+ and Node.js 22+

## Local setup (Docker)

1. **Create `.env`** from the template and fill in the blanks:

   ```bash
   cp .env.example .env
   ```

   Generate the required secrets:

   ```bash
   # POSTGRES_PASSWORD
   python -c "import secrets; print(secrets.token_urlsafe(24))"
   # JWT_SECRET_KEY
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   # SECRETS_ENCRYPTION_KEY (needs `pip install cryptography`)
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Set `FIRST_ADMIN_EMAIL` and `FIRST_ADMIN_PASSWORD` (12+ characters). On startup, the
   backend creates this admin **only if no admin exists yet**.

   > Back up `SECRETS_ENCRYPTION_KEY`. Without it, stored secrets (SSH keys, DB passwords)
   > can't be decrypted.

2. **Start everything:**

   ```bash
   docker compose up --build
   ```

   This starts `postgres`, `redis`, `backend` (runs `alembic upgrade head`, creates the
   first admin, then starts the API), `worker` (Celery), `beat` (daily pricing refresh) and `frontend`.

   Optional integrations, all in `.env`: `ANTHROPIC_API_KEY` (draft intakes from client notes),
   the pricing API credentials (`AWS_PRICING_*`, `GCP_BILLING_API_KEY`, `DIGITALOCEAN_TOKEN`,
   `HCLOUD_TOKEN`; Azure needs none) and `MONITORING_SCRAPE_IPS`. These can also be set in the UI:
   **Settings** (admins, for all clients) or a client's page (that client only). A client's own value
   wins, then the all-clients value, then `.env`.

3. **Log in** at <http://localhost:3000> with the first admin's credentials.

| Service    | URL                                   |
|------------|---------------------------------------|
| Frontend   | http://localhost:3000                 |
| API        | http://localhost:8000/api             |
| API docs   | http://localhost:8000/api/docs        |
| Postgres   | localhost:5432 (bound to 127.0.0.1)   |
| Redis      | localhost:6379 (bound to 127.0.0.1)   |

## Common commands

```bash
# start everything
docker compose up --build

# backend tests
docker compose exec backend pytest

# migrations
docker compose exec backend alembic upgrade head
docker compose exec backend alembic revision --autogenerate -m "describe change"

# create the first admin manually (if FIRST_ADMIN_* was empty at startup)
docker compose exec backend python -m app.cli ensure-admin

# check the Celery worker is alive
docker compose exec worker celery -A app.workers.celery_app call launchpad.ping

# frontend dev
cd frontend && npm run dev
```

## Users and roles

- `admin`: everything, plus user management, the audit log, and approving (or resuming)
  runs on servers marked `production`.
- `engineer`: creates clients and deployments, runs preflight, plan and execute.

Admins manage users on the **Users** page (sidebar, admins only): add a user with a name, email,
password (12+ characters) and role; change a role; reset a password; disable or re-enable an account.
Disabling signs the user out at once. The last active admin can't be demoted or disabled. Every
change is in the audit log.

The same works through the API:

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/auth/login -H 'Content-Type: application/json'   -d '{"email":"<admin email>","password":"<admin password>"}' | python -c "import sys,json;print(json.load(sys.stdin)['access_token'])")
curl -X POST localhost:8000/api/users -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json'   -d '{"email":"jane@8848digital.com","full_name":"Jane","password":"at-least-12-chars","role":"engineer"}'
```

## Deploying to a server (single host, production-style)

`docker-compose.prod.yml` runs the same services without bind mounts or hot reload: the
frontend is a built Next.js standalone server, the API docs are off, and services restart
automatically. Every port binds to `127.0.0.1`.

```bash
# on the server (Ubuntu 24.04 with Docker installed), in the repo folder with a .env
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs -f backend
```

Live instance: **https://launchpad.8848digital.com** (host Nginx + Let's Encrypt in front
of the frontend on `127.0.0.1:3000`; see `docs/decisions.md` D9).

Without a domain, open the UI through an SSH tunnel:

```bash
ssh -i <key.pem> -L 3000:localhost:3000 ubuntu@<server>
# then browse to http://localhost:3000
```

Set `COOKIE_SECURE=true` once it's served over HTTPS.

## Running without Docker

**Windows step-by-step guide: [docs/local-dev.md](docs/local-dev.md)** (SQLite quick start,
plus optional PostgreSQL + Redis). Short version:

```bash
# backend (needs a reachable PostgreSQL; set DATABASE_URL in .env)
cd backend
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
alembic upgrade head
python -m app.cli ensure-admin
uvicorn app.main:app --reload

# tests use a throwaway SQLite DB by default; no Postgres needed
pytest
# or run them against Postgres:
TEST_DATABASE_URL=postgresql+psycopg://... pytest

# frontend
cd frontend
npm install
BACKEND_INTERNAL_URL=http://localhost:8000 npm run dev
```

## Layout

```
backend/    FastAPI app, SQLAlchemy models, Alembic migrations, Celery worker
frontend/   Next.js (App Router) + Tailwind; proxies /api/* to the backend
ansible/    roles and per-tier playbooks (from Phase 3/4)
templates/  downloadable inventory templates (Phase 2)
docs/       decisions.md, test-plan.md
```

## Security notes

- Sessions use an httpOnly, SameSite=Lax cookie holding a signed JWT. The browser only
  talks to the Next.js origin, which proxies `/api/*`, so no CORS is involved.
- Passwords are hashed with bcrypt. Secrets are encrypted with Fernet (`SECRETS_ENCRYPTION_KEY`)
  and never returned by the API.
- Logins (successful and failed), logouts and user changes are written to `audit_logs`.
