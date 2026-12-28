# Finance Foundation

Aplicación open source de finanzas personales para auto-hospedar, con frontend en Next.js y backend en FastAPI.

Es un proyecto personal publicado como referencia: no hay instancia pública ni servicio alojado. Para usarlo tienes que levantar tu propia instancia (ver [Primer arranque](#primer-arranque) y [Despliegue](#despliegue)).

## Funcionalidades

- Cuentas, categorías, transacciones (entrada manual e importación CSV y Excel) y transferencias enlazadas entre cuentas.
- Presupuestos mensuales y anuales con reordenado, filtros y desglose por transacciones.
- Análisis por mes o total: ingresos vs gastos, tasa de ahorro, patrimonio neto en el tiempo y detección de suscripciones.
- Cartera de inversión con aportaciones, precios manuales o automáticos (CoinGecko, Twelve Data) y conversión multi-divisa.
- Categorización automática mediante reglas, historial y patrones de comercio.

## Estructura

- `apps/frontend`: aplicación web con Next.js, App Router y Tailwind CSS.
- `apps/backend`: API con FastAPI, SQLAlchemy y Alembic.
- `packages/shared`: contratos TypeScript derivados del OpenAPI del backend para que frontend consuma la API con el backend como source of truth.
- `scripts`: automatizaciones locales para demo y E2E.

## Filosofía del repo

- `apps/` contiene aplicaciones ejecutables, con su runtime, build y despliegue propios.
- `packages/` debe contener solo código reutilizable y agnóstico del runtime.
- Los tests E2E del frontend viven en [apps/frontend/tests/e2e](apps/frontend/tests/e2e).
- La configuración de Playwright vive en [apps/frontend/playwright.config.ts](apps/frontend/playwright.config.ts).

## Requisitos

- Node.js y npm
- `uv` para el backend Python

## Primer arranque

Si es la primera vez que levantas el proyecto, este es el orden recomendado:

```bash
npm install
cd apps/backend && uv sync && cd ../..
cp apps/backend/.env.example apps/backend/.env
npm run demo:start
```

Qué hace cada paso:

1. `npm install`: instala las dependencias del monorepo y del frontend.
2. `cd apps/backend && uv sync && cd ../..`: crea o actualiza la `.venv` del backend con sus dependencias.
3. `cp apps/backend/.env.example apps/backend/.env`: deja preparado el entorno local del backend.
4. `npm run demo:start`: prepara la base demo, siembra datos y levanta backend y frontend en modo demo.

Después abre [http://localhost:3100](http://localhost:3100).

## Scripts principales

### Desarrollo

```bash
npm run up
```

- `up`: regenera contratos desde el OpenAPI del backend y levanta backend + frontend con reload automático.

Si quieres levantar cada parte por separado:

```bash
npm run dev:backend:local
npm run dev:frontend
```

- `dev:backend:local`: arranca FastAPI en modo desarrollo contra SQLite local (`apps/backend/dev-app.db`) y aplica migraciones antes de iniciar.
- `dev:frontend`: arranca Next.js en modo desarrollo.

### Contratos compartidos

```bash
npm run generate:contracts
```

- exporta el schema OpenAPI del backend a `packages/shared/openapi.json`
- genera los tipos TypeScript en `packages/shared/src/generated/api.ts`
- permite que el frontend lea contratos reales de la API sin duplicarlos a mano

### Demo local

```bash
npm run demo:start
```

Esto hace lo siguiente:

1. recrea la base demo local `apps/backend/demo-app.db`
2. aplica migraciones
3. siembra los datos demo
4. builda el frontend
5. levanta backend demo en `8100`
6. levanta frontend demo en `3100`

Después abre [http://localhost:3100](http://localhost:3100).

Credenciales demo:

- email: `demo@finance-foundation.app`
- password: `Demo12345`

Usa `npm run demo:db` para recrear y sembrar solo la base demo, o
`npm run demo:setup` para preparar también el frontend. El botón de acceso demo
se incluye en el frontend que preparan la demo y Playwright.

Playwright usa `apps/backend/e2e-app.db` y exige sus propios procesos de backend
y frontend.

## Tests y calidad

### Frontend

```bash
npm run lint:frontend
npm run typecheck:frontend
```

### Backend

```bash
npm run lint:backend
npm run typecheck:backend
npm run test:backend
```

### End-to-end

```bash
npm run test:e2e
```

Esto ejecuta Playwright desde el workspace del frontend y ahora levanta:

- un backend aislado para E2E en `8000`
- el frontend en `3000`

sin depender de que ya tengas la app arrancada a mano.

### CI

GitHub Actions queda dividido en dos workflows:

- `.github/workflows/quality.yml`: checks rápidos y estables
- `.github/workflows/e2e.yml`: suite Playwright separada con artefactos

El workflow de quality ejecuta:

```bash
npm run quality
```

Eso incluye:

- regenerar contratos y comprobar que no hay drift
- lint y typecheck del frontend
- lint, typecheck y tests del backend

El workflow de E2E ejecuta:

```bash
npm run test:e2e
```

e instala Chromium antes de lanzar Playwright.

## Artefactos generados

- Los artefactos de Playwright se guardan dentro de `apps/frontend/.playwright/`.
- No deberían versionarse.
- La demo local usa `apps/backend/demo-app.db`.
- Los tests E2E usan `apps/backend/e2e-app.db`.

## Despliegue

Construye las imágenes con `apps/backend/Dockerfile` y `apps/frontend/Dockerfile`.
En el build del frontend, deja `NEXT_PUBLIC_ENABLE_DEMO_LOGIN` sin configurar e indica la URL pública de la API con
`NEXT_PUBLIC_API_BASE_URL` (por ejemplo, `https://finanzas.example.com/api/v1`).
Sirve el frontend y la API bajo HTTPS en el mismo sitio.

Configura el backend con estas variables antes de ejecutar migraciones o iniciar
el servicio.

| Variable | Valor |
| --- | --- |
| `APP_ENV` | `production` (también es el valor de la imagen del backend). |
| `DATABASE_URL` | URL del PostgreSQL de esta instancia. Para actualizar, conserva la URL de la instancia existente. |
| `SESSION_SECRET_KEY` | Secreto aleatorio de al menos 32 caracteres. Para generar uno, ejecuta `openssl rand -hex 32`. |
| `SESSION_COOKIE_SECURE` | `true`. |
| `SESSION_COOKIE_SAMESITE` | `lax` para el despliegue bajo el mismo sitio. |
| `ALLOW_DEV_USER_HEADER` | `false`. |
| `ALLOW_REGISTRATION` | `false`. |
| `FRONTEND_ORIGIN` | Origen HTTPS público del frontend, con esquema y sin ruta. |

Antes de actualizar una instancia existente, detén los procesos antiguos de API
y carga y espera a que terminen las escrituras. Revisa el [corte y la recuperación
de presupuestos por año](apps/backend/README.md#preparación-y-recuperación).
Con los procesos detenidos, haz una copia de la base y confirma
el correo guardado en el usuario que contiene tus datos. Aplica la migración y
establece su contraseña desde la imagen nueva, contra esa misma base y antes de
arrancar el backend nuevo. Usa el nombre del servicio de backend de tu Compose en
lugar de `backend` si es distinto.

```bash
docker compose run --rm backend alembic upgrade head
docker compose run --rm backend python -m app.set_owner_password TU_CORREO
```

El segundo comando pide la contraseña dos veces por un terminal con entrada
oculta. El mismo comando crea el propietario en una instalación vacía. Después
arranca la versión nueva, entra con el correo y la contraseña y comprueba que
sigues viendo tus datos.

Para una instancia con la migración de Payflow ya aplicada, sigue la
[guía de actualización y vuelta atrás](docs/upgrade-payflow.md).

## License

MIT, see [LICENSE](LICENSE).
