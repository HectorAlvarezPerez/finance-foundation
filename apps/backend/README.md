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
