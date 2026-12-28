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

## Presupuestos por año

En `/api/v1/budgets`, usa `year` entre 2000 y 2100 en la consulta de listado, detalle, gasto, borrado, `batch-delete` y `reorder`. En POST y PATCH se exige en el JSON como entero. PATCH comprueba el año del recurso y nunca lo traslada. Cada categoría puede tener un presupuesto mensual y otro anual por usuario y año. El mensual se aplica a los doce meses de ese año.

`POST /api/v1/budgets/copy-previous` recibe `{"year":2027,"dry_run":true}`. Devuelve `year`, `source_year` e `items` con categoría (`category_id`), periodo (`period_type`), importe (`amount`), moneda (`currency`) y `status`. Una categoría definida en destino se omite por completo (`skip`). Las demás conservan todos sus periodos (`copy`). Con `dry_run: false` se recalcula bajo el bloqueo de escritura del usuario y se confirma en una transacción. La vista previa no reserva filas.

La revisión `ab72c194e603` conserva los identificadores y valores originales en 2026 y materializa una referencia independiente por año de 2000 a 2025. Cada plantilla pasa a ocupar 27 filas. Los años posteriores empiezan vacíos. La migración solo modifica presupuestos. Guarda una copia de seguridad antes de aplicarla. Volver al modelo recurrente requiere restaurar esa copia, porque fusionar años perdería información.

### Preparación y recuperación

Antes de migrar, detén todas las versiones antiguas de la API y los procesos de carga, espera a que terminen las escrituras y verifica la copia de seguridad con el servicio detenido. Mantén el corte hasta que solo se pueda iniciar la versión compatible. El código anterior leería todos los años juntos y podría actualizar una fila arbitraria.

El corte es fijo. Si la actualización ocurre en 2027, incluso los últimos cambios hechos con la versión recurrente se asignan a 2026 y sus referencias anteriores. Antes de migrar, confirma con la persona titular cómo se asignarán los importes y qué cambia al [deshacer lotes antiguos](scripts/AGENT.md#lotes-con-presupuestos-anteriores-a-la-migración). El borrado de una categoría sigue eliminando sus presupuestos de todos los años.

Con presupuestos presentes, Alembic bloquea la vuelta al esquema anterior. Restaurar la base completa desde la copia **también descarta los movimientos, lotes y demás cambios posteriores a esa copia**. Antes de restaurar, detén las escrituras, preserva el estado actual y revisa cómo recuperar y conciliar esos cambios sin duplicarlos.
