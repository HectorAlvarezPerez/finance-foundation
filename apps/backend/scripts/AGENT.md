# Carga de movimientos y presupuestos con ff

Ejecuta los comandos desde `apps/backend`. Aplica primero la migración en el entorno autorizado. En la máquina con acceso a la base de datos de ese entorno, emite un token para el UUID de tu usuario.

```sh
uv run python -m app.agent_token create --user-id UUID --name finance-agent --scope write
uv run python -m app.agent_token list --user-id UUID
uv run python -m app.agent_token revoke UUID_DEL_TOKEN
```

El permiso predeterminado es `read` y la caducidad predeterminada es de 90 días. El comando de alta escribe el secreto en `~/.config/finance-foundation/agent-token` con permisos `0600`. Usa `--output` para otra ubicación y `--token-file` en ff para leerla. Cada agente o máquina debe tener su propio token. Un token `read` puede leer los recursos permitidos y consultar los lotes del usuario. Solo el mismo token `write` que aplicó un lote puede deshacerlo.

ff usa `http://127.0.0.1:8000` por defecto. Para un backend remoto detrás de la autenticación web de ngrok, usa un túnel autorizado a la dirección local del backend y configura `--base-url http://127.0.0.1:PUERTO_LOCAL`. El inicio de sesión web de ngrok bloquea el acceso directo con ff por la URL pública. Fuera de loopback, ff requiere HTTPS.

```sh
uv run python scripts/ff.py context
uv run python scripts/ff.py transactions --from 2026-11-01 --to 2026-11-30
uv run python scripts/ff.py spend --year 2026
uv run python scripts/ff.py apply lote.json
uv run python scripts/ff.py apply lote.json --commit
uv run python scripts/ff.py batch UUID_DEL_LOTE
uv run python scripts/ff.py undo UUID_DEL_LOTE
uv run python scripts/ff.py undo UUID_DEL_LOTE --commit
```

El [lote sintético](examples/agent-batch.json) muestra una compra con Bizum y devolución, un traspaso, una línea ignorada y un presupuesto. Sustituye sus UUID de cuenta y categoría por los de `context` y genera un UUID de lote nuevo para cada carga. Conserva ese UUID durante los reintentos del mismo contenido. Si se deshace, el siguiente intento necesita otro UUID.

## Preparar el fichero

- Usa fechas `AAAA-MM-DD` entre 1900 y 2100 e importes firmados como cadenas con dos decimales, por ejemplo `"-10.00"`. El lote admite hasta 500 líneas bancarias, movimientos manuales y presupuestos en conjunto.
- Cada línea bancaria lleva una `ref` local, fecha, importe, descripción y, si existe, el identificador estable del banco. Asigna cada referencia una sola vez en `transactions` o en `ignored_lines` con motivo. Las líneas conocidas se reconocen por cuenta e identificador bancario o por huella y número de aparición. Si hay varias líneas idénticas sin identificador, incluye todas las apariciones del día al preparar el solapamiento. Conserva el mismo criterio de identificación entre extractos de una cuenta. Si un grupo mezcla líneas nuevas y conocidas, separa las conocidas y adjunta las nuevas al movimiento existente.
- Usa `check` al preparar una creación. Si existe un movimiento sin enlazar del mismo importe y fecha cercana, la simulación devuelve los candidatos. Confirma la decisión con Hector y elige `create` para un movimiento distinto, `link` para enlazar líneas a uno existente con el mismo importe o `ignored_lines` para excluirlas con motivo. Vincula la segunda pata de una transferencia con `link` cuando llegue su extracto.
- Con `attach`, indica el `transaction_id`, las referencias de las líneas nuevas y el **importe limpio final**. La suma incluye también las líneas ya vinculadas. Si la diferencia con el banco sigue siendo intencionada, indica el ajuste total vigente y su motivo. Para adjuntar una línea a un movimiento manual, incluye un ajuste explícito que recoja su base anterior. La fecha del movimiento original se conserva.
- El extracto cuadra con todas las líneas, incluidas las conocidas y las ignoradas. El resultado muestra los saldos de la app a las fechas del extracto y cuánto cambió el saldo por los ajustes. `create_opening_balance` crea el saldo el día anterior al extracto si la cuenta está vacía. Para un movimiento manual omite `statement`, usa `account_id` y deja `line_refs` vacío. Para presupuestos basta la lista `budgets`.
- Simula y revisa el resultado con Hector antes de confirmar. Un lote deshecho conserva el historial y libera las líneas que ese lote registró. Si otro lote depende del anterior, deshaz primero el posterior. Si hay ediciones manuales, revisa el conflicto y cuenta con la aprobación de Hector antes de usar `undo --force --commit`.
