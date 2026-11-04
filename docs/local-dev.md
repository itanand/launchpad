# Running locally without Docker (Windows)

You need: **Python 3.11+**, **Node.js 22+**, **git**. Commands below are for
**PowerShell**, run from the repo root (`D:\Claude\Frappe8848Ops`) unless stated.

Two options:

| | Database | Redis / Celery | Installs needed |
|---|---|---|---|
| **A. Quick (recommended for now)** | SQLite file | not needed until Phase 3/4 | none |
| **B. Full** | PostgreSQL | Memurai (Redis for Windows) | PostgreSQL + Memurai |

Start with A. Switch to B before Phase 4, when Celery runs playbooks.

---

## Option A — SQLite, no installs

You'll use 2 terminals: one for the backend, one for the frontend.

### 1. Backend setup (once)

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
# If PowerShell blocks the script:
#   Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements-dev.txt
```

### 2. Create `backend\.env` (once)

The backend reads `.env` from the folder you start it in, here `backend\`.
Generate the two secrets:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Create `backend\.env` with this content. Paste the two values in, and choose your own
admin email and password (12+ characters):

```ini
APP_ENV=development
DATABASE_URL=sqlite:///./launchpad-dev.db
JWT_SECRET_KEY=<first value>
SECRETS_ENCRYPTION_KEY=<second value>
FIRST_ADMIN_EMAIL=you@8848digital.com
FIRST_ADMIN_PASSWORD=<your password>
FIRST_ADMIN_NAME=Your Name
```

`.env` and `*.db` are git-ignored. Keep `SECRETS_ENCRYPTION_KEY` safe: if you change
it, secrets already stored can't be decrypted.

### 3. Create the database and admin (once, and after every pull)

```powershell
# still in backend\ with the venv active
alembic upgrade head
python -m app.cli ensure-admin
```

You should see `Running upgrade -> 0001, initial schema` and `Created admin user ...`.

### 4. Start the backend (terminal 1)

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --reload --port 8000
```

Check it at <http://localhost:8000/api/health>, which should show `{"status":"ok"}`.
API docs are at <http://localhost:8000/api/docs>.

### 5. Start the frontend (terminal 2)

```powershell
cd frontend
npm install        # first time only
npm run dev
```

Open <http://localhost:3000>. The frontend forwards `/api/*` to `http://localhost:8000`
by default. Set `$env:BACKEND_INTERNAL_URL` before `npm run dev` to point it elsewhere.

### 6. Test it

1. Open <http://localhost:3000>. You're redirected to `/login`.
2. Wrong password: you see "Invalid email or password".
3. Log in with your admin. The dashboard shows your name and the `ADMIN` badge.
4. **Sign out**. You're back on the login page.
5. Create an engineer user (PowerShell, with the backend running):

   ```powershell
   $login = Invoke-RestMethod -Method Post http://localhost:8000/api/auth/login `
     -ContentType 'application/json' `
     -Body '{"email":"you@8848digital.com","password":"<your password>"}'
   Invoke-RestMethod -Method Post http://localhost:8000/api/users `
     -Headers @{ Authorization = "Bearer $($login.access_token)" } `
     -ContentType 'application/json' `
     -Body '{"email":"eng@8848digital.com","full_name":"Test Engineer","password":"engineer-pass-123","role":"engineer"}'
   ```

   Log in as that engineer in the browser. The badge shows `ENGINEER`.

6. Look at the audit log in the SQLite DB:

   ```powershell
   cd backend
   python -c "import sqlite3; [print(r) for r in sqlite3.connect('launchpad-dev.db').execute('select created_at, action, actor_email from audit_logs order by created_at')]"
   ```

### Automated tests

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
pytest
```

The tests use their own temporary database and never touch `launchpad-dev.db`.

### Reset everything

Stop the backend, delete `backend\launchpad-dev.db`, then repeat step 3.

---

## Option B — PostgreSQL + Redis (needed from Phase 4)

Install from an **Administrator** PowerShell (Chocolatey is already on this machine):

```powershell
choco install postgresql16 --params '/Password:postgres' -y
choco install memurai-developer -y      # Redis-compatible, runs as a Windows service on 6379
```

Or use the installers instead: <https://www.postgresql.org/download/windows/> and
<https://www.memurai.com/get-memurai>.

Create the database (open a new terminal so `psql` is on PATH):

```powershell
psql -U postgres -c "CREATE USER launchpad WITH PASSWORD 'launchpad-dev-pass';"
psql -U postgres -c "CREATE DATABASE launchpad OWNER launchpad;"
```

In `backend\.env`, replace the `DATABASE_URL` line and add the Redis lines:

```ini
DATABASE_URL=postgresql+psycopg://launchpad:launchpad-dev-pass@localhost:5432/launchpad
REDIS_URL=redis://localhost:6379/0
CELERY_BROKER_URL=redis://localhost:6379/1
CELERY_RESULT_BACKEND=redis://localhost:6379/2
```

Then run `alembic upgrade head` and `python -m app.cli ensure-admin` again, and start the
backend and frontend as in Option A.

Start the Celery worker (terminal 3). On Windows it needs `--pool=solo`:

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
celery -A app.workers.celery_app worker --pool=solo --loglevel=info
```

Smoke-test the worker (terminal 4):

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
celery -A app.workers.celery_app call launchpad.ping
```

The worker log should show `Task launchpad.ping[...] succeeded: 'pong'`.

To run the test suite against Postgres too:

```powershell
psql -U postgres -c "CREATE DATABASE launchpad_test OWNER launchpad;"
$env:TEST_DATABASE_URL = "postgresql+psycopg://launchpad:launchpad-dev-pass@localhost:5432/launchpad_test"
pytest
```

> Ansible doesn't run natively on Windows. From Phase 3, running playbooks needs Docker,
> WSL (`wsl --install`), or a Linux VM. We'll set that up when we get there.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ValidationError ... database_url / jwt_secret_key field required` | `backend\.env` is missing, or you didn't start the command from `backend\` |
| `Activate.ps1 cannot be loaded` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| Frontend shows "Could not reach the API" | The backend isn't running on port 8000, or `BACKEND_INTERNAL_URL` is wrong |
| Login works but you're bounced back to `/login` | Clear cookies for localhost:3000 and log in again |
| `Address already in use` | Something else is on 8000/3000. Use `--port` on uvicorn, or `npm run dev -- --port 3001` |
| Logging in says "Invalid email or password" for the admin | `ensure-admin` only creates the admin if none exists. Delete the DB and redo step 3, or check the email in `.env` |
