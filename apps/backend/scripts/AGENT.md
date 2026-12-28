# Carga de movimientos y presupuestos con ff

Ejecuta los comandos desde `apps/backend`. Aplica primero la migración en el entorno autorizado. En la máquina con acceso a la base de datos de ese entorno, emite un token para el UUID de tu usuario.

```sh
uv run python -m app.agent_token create --user-id UUID --name finance-agent --scope write
uv run python -m app.agent_token list --user-id UUID
uv run python -m app.agent_token revoke UUID_DEL_TOKEN
```

El permiso predeterminado es `read` y la caducidad predeterminada es de 90 días. El comando de alta escribe el secreto en `~/.config/finance-foundation/agent-token` con permisos `0600`. Usa `--output` para otra ubicación y `--token-file` en ff para leerla. Cada agente o máquina debe tener su propio token. Un token `read` puede leer los recursos permitidos y consultar los lotes del usuario. Cualquier token `write` vigente del mismo usuario puede deshacer sus lotes. La auditoría conserva el token que aplicó el lote y el que lo deshizo.

ff usa `http://127.0.0.1:8000` por defecto. Para un backend remoto detrás de la autenticación web de ngrok, usa un túnel autorizado a la dirección local del backend y configura `--base-url http://127.0.0.1:PUERTO_LOCAL`. El inicio de sesión web de ngrok bloquea el acceso directo con ff por la URL pública. Fuera de loopback, ff requiere HTTPS.

```sh
uv run python scripts/ff.py context --year 2026
uv run python scripts/ff.py transactions --from 2026-11-01 --to 2026-11-30
uv run python scripts/ff.py spend --year 2026
uv run python scripts/ff.py apply lote.json
uv run python scripts/ff.py apply lote.json --commit
uv run python scripts/ff.py batch UUID_DEL_LOTE
uv run python scripts/ff.py undo UUID_DEL_LOTE
uv run python scripts/ff.py undo UUID_DEL_LOTE --commit
```

El [lote sintético](examples/agent-batch.json) muestra una compra con Bizum y devolución, un consumo Payflow con su liquidación, un traspaso, una línea ignorada y un presupuesto. Sustituye sus UUID de cuenta y categoría por los de `context` y genera un UUID de lote nuevo para cada carga. Conserva ese UUID durante los reintentos del mismo contenido. Si se deshace, el siguiente intento necesita otro UUID.

## Lotes con presupuestos anteriores a la migración

Si se perdió la respuesta de una carga, consulta primero `ff batch UUID_DEL_LOTE` con la misma cuenta. Si figura como `committed`, conserva el resultado. Si está `undone`, respeta la reversión. Ante un error o un UUID desconocido, comprueba la cuenta, el servidor y los registros de la carga antes de decidir si corresponde una operación nueva. Evita repetir el lote con otro UUID mientras haya dudas, especialmente si también incluye movimientos.

El JSON antiguo sin año se rechaza (HTTP 422 en la API). Añadir 2026 cambia el contenido y provoca un conflicto (HTTP 409) si ese UUID ya se confirmó. La referencia histórica de 2026 solo identifica filas migradas. Toda carga nueva requiere indicar el año de cada presupuesto.

Antes de confirmar, consulta `summary.warnings` y simula con `ff undo UUID_DEL_LOTE`. Tanto la simulación como la confirmación consultan el lote y muestran sus avisos por stderr antes de enviar la petición de reversión. El JSON de salida conserva los contadores. Si el lote cambió un presupuesto de 100 a 200, deshacerlo devuelve 2026 a 100 y deja la referencia de 2025 en 200. Si lo creó, solo elimina el original de 2026. Los movimientos del mismo lote siguen las reglas habituales de reversión. Un presupuesto editado posteriormente provoca un conflicto en la operación normal. Forzarla puede borrar esa edición.

## Preparar el fichero

- Usa fechas `AAAA-MM-DD` entre 1900 y 2100 e importes firmados como cadenas con dos decimales, por ejemplo `"-10.00"`. El lote admite hasta 500 líneas bancarias, movimientos manuales y presupuestos en conjunto.
- Cada línea bancaria lleva una `ref` local, fecha, importe, descripción y, si existe, el identificador estable del banco. Asigna cada referencia una sola vez en `transactions` o en `ignored_lines` con motivo. Toda línea bancaria requiere un extracto. Las líneas conocidas se reconocen por cuenta e identificador bancario o por huella y número de aparición. Si el período abarca una línea ya registrada, vuelve a incluirla con su identificador original. Si el movimiento asociado se eliminó, puedes reasignar la línea o marcarla como ignorada con motivo. Si hay varias líneas idénticas sin identificador, incluye todas las apariciones del día al preparar el solapamiento. Conserva el mismo criterio de identificación entre extractos de una cuenta. Si un grupo mezcla líneas nuevas y conocidas, separa las conocidas y adjunta las nuevas al movimiento existente.
- Usa `check` al preparar una creación. Si existe un movimiento sin enlazar del mismo importe y fecha cercana, la simulación devuelve los candidatos. Confirma la decisión con la persona titular y elige `create` para un movimiento distinto, `link` para enlazar líneas a uno existente con el mismo importe o `ignored_lines` para excluirlas con motivo. Vincula la segunda pata de una transferencia con `link` cuando llegue su extracto. La búsqueda de patas usa hasta 14 días. Si ya existe el movimiento opuesto en la cuenta de destino, confirma su identidad y pasa su UUID en `transfer_transaction_id` junto a `transfer_account_id`. Debe tener el importe opuesto, la misma moneda y estar sin categoría y sin pareja. Así solo se crea la pata de origen; las líneas previamente vinculadas a la otra pata se conservan.
- Con `attach`, indica el `transaction_id`, las referencias de las líneas nuevas y el **importe limpio final**. La suma incluye también las líneas ya vinculadas. Si la diferencia con el banco sigue siendo intencionada, indica el ajuste total vigente y su motivo. Para adjuntar una línea a un movimiento manual, incluye un ajuste explícito que recoja su base anterior. La fecha del movimiento original se conserva.
- El extracto cuadra con todas las líneas, incluidas las conocidas y las ignoradas. El resultado muestra los saldos de la app a las fechas del extracto y cuánto cambió el saldo por los ajustes. `create_opening_balance` crea el saldo el día anterior al extracto si la cuenta está vacía. Para un movimiento manual omite `statement`, usa `account_id` y deja `line_refs` vacío. Para presupuestos basta la lista `budgets`.
- Cada presupuesto requiere `year` entero de 2000 a 2100, incluso en simulación. Si falta, se rechaza el lote completo. Los lotes sin presupuestos siguen igual. `context` sin `--year` devuelve cuentas, categorías y reglas con la lista de presupuestos vacía y avisa por stderr de que no los consultó.
- El lote crea o actualiza por año, categoría y periodo. Puedes indicar varios años en un lote. Revisa el año y el importe anterior de cada fila en la simulación antes de confirmar. Deshacer restaura o elimina únicamente las filas del lote. Los lotes anteriores a la migración se refieren a 2026.
- Simula y revisa el resultado con la persona titular antes de confirmar. Un lote deshecho conserva el historial y libera las líneas que ese lote registró. Si otro lote depende del anterior, deshaz primero el posterior. Si hay ediciones manuales, revisa el conflicto y cuenta con la aprobación de la persona titular antes de usar `undo --force --commit`.

## Consumos Payflow

- Usa `check` con `payflow_role: "expense"`. `amount` es el gasto personal con signo negativo. `payflow_gross_amount` y `payflow_full_net_amount` son positivos y el bruto debe ser mayor o igual que el neto completo, que debe cubrir el gasto personal. `summary.payflow_movements` muestra los importes, el ahorro y el reembolso calculado a partir del neto completo y el gasto personal. El lote rechaza las categorías de transferencia, incluidas las asignadas por una regla.
- Si tienes una liquidación Payflow, regístrala como otro movimiento con `payflow_role: "settlement"` y su importe no negativo. Omite el bruto y el neto completo. Una aportación de otra persona reduce el gasto personal del consumo. La liquidación se registra por su importe explícito.
- Cuando llegue una aportación, usa `attach` con el UUID del consumo y el gasto personal final. Para una aportación en un extracto de la misma cuenta, incluye sus referencias de línea y el ajuste total si corresponde. Si el consumo se registró manualmente y sigue sin líneas vinculadas, usa `account_id`, omite el extracto y las líneas, e indica `previous_amount` con el gasto personal que devuelve `transactions`. Si ese importe ha cambiado, ff devuelve un conflicto. La corrección conserva la fecha, la categoría, el bruto, el neto completo y las notas.
- Si la aportación aparece en un extracto posterior al de la compra, la simulación puede mostrar una diferencia en `summary.reconciliation.opening_gap_after`. La app incorpora la aportación en la fecha de la compra al calcular el saldo de apertura. El banco recoge el abono dentro del período del nuevo extracto.
- `undo` deshace la corrección o retira un movimiento Payflow creado por el lote. Si el movimiento Payflow difiere de la versión auditada, incluso `--force` devuelve un conflicto.

Ejemplo sintético de corrección manual de un consumo al recibir una aportación de `3.00`.

```json
{
  "id": "10000000-0000-4000-8000-000000000002",
  "account_id": "20000000-0000-4000-8000-000000000001",
  "transactions": [
    {
      "action": "attach",
      "transaction_id": "40000000-0000-4000-8000-000000000001",
      "previous_amount": "-12.00",
      "amount": "-9.00"
    }
  ]
}
```

## Pruebas con PostgreSQL

Desde `apps/backend` apunta `FINANCE_TEST_POSTGRES_URL` a una base PostgreSQL
vacía y desechable en loopback, cuyo nombre empiece por `ff_test_`. Usa un rol
con permiso para crear bases. Cada prueba crea y elimina su propia base
sintética. Las pruebas cubren la actualización y vuelta atrás, la contraseña
preexistente, la paginación y la concurrencia. Ten Bash, OpenSSL y el cliente
`psql` disponibles para comprobar el bloque de vuelta atrás de la guía.

```sh
FINANCE_TEST_POSTGRES_URL=postgresql+psycopg://USUARIO:CLAVE@127.0.0.1:PUERTO/ff_test_workspace \
  uv run pytest tests/test_agent_postgres.py
```
