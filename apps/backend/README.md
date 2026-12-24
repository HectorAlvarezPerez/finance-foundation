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
