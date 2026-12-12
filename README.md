# SimpleGroup Panel

Panel web HTTPS (certificado autofirmado) de solo lectura para un servidor DayZ con el mod SimpleGroup: estado de grupos y jugadores, kick por RCon BattlEye, reset de personaje de jugadores desconectados y, desde V1.5, sacar miembros de un grupo y disolverlo a través del canal de órdenes del mod. Corre en la misma máquina que el servidor DayZ.

> **Panel 2.0 (alpha), varios servidores en un solo panel:** un central y un agente por servidor DayZ. Guía de instalación: [`docs/INSTALAR-2.0.md`](docs/INSTALAR-2.0.md).

## Puesta en marcha

Requiere Python 3.11+.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install fastapi "uvicorn[standard]" cryptography argon2-cffi pytest httpx
copy panel.example.toml panel.toml
```

### 1. Contraseña

```powershell
.venv\Scripts\python -m sgpanel set-password
```

Pega el hash argon2 que imprime en `panel.toml`, sección `[auth]`, clave `password_hash`. Sin hash el servicio **no arranca** (fail-closed).

### 2. Rutas en `panel.toml`

- `[server]`: `bind`, `port`, `data_dir` (ahí viven `panel.db`, el certificado y `backups/`).
- `[dayz]`: `profile_dir` = carpeta `-profiles=` del servidor (dentro está `SimpleGroup/` y los `.ADM`); `players_db` = ruta a `storage_1/players.db` de la misión; `adm_glob`; `types_xml` = ruta (o glob) a los `types.xml` de la misión, solo para el buscador de clases de V2b (vacío = buscador desactivado).
- `[rcon]`: `host`, `port`, `password` (o la variable de entorno `SGPANEL_RCON_PASSWORD`, que gana al fichero).
- `[reset]`: `mode` = `delete` (por defecto, verificado: `DELETE FROM Players WHERE UID=?`, exige jugador fuera de RCon y última línea ADM de desconexión, con backup previo), `alive0` (`UPDATE Players SET Alive=0`, también verificado), `pending` (botón deshabilitado, la API devuelve 409) o `queued`.

### 3. Arranque

```powershell
.venv\Scripts\python -m sgpanel --config panel.toml
```

Abre `https://<IP-del-servidor>:<port>/login` desde cualquier admin.

## Central 2.0 — CFTools del servidor

El central puede leer los datos de CFTools de cada servidor. Son **dos claves opcionales**, además de las
credenciales de `[central.cftools]` (que viven solo en variables de entorno, nunca en el TOML):

```toml
[central.cftools]
enabled = true
banlist_id = "00000000-0000-4000-8000-000000000001"   # UUID de la banlist; vacío = sin baneos por CFTools

[[servers]]
id = "nexo-1"
name = "Nexo Chernarus"
cftools_server_api_id = "00000000-0000-4000-8000-000000000002"   # UUID del servidor en CFTools
```

- `banlist_id` (`[central.cftools]`, UUID opcional): habilita los baneos por la banlist de CFTools. Sin él,
  `POST /api/servers/{id}/players/{steam64}/ban` funciona exactamente como antes (solo el agente).
- `cftools_server_api_id` (`[[servers]]`, UUID opcional): ata un servidor del panel a su servidor en CFTools.
  Sin él, las rutas de CFTools de ese servidor responden `configured: false`; la comprobación es por servidor.
- Los dos se validan como UUID al arrancar (`check-config` rechaza cualquier otra cosa) y se aceptan en
  mayúsculas o minúsculas.

Con ellos, el central sirve estadísticas y estado de un jugador (`GET …/players/{steam64}/cftools`), el ranking
(`GET …/leaderboard`), la información del servidor (`GET …/cftools/info`), la whitelist y la cola de prioridad
(`…/whitelist` y `…/priority`, permisos `whitelist.manage` y `priority.manage`, solo en la plantilla «Admin») y
los baneos de la banlist (`GET|DELETE /api/cftools/bans…`, `players.ban`). El Steam64 se traduce a `cftools_id`
con el lookup cacheado que ya existía. Un 429 de CFTools no se reintenta: esa ruta responde 503 («CFTools pide
esperar») durante `Retry-After` (con tope de 600 s) o 60 s. El GET de bans de CFTools devuelve hoy 500 en su
API: cuando eso pasa, la respuesta dice `unknown: true` y nunca «no baneado». Sin `banlist_id`, el estado del
ban de cada ficha es `"unconfigured"` (no es un fallo: `"unknown"` queda para cuando CFTools no dejó saberlo).
Un `404` del lookup no deja el ban solo en local: se repite una vez sin caché y, si sigue sin conocer la
cuenta, se banea por el agente y la respuesta lo dice en `fallback_reason`.

## V1.5 — órdenes de admin sobre grupos

El mod SimpleGroup no permite que un admin saque a alguien de un grupo ni lo disuelva (sus RPC exigen ser líder o miembro). V1.5 añade un **canal por ficheros** entre el panel y el mod: el panel deja la orden en la carpeta de perfil del servidor, el mod la ejecuta en el juego y deja el resultado. El contrato completo (rutas, JSON, códigos y plazos) está en [`docs/ADMIN-QUEUE.md`](docs/ADMIN-QUEUE.md); panel y mod se implementan contra ese documento.

Qué añade el panel:

- **Detalle de grupo** (pestaña Grupos, click en una fila): botón «Disolver grupo» (pide escribir el nombre exacto del grupo) y «Sacar del grupo» por miembro. Ambos se deshabilitan con un tooltip si el canal no está vivo.
- **Sondeo del resultado**: tras lanzar una orden se consulta `GET /api/orders/{id}` cada 2 s hasta que el mod responde; el resultado (aplicada / falló / cancelada / sin confirmar) sale en el aviso y el estado se refresca.
- **Chip de salud** con el estado del canal de admin.
- Toda orden queda en `admin_orders` de `panel.db` y en la auditoría, con el `m_Result` y el `m_Detail` que devuelva el mod. Si el mod no contesta, la orden queda `cancelled` (no se aplicó) o `unknown` (el mod la cogió pero no respondió: compruébalo en la lista de grupos).

Cómo se activa en el mod (`config.json` del mod, migración de config):

```json
{ "m_AdminQueueEnabled": true, "m_AdminQueuePollSeconds": 5 }
```

- `m_AdminQueueEnabled` (bool, **false** por defecto): con `false` el mod no crea `<profile>/SimpleGroup/admin/`, no lee `inbox/` y no escribe `status.json`; el panel lo detecta, muestra «Canal admin inactivo» y devuelve 503 al intentar encolar.
- `m_AdminQueuePollSeconds` (int, 5 por defecto, acotado a [2, 60]): cada cuánto mira el mod el `inbox/`. El panel da el canal por vivo si `status.json` tiene menos de `3 * m_PollSeconds + 5` segundos de antigüedad.

Sin el mod actualizado a la versión con canal (o con el canal desactivado) el panel sigue funcionando igual: el resto de funciones no cambian.

## V2a — ficha de inventario (solo lectura)

Requiere un mod con **canal de órdenes v2** (`m_Version: 2` en `status.json` y `inventory_snapshot` dentro de `m_Actions`). Con el mod v1 el panel sigue funcionando, pero el inventario responde `409` con «el mod no soporta inventario (actualízalo)»; no es un fallo del panel.

- `POST /api/players/{steam64}/inventory/snapshot` (con sesión y CSRF, como el resto de rutas que escriben): encola `inventory_snapshot`, espera el resultado con los plazos del canal (`3 * m_PollSeconds + 10` s, más 30 s de cortesía si el mod ya cogió la orden) y devuelve `{status, result, data, source, taken_at}`.
- `source` es `live` para una foto en vivo y `disconnect` cuando el mod devuelve la foto guardada al desconectarse (`docs/SPEC-V2.md` §1.5); `taken_at` es la fecha que dé el mod o, si no la manda, el momento en que el panel recibió la foto.
- `not_online` y `not_alive` llegan con HTTP 200 y ese `result`: significan que el mod no pudo leer el inventario, no un error del panel. Canal no vivo: `503`. `m_Data` malformado o fuera de límites (profundidad > 6, más de 400 objetos): `502` controlado, sin traza.
- Cada consulta queda en `inventory_ops` de `panel.db` (quién, cuándo, Steam64, acción, resultado y número de objetos) y en la auditoría. Desde V2b, además, la última foto válida de cada jugador se guarda comprimida (zlib) en `inventory_photos`: es la «foto de antes» de la siguiente edición.
- Un `outbox/<id>.json` de más de 256 KB se trata como `failed` («snapshot too large»), según el contrato v2.

## V2b — editar el inventario (borrar y añadir piezas)

Requiere el mismo canal v2 que la V2a, con `inventory_remove` e `inventory_add` en `m_Actions` (y `inventory_cancel` para cancelar pendientes). Sin esa acción el endpoint responde `409` con «el mod no soporta inventory_remove/add (actualízalo)».

- `POST /api/players/{steam64}/inventory/remove` `{net | path, type, confirm: true}`: borra la pieza (y su contenido) del jugador conectado (por `net`) o de la cola por ruta (`path`, §1.5).
- `POST /api/players/{steam64}/inventory/add` `{type, parent_net | parent_path | null, quantity | null, confirm: true}`: añade una pieza al inventario del jugador o dentro de un contenedor.
- `GET /api/players/{steam64}/inventory/pending`: órdenes `queued` de ese jugador (jugador desconectado, §1.5), con el objeto afectado y su fecha.
- `POST /api/players/{steam64}/inventory/pending/{id}/cancel` `{confirm: true}`: encola `inventory_cancel` para retirar la pendiente; el mod deja `cancelled` en su resultado.
- `GET /api/inventory/classes?q=texto`: hasta 50 clases de `[dayz] types_xml` (búsqueda sin distinguir mayúsculas). Sin `types_xml` responde `{"available": false, "classes": []}` y la interfaz usa un campo de texto libre.

Respuestas (formato al del snapshot: `{ok, status, result, data, source, taken_at, detail}`): `ok` → 200 con la foto nueva ya validada; `queued` → **202** con `id` y `pending: true`; `not_found`, `type_mismatch`, `bad_class`, `no_space`, `cancelled`, `expired`, `not_online`, `not_alive` → 200 con ese `result` (no son errores del panel); canal no vivo → 503; sin `confirm` → 400; `net`/`path`/`type`/`quantity` con formato inválido → 400.

- **Cola al reconectar**: si el jugador no está conectado, el mod encola la edición y responde `queued` (resultado no final). El panel deja la orden en `queued`, no consume su `outbox` y la vuelve a mirar cada 60 s con una tarea en segundo plano; mientras siga en cola no caduca por plazo: la cierra el mod cuando el jugador vuelve (aplicada, `not_found` «character changed» si el personaje es nuevo, `expired` a los 30 días) o el panel cuando se cancela.
- **Auditoría**: cada edición queda en `inventory_ops` con `type`, `net`/`path`, el resultado y las fotos de antes (la última foto válida que tuviera el panel de ese jugador) y de después, comprimidas con zlib. La tabla se migra sola si viene de la V2a (`ALTER TABLE`). Tras `not_found` o `type_mismatch` no se reintenta nada.
- El panel no escribe `players.db` ni `groups.json` para inventario: la fuente de verdad es el mod.

## V2c — incidencias (registro de eventos del mod)

Requiere `m_EventsEnabled = true` en la config del mod (por defecto está apagado): el mod escribe `SimpleGroup/events/events-<AAAAMMDD>.jsonl`, una línea JSON por evento. Sin esa carpeta, la bandeja queda vacía y `GET /api/incidents` lo dice (`ingest.status = "missing"`), sin error.

- Ingesta: el panel sigue todos los `events-*.jsonl` con offset por fichero en `panel.db` (tolerante a líneas a medio escribir y a truncados) y guarda cada línea válida en la tabla `events`. Los ficheros de más de 30 días (por la fecha del nombre) se borran con sus offsets; las filas quedan como historial.
- Reglas (`sgpanel/incidents.py`): `mod_read_only` y `save_failed` (críticas), `build_blocked_daily` (aviso, umbral `[incidents] build_blocked_per_day`) y `flag_expiring` (aviso, `[incidents] flag_expiry_hours`). Las de estado se cierran solas con `closed_by = "system"`; las de evento solo las cierra un admin con nota. Con la fuente de grupos en `absent` (SimpleGroup no instalado) ninguna de las reglas que dependen de los grupos abre nada: `mod_read_only` se cierra con la nota «SimpleGroup no está instalado», y `save_failed`/`flag_expiring` quedan sin evaluar.
- La regla de bandera necesita `m_FlagExpiresAt` (segundos Unix UTC) por grupo en `groups.json`, campo nuevo del mod. Si ningún grupo lo trae, la regla queda «no disponible» y la API explica por qué.
- `GET /api/incidents?state=open|seen|closed|all&severity=critical|warning&limit=` (sesión) devuelve `{incidents, count, counts, rules, ingest, evaluated_at, evaluated_iso}`. `POST /api/incidents/{id}/seen` y `POST /api/incidents/{id}/close {"note": "..."}` (sesión y CSRF; la nota es obligatoria, ≤ 500 caracteres) escriben en la incidencia y en la auditoría. `GET /api/state` añade `incidents: {open_critical, open_warning}` para el contador de la cabecera.
- Las reglas se evalúan al arrancar y cada `[incidents] interval_seconds` (30 s por defecto) en una tarea de fondo.

## Mapa

El repositorio **no** incluye ninguna imagen del juego (las texturas son de Bohemia Interactive). El mapa puede llegar por dos vías:

1. **Generada en el equipo del admin desde su DayZ.** El cliente portable sirve `GET /__client/map.png` en su proxy local: la primera vez monta el mapa desde `<DayZ>/addons/worlds_chernarusplus_data.pbo` (las 1024 teselas satélite `layers/S_<i>_<j>_lco.paa`, rejilla 32×32 de 512 px) en segundo plano y lo cachea en la carpeta de datos del cliente. Mientras se genera responde `503` con `Retry-After`; si no hay DayZ, o solo está el PBO del servidor dedicado (teselas stub de 8×8), responde `404`. La imagen nunca se pide ni se envía al servidor.
2. **Imagen propia servida por el servidor.** El backend del panel permite configurar una imagen propia del mundo en la sección `[map]` de `panel.toml`.

La generación también está disponible por línea de comandos, en cualquier equipo con DayZ instalado (autodetecta Steam por el registro y `libraryfolders.vdf`; `--pbo` para una ruta concreta):

```powershell
.venv\Scripts\python -m sgpanel map-from-game --out chernarus.png --max-size 4096
```

Decodifica el PBO y los PAA (DXT1/DXT3/DXT5, LZO1X y LZSS propios) con la biblioteca estándar y monta **solo las teselas** `S_<i>_<j>_lco` con el norte arriba, midiendo el solape en las costuras. Lee únicamente las cabeceras y el mipmap necesario de cada tesela (no carga los 281 MB del PBO en memoria). El PBO del servidor dedicado se detecta por sus teselas de 8×8 y se rechaza con un mensaje explícito. Los tests usan PBO/PAA sintéticos; las texturas reales no entran en el repo.

## Huella del certificado

En el primer arranque se genera el certificado autofirmado y se imprime su huella SHA-256 por consola. También queda en `<data_dir>/cert-fingerprint.txt` y se muestra en la página de login: los admins deben compararla con la que les pase el dueño antes de escribir la contraseña. Equivalente con la librería del proyecto:

```powershell
.venv\Scripts\python -c "from sgpanel import tls; print(tls.cert_fingerprint('data/cert.pem'))"
```

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```
