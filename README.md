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
- En `[dayz]`, configura `players_db` con el `players.db` de la misión activa. Por ejemplo, con `instanceId = 73` usa `mpmissions/dayzOffline.chernarusplus/storage_73/players.db`. El panel y el agente leen los grupos y vehículos de `storage_73/SimpleGroup/`, incluso al rotar el guardado. Si cambias de misión o de instancia, ajusta `players_db` y reinicia el panel o el agente.
- `profile_dir` sigue apuntando a la carpeta de `-profiles=` con `SimpleGroup/config.json`, eventos, canal de administración y registros `.ADM`. Si no hay un `players_db` dentro de una carpeta `storage_*`, se conserva la lectura antigua desde el perfil. Los instaladores admiten `-InstanceId` y asumen `1` al omitirlo.
- `adm_glob` selecciona los registros. `types_xml` es la ruta o el patrón de los `types.xml` de la misión para el buscador de clases de V2b. Vacío lo desactiva.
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
- Reglas (`sgpanel/incidents.py`): `mod_read_only` y `save_failed` (críticas), `build_blocked_daily` (aviso, umbral `[incidents] build_blocked_per_day`) y `flag_expiring` (aviso, `[incidents] flag_expiry_hours`); en el central, `group_online_limit` (crítica, más de `[incidents] group_online_max` miembros del mismo grupo conectados `group_online_minutes` minutos seguidos). Las de estado se cierran solas con `closed_by = "system"`; las de evento solo las cierra un admin con nota. Con la fuente de grupos en `absent` (SimpleGroup no instalado) ninguna de las reglas que dependen de los grupos abre nada: `mod_read_only` se cierra con la nota «SimpleGroup no está instalado», y `save_failed`/`flag_expiring` quedan sin evaluar.
- La regla de bandera necesita `m_FlagExpiresAt` (segundos Unix UTC) por grupo en `groups.json`, campo nuevo del mod. Si ningún grupo lo trae, la regla queda «no disponible» y la API explica por qué.
- `GET /api/incidents?state=open|seen|closed|all&severity=critical|warning&limit=` (sesión) devuelve `{incidents, count, counts, rules, ingest, evaluated_at, evaluated_iso}`. `POST /api/incidents/{id}/seen` y `POST /api/incidents/{id}/close {"note": "..."}` (sesión y CSRF; la nota es obligatoria, ≤ 500 caracteres) escriben en la incidencia y en la auditoría. `GET /api/state` añade `incidents: {open_critical, open_warning}` para el contador de la cabecera.
- Las reglas se evalúan al arrancar y cada `[incidents] interval_seconds` (30 s por defecto) en una tarea de fondo.

## Historial de los grupos

El central guarda lo que le pasa a cada grupo: cuándo se creó, quién entra y sale, los cambios de líder, de nombre y de nivel, y cuándo se sube o se baja la bandera. Lo deduce comparando cada foto con la anterior, así que por sí solo no sabe quién lo hizo ni ve lo que pasa entre dos fotos.

Para que salga también el autor, el motivo y la hora exacta hacen falta dos cosas: `m_EventsEnabled = true` en la config del mod y una versión de SimpleGroup que escriba los eventos de grupo (`docs/SPEC-V2.md` §3). En el panel no hay que configurar nada: basta con que el agente y el central lleven esta versión. Con un mod anterior, el historial sigue como siempre.

## La historia de un jugador

En el mapa, «Ver historia» enseña la ruta de un jugador por días o por runs, de que nace a que muere: por dónde fue, dónde paró y qué hizo en cada sitio. En el panel no hay que configurar nada. Las posiciones salen de dos sitios:

- **El registro del servidor (`.ADM`).** Casi cada línea dice dónde estaba el jugador. Con `adminLogPlayerList = 1` en `serverDZ.cfg`, el servidor apunta además dónde está cada uno cada 5 minutos: sin eso, de quien solo anda no se sabe nada.
- **StorageLogger**, si escribe `players.json` (`docs/STORAGELOGGER-PLAYERS.md`): un punto cada 30 segundos mientras se mueve.

Donde pasan más de 2 minutos sin datos, la línea sale discontinua: es lo más corto entre dos posiciones, no por dónde fue. Sin `players.json`, casi toda la ruta sale así.

## El mapa de calor

**Mapa → Mapa de calor** enseña qué hace la gente en el mapa a lo largo de los días: qué zonas se pisan más y cuáles no pisa nadie, por dónde van los caminos y qué viajes se repiten, dónde se pelea, dónde se cogen más cosas y adónde va quien acaba de aparecer. Se elige el periodo (24 horas, 7 días o 30) y las horas del día, se puede reproducir el día entero y comparar con los días de antes.

No hay que configurar nada, y el agente no cambia. El central lo cuenta en segundo plano con lo que ya guarda, empezando por lo más nuevo: la primera vez tarda unos minutos en ponerse al día y mientras se ve lo que lleva contado. Si un servidor cambia de mapa, lo contado en el anterior sigue saliendo hasta que pasan los días elegidos.

Las posiciones son las mismas que las de la historia de un jugador. Sin posición en vivo y sin `adminLogPlayerList = 1`, solo se sabe dónde está quien hace algo que el registro apunta, y las zonas y los caminos salen incompletos. Las muertes, los combates y lo que se coge del suelo no dependen de eso.

## Mapa

El repositorio **no** incluye ninguna textura del juego (son de Bohemia Interactive). La imagen del terreno puede llegar por dos vías:

1. **Generada en el equipo del admin desde su DayZ.** El cliente portable sirve `GET /__client/map.png` en su proxy local: la primera vez monta el mapa desde `<DayZ>/addons/worlds_chernarusplus_data.pbo` (las 1024 teselas satélite `layers/S_<i>_<j>_lco.paa`, rejilla 32×32 de 512 px) en segundo plano y lo cachea en la carpeta de datos del cliente. Mientras se genera responde `503` con `Retry-After`; si no hay DayZ, o solo está el PBO del servidor dedicado (teselas stub de 8×8), responde `404`. La imagen nunca se pide ni se envía al servidor.
2. **Imagen propia servida por el servidor.** El backend del panel permite configurar una imagen propia del mundo en la sección `[map]` de `panel.toml`.

La generación también está disponible por línea de comandos, en cualquier equipo con DayZ instalado (autodetecta Steam por el registro y `libraryfolders.vdf`; `--pbo` para una ruta concreta):

```powershell
.venv\Scripts\python -m sgpanel map-from-game --out chernarus.png --max-size 4096
```

Decodifica el PBO y los PAA (DXT1/DXT3/DXT5, LZO1X y LZSS propios) con la biblioteca estándar y monta **solo las teselas** `S_<i>_<j>_lco` con el norte arriba, midiendo el solape en las costuras. Lee únicamente las cabeceras y el mipmap necesario de cada tesela (no carga los 281 MB del PBO en memoria). El PBO del servidor dedicado se detecta por sus teselas de 8×8 y se rechaza con un mensaje explícito. Los tests usan PBO/PAA sintéticos; las texturas reales no entran en el repo.

### Zonas de botín

En **Mapa → Capas y leyenda → Zonas de botín** se pintan por encima del terreno los niveles de botín de la misión (de Tier 1 a Tier 4 y las zonas especiales). El bloque solo sale si el mapa tiene un catálogo configurado:

- **Chernarus:** va en `maps/chernarus-loot`, también dentro del zip del servidor. Sale de los ficheros de economía que publica Bohemia y conserva su licencia, ADPL-SA (sin uso comercial); el detalle está en su [NOTICE.md](maps/chernarus-loot/NOTICE.md).
- **Otro mapa,** o un Chernarus con el botín cambiado: se saca de la misión de tu servidor. Solo hacen falta dos de sus ficheros, `areaflags.map` y `cfglimitsdefinition.xml`:

```powershell
sgpanel-server.exe map-loot-tiers --mission C:\DayZServer\mpmissions\regular.namalsk --out maps\namalsk-loot
```

Tarda menos de un minuto. Está probado con las misiones de Chernarus, Livonia, Sakhal, Nasdara y Namalsk. Quien edita la economía con CE Tool puede usar su proyecto en lugar de la misión, con `--project CETool\namalsk.xml` y la carpeta `layers` al lado del XML.

Desde el código fuente, `python -m sgpanel` en lugar de `sgpanel-server.exe`. Después, apunta `loot_tiers` al `loot-tiers.json` generado: en [panel.example.toml](panel.example.toml) está cómo hacerlo en el panel local, para todo un mapa en el central y para un solo servidor. Si el catálogo falta o no vale, el panel no arranca y dice por qué.

## Huella del certificado

En el primer arranque se genera el certificado autofirmado y se imprime su huella SHA-256 por consola. También queda en `<data_dir>/cert-fingerprint.txt` y se muestra en la página de login: los admins deben compararla con la que les pase el dueño antes de escribir la contraseña. Equivalente con la librería del proyecto:

```powershell
.venv\Scripts\python -c "from sgpanel import tls; print(tls.cert_fingerprint('data/cert.pem'))"
```

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

### La interfaz, en un navegador

Las pruebas de `tests/navegador` abren el panel en un Chromium sin ventana y lo manejan como una persona, con ratón, con el dedo y con teclado. No necesitan ningún servidor: las respuestas de `/api` están grabadas. El CI las pasa en cada PR dos veces, con un navegador de hoy e imitando a Safari 16.4, el más antiguo que admite el panel (iPhone con iOS 16).

Hace falta Node 20 o posterior. La primera vez se instalan Playwright y su Chromium, en la versión que fija `package-lock.json`:

```powershell
npm ci --prefix tests/navegador --ignore-scripts
npm run --prefix tests/navegador navegador
```

Después, todo se pasa con una orden, y tarda unos dos minutos:

```powershell
node tests/navegador/puerta.cjs
node tests/navegador/puerta.cjs --viejo
```

La segunda es la de Safari 16.4. La puerta incluye los tests de los ficheros de la interfaz (`tests/test_*static*.py`) y mide si el mapa y la historia van fluidos en un móvil. Acaba en «PUERTA EN VERDE», o en rojo con lo que falla.

Mientras se cambia algo basta con una prueba, o con una de sus partes:

```powershell
node tests/navegador/puerta.cjs grupos mapa
node tests/navegador/grupos.cjs G2
```

- [`CONTRATOS.md`](tests/navegador/CONTRATOS.md) explica qué comprueba cada parte. Si un cambio lo contradice a propósito, el contrato y su prueba se cambian en la misma PR.
- Una prueba nueva espera a que aparezca lo que busca, no un tiempo fijo: en un equipo lento, la respuesta llega después. Con `$env:TARDE = 400` se retrasan todas las respuestas, y salen en rojo las pruebas que se fían de la suerte.
- `movil.cjs` compara la posición y el tamaño de cada pieza en escritorio con `escritorio.json`. Cuando el cambio es a propósito, se vuelve a grabar con `node tests/navegador/movil.cjs M7 --actualiza`.
- Con `$env:UI_SHOTS = ".test-data/capturas"`, cada prueba guarda capturas de pantalla en esa carpeta, que Git no sube.
- `CHROMIUM_PATH` usa otro Chromium y `PYTHON` otro Python (por defecto, el de `.venv`).
- Fuera de la puerta queda `toques.cjs`, que toca todos los botones de todas las secciones y busca los que solo fallan en un iPhone antiguo. Las órdenes están en su cabecera.
