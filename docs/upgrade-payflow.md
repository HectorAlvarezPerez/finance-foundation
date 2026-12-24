# Actualizar la instancia Payflow

La migración prevista parte de `7a1f2c3d4e5f` en PostgreSQL 18.4 y acaba en
`893e654a2e8b`. La revisión intermedia `6c18a8dae194` añade la versión de
sesión. La última añade el esquema del agente y endurece la restricción de Payflow.
Si hay importes Payflow sin un rol, la actualización se detiene antes de
modificar el esquema del agente. Revisa esas filas con su origen antes de
continuar. Alembic reconoce
el identificador que ya tiene la base y conserva los movimientos Payflow.
La migración de Payflow de este repositorio crea el esquema en instalaciones
nuevas. El historial de la instancia procede de su propia base o de su copia.

## Configuración

- Conserva `APP_ENV=local` y `SESSION_COOKIE_SECURE=false` para mantener tanto
  el acceso HTTP por `127.0.0.1:8180` como el acceso HTTPS tras el OAuth de
  ngrok. Con `APP_ENV=production`, el backend exige `SESSION_COOKIE_SECURE=true`.
  La cookie segura funciona por HTTPS en ngrok. Para contar también con acceso
  local bajo esa configuración, sirve HTTPS en loopback o mantén el modo local.
- Conserva el secreto existente de 96 caracteres, el nombre de la cookie y
  `SESSION_COOKIE_SAMESITE=lax`. Las sesiones anteriores caducan por el cambio
  de formato de la cookie. Para una vuelta atrás o reinstalación, rota el
  secreto como se indica más abajo. Vuelve a entrar con el correo y la contraseña de
  la aplicación que ya usas. El OAuth de ngrok sigue delante de la aplicación.
- Confirma `ALLOW_REGISTRATION=false` y `ALLOW_DEV_USER_HEADER=false`. Deja
  `NEXT_PUBLIC_ENABLE_DEMO_LOGIN` desactivado en el build de la instancia.
- Usa `NEXT_PUBLIC_API_BASE_URL=/api/v1` al construir el frontend. El navegador
  usa el mismo origen para la interfaz y la API en cada ruta de entrada.
  `FRONTEND_ORIGIN` puede seguir apuntando a loopback en esta topología. Si alguna
  integración llama a la API desde un origen distinto, lista en esa variable
  solo los orígenes que deban tener acceso CORS.
- Conserva el `DATABASE_URL` del backend, el volumen de PostgreSQL, el bind
  de nginx a loopback y la política OAuth de ngrok. Si tu Compose tiene servicios
  de restauración o migración con una revisión esperada, revisa su configuración
  y su arranque antes de reactivar el acceso. El Compose de Debian y esos
  scripts no forman parte de esta rama. [Docker Compose run](https://docs.docker.com/reference/cli/docker/compose/run/),
  [atributos de la cookie](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie),
  [OAuth de ngrok](https://ngrok.com/docs/gateway/traffic-policy/actions/oauth).

## Actualización

Ejecuta estos pasos desde el proyecto Compose de la instancia, cuando se
autorice la actualización. Los nombres `postgres`, `backend`, `frontend`
y `gateway` corresponden a los servicios. Confírmalos con
`docker compose config --services` y ajusta los comandos a los nombres reales.
Conserva una copia privada de la configuración operativa de la versión anterior
y los IDs de las imágenes en ejecución.

1. Etiqueta las dos imágenes anteriores. Prepara una segunda copia del código
   en el commit integrado y usa su contexto de build en el mismo proyecto
   Compose. Comprueba el argumento público del frontend antes de construir.
   Para que las imágenes anteriores sigan disponibles, guarda las etiquetas
   de recuperación antes de construir.

   ```sh
   docker image tag "$(docker compose images -q backend)" ff-backend:before-integrada
   docker image tag "$(docker compose images -q frontend)" ff-frontend:before-integrada
   docker compose build backend frontend
   ```

2. Detén el tráfico de la app y cualquier escritor externo. Deja PostgreSQL
   corriendo. Guarda las copias fuera del repositorio y con acceso restringido.
   Aborta si falla algún comando o la revisión actual difiere de
   `7a1f2c3d4e5f`.

   ```sh
   set -eu
   umask 077
   backup_dir=$(mktemp -d)
   docker compose stop gateway frontend backend

   pg_call() {
     docker compose exec -T postgres sh -ec "$1"
   }
   pg_call 'postgres --version'
   pg_call 'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT version_num FROM alembic_version"' \
     > "$backup_dir/revision.before"
   test "$(cat "$backup_dir/revision.before")" = 7a1f2c3d4e5f

   pg_call 'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
     > "$backup_dir/pre-upgrade.dump"
   pg_call 'exec pg_restore --list' < "$backup_dir/pre-upgrade.dump" \
     > "$backup_dir/pre-upgrade.toc"
   sha256sum "$backup_dir/pre-upgrade.dump" > "$backup_dir/pre-upgrade.sha256"
   printf 'Respaldo previo en %s\n' "$backup_dir"
   ```

   Conserva una copia verificada del dump y comprueba su restauración en una
   instancia PostgreSQL 18 desechable antes de modificar la base. El listado
   de `pg_restore` solo verifica que el catálogo del archivo abre.
   [PostgreSQL 18 pg_dump](https://www.postgresql.org/docs/18/app-pgdump.html).

3. Guarda los totales y aplica la migración explícita desde la imagen nueva.
   El backend nuevo debe apuntar a la misma base que acabas de respaldar.
   Verifica que Alembic solo ejecuta las dos revisiones esperadas.

   ```sh
   totals() {
     pg_call 'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT COUNT(*), SUM(amount), SUM(payflow_gross_amount), SUM(payflow_full_net_amount) FROM transactions GROUP BY GROUPING SETS ((), (payflow_role)) ORDER BY GROUPING(payflow_role), payflow_role"'
   }
   totals > "$backup_dir/totals.before"
   docker compose run --rm --no-deps backend alembic upgrade 893e654a2e8b
   docker compose run --rm --no-deps backend alembic current
   totals > "$backup_dir/totals.after"
   diff -u "$backup_dir/totals.before" "$backup_dir/totals.after"
   ```

4. Arranca `backend` y `frontend`, comprueba su salud y luego arranca
   `gateway`. Usa `--no-deps` porque la base está arriba y la migración
   ya se aplicó. Comprueba la salud en `127.0.0.1:8180/api/v1/health`.
   Entra con la contraseña existente por loopback y por ngrok, con OAuth en
   ngrok. Verifica cuentas, totales y la tarjeta «Ahorro con Payflow» de un mes
   con datos antes de reanudar las escrituras. Emite un token de agente cuando
   decidas habilitar ff.

   ```sh
   docker compose up -d --no-deps backend frontend
   docker compose ps backend frontend
   docker compose up -d --no-deps gateway
   curl -fsS http://127.0.0.1:8180/api/v1/health
   ```

## Vuelta atrás

Si el corte aún está activo y la base está en `893e654a2e8b`, confirma desde la
base que `agent_batches`, `agent_tokens` y `agent_bank_lines` siguen
vacías. El downgrade elimina esas tablas. Si hubo escrituras del agente o de
la aplicación después de reabrir el acceso, detén los escritores y respalda
el estado actual. Acuerda cómo reconciliar esos datos en una base de prueba
antes de hacer cualquier downgrade o recuperar el dump anterior.

Para revertir durante el corte, detén también cualquier escritor externo.
Ejecuta este bloque con Bash, desde el proyecto Compose con la imagen nueva
configurada y PostgreSQL en marcha. Exporta antes `BACKUP_DIR` con la ruta
privada que contiene `totals.before`. Si Alembic ya volvió a `7a1f2c3d4e5f`
por un fallo transaccional, el bloque comprueba los totales y prepara el
arranque anterior.

**Rota `SESSION_SECRET_KEY` en cada vuelta atrás o reinstalación.** Al bajar
se elimina `session_version` y una nueva subida inicializa el contador.
Reutilizar una clave anterior puede reactivar sesiones revocadas. Este
bloque crea una clave nueva en un archivo privado y muestra solo su ruta.
[Generación aleatoria con OpenSSL](https://docs.openssl.org/3.5/man1/openssl-rand/).

```bash
set -euo pipefail
umask 077
backup_dir=${BACKUP_DIR:?Indica la ruta del respaldo previo}
test -r "$backup_dir/totals.before"

query() {
  docker compose exec -T postgres sh -ec \
    'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' \
    sh "$1"
}

totals_sql='SELECT COUNT(*), SUM(amount), SUM(payflow_gross_amount), SUM(payflow_full_net_amount) FROM transactions GROUP BY GROUPING SETS ((), (payflow_role)) ORDER BY GROUPING(payflow_role), payflow_role'
docker compose stop gateway frontend backend
current_revision=$(query 'SELECT version_num FROM alembic_version')
agent_tables=$(query "SELECT
  (to_regclass('agent_batches') IS NOT NULL)::int +
  (to_regclass('agent_tokens') IS NOT NULL)::int +
  (to_regclass('agent_bank_lines') IS NOT NULL)::int")

case "$current_revision" in
  7a1f2c3d4e5f)
    if [[ "$agent_tables" != 0 ]]; then
      printf '%s\n' 'Hay tablas del agente en una revisión que no las reconoce.' >&2
      exit 1
    fi
    ;;
  893e654a2e8b)
    if [[ "$agent_tables" != 3 ]]; then
      printf '%s\n' 'El esquema del agente está incompleto.' >&2
      exit 1
    fi
    has_agent_data=$(query 'SELECT EXISTS (SELECT 1 FROM agent_batches)
      OR EXISTS (SELECT 1 FROM agent_tokens)
      OR EXISTS (SELECT 1 FROM agent_bank_lines)')
    if [[ "$has_agent_data" != f ]]; then
      printf '%s\n' 'Hay datos del agente. Detén la vuelta atrás y revisa cómo conservarlos.' >&2
      exit 1
    fi
    ;;
  *)
    printf '%s\n' 'Revisión inesperada. Comprueba el destino y el historial antes de continuar.' >&2
    exit 1
    ;;
esac

query "$totals_sql" > "$backup_dir/totals.rollback"
diff -u "$backup_dir/totals.before" "$backup_dir/totals.rollback"

session_secret_file=$(mktemp "$backup_dir/session-secret.rollback.XXXXXXXX")
openssl rand -hex 48 > "$session_secret_file"
if [[ "$current_revision" == 893e654a2e8b ]]; then
  docker compose run --rm --no-deps backend alembic downgrade 7a1f2c3d4e5f
fi
test "$(query 'SELECT version_num FROM alembic_version')" = 7a1f2c3d4e5f
query "$totals_sql" > "$backup_dir/totals.rollback"
diff -u "$backup_dir/totals.before" "$backup_dir/totals.rollback"
printf 'Configura la nueva SESSION_SECRET_KEY con el secreto de %s antes de arrancar.\n' "$session_secret_file"
```

Recupera la configuración previa de Compose y selecciona las etiquetas
`ff-backend:before-integrada` y `ff-frontend:before-integrada` en sus
servicios. **Antes de arrancar el backend**, sustituye su valor efectivo de
`SESSION_SECRET_KEY` por el secreto recién generado. Aplica la rotación
también a los servicios que firman o validan sus sesiones. Para una
reinstalación posterior usa una nueva clave y evita restaurar claves de
sesión de copias anteriores. Arranca `backend` y `frontend` con
`docker compose up -d --no-deps --no-build backend frontend`, revisa su
salud y arranca `gateway`. Comprueba la contraseña y los totales.
Restaurar el dump es el recurso si falla la vuelta atrás o los totales no
cuadran. Restaura primero en una base PostgreSQL 18 vacía y separada con
`pg_restore --exit-on-error --single-transaction --dbname BASE_DE_RECUPERACION`,
valida la revisión, los totales y el acceso, y solo entonces autoriza el cambio
del destino de Compose. Conserva la base original y ambos respaldos.
