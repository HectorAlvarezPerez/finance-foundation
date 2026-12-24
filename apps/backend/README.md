# backend

FastAPI application for `finance-foundation`.

## Responsibilities

- auth
- transactions
- accounts
- categories
- budgets
- insights
- settings

## Local setup

```bash
cp .env.example .env
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

For day-to-day work from the repo root, prefer [README.md](../../README.md) and:

```bash
npm run up
```

## Authentication

Sign in with email and password. The backend issues an HTTP-only session cookie.

Registration is closed by default. From `apps/backend`, run the command below
after applying migrations, with the backend's database configuration loaded.

```bash
uv run python -m app.set_owner_password owner@example.com
```

The command asks for the password twice with hidden input. If the owner already
has an account, enter the exact email stored on that account. The command keeps
its user ID, name and financial data. If the database has no users, the command
creates the owner and accepts an optional `--name`.

Sessions expire after `SESSION_COOKIE_MAX_AGE` seconds (seven days by default).
Signing out or setting a new password revokes all existing sessions for that
user. Users with cookies issued before this update need to sign in again.

Login has a 60-second process-local window with 10 attempts per email and peer,
and 60 per peer. It remembers up to 1,024 peers per window and permits four
password checks concurrently per process. A 429 includes `Retry-After`.
Counters reset on restart and each worker has its own counters.

The limiter takes its peer from the address supplied by Uvicorn. Behind nginx
and ngrok, requests can share the proxy's address and thus the peer's budget.
For individual client limits at the edge, use the authenticated proxy. Only
configure `FORWARDED_ALLOW_IPS` with exact addresses of trusted proxies that
replace incoming forwarding headers.

SQLite enables foreign-key enforcement on every application connection. Before
updating an existing local SQLite instance, check a backup with
`sqlite3 -readonly /path/to/backup.db "PRAGMA foreign_key_check;"`. The output
should be empty. The API reports the affected tables and stops at startup if
the database contains orphaned records left by an earlier release.

Para cargar movimientos y presupuestos desde un agente, consulta la [guía de ff](scripts/AGENT.md).
