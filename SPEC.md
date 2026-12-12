# SimpleGroup Panel — Spec V1

Estado: 2026-12-08. Spec de diseño de la V1.

## 0. Qué es

Servicio que corre **en la misma máquina que el servidor DayZ** y sirve un panel web por **HTTPS (certificado autofirmado, sin dominio)** en un puerto configurable, protegido por **contraseña**. Los admins entran desde cualquier sitio.

V1 = **solo lectura del estado + acciones que no necesitan tocar el mod**:
- leer ficheros del mod, `players.db` y el `.ADM`;
- echar a un jugador por **RCon BattlEye**;
- **resetear el personaje** de un jugador desconectado (ver §5.3; `delete` y `alive0` verificados en DayZ).

Fuera de V1: sacar de grupo, disolver grupo (necesitan el addon de servidor de V1.5: el mod no tiene override de admin, RPCs 74521600–629 exigen líder/miembro), mapa, incidencias, inventario (V2).

## 1. Stack [DESIGN]

- Python ≥3.11, FastAPI + uvicorn (TLS nativo con `ssl_keyfile`/`ssl_certfile`), SQLite propio (`panel.db`) para sesiones, auditoría y caché de identidades.
- Frontend: HTML + CSS + JS vanilla servido por el mismo proceso (sin build de Node). Una sola página «Consola».
- Multiplataforma (el SO del servidor aún no se conoce): nada de APIs Windows-only; rutas por config.
- Dependencias permitidas: `fastapi`, `uvicorn[standard]`, `cryptography` (generar cert), `argon2-cffi` (hash), `pytest`, `httpx`. Nada más sin justificarlo.

## 2. Configuración — `panel.toml` [DESIGN]

```toml
[server]
bind = "0.0.0.0"
port = 8443
data_dir = "./data"            # panel.db, cert, key

[auth]
password_hash = ""             # argon2; generado con `python -m sgpanel set-password`
max_failures = 5               # por IP
lockout_minutes = 15
session_hours = 12

[dayz]
profile_dir = ""               # carpeta -profiles= del servidor (contiene SimpleGroup/ y los .ADM)
players_db = ""                # .../mpmissions/<mision>/storage_1/players.db
adm_glob = "*.ADM"             # dentro de profile_dir

[rcon]
host = "127.0.0.1"
port = 2306
password = ""                  # o env SGPANEL_RCON_PASSWORD (gana el env)
```

**Fail-closed:** si `password_hash` está vacío, o falta `profile_dir`, el servicio **no arranca** (exit ≠ 0 con mensaje claro). Nunca sirve sin auth.

## 3. Seguridad [DESIGN]

- Primer arranque: si no hay cert/key en `data_dir`, genera RSA-2048 o EC P-256 autofirmado (SAN = IPs de la máquina + `localhost`), validez 825 días, y **imprime su huella SHA-256** en consola y en `data_dir/cert-fingerprint.txt`. La página de login muestra la huella (los admins la comparan con la que les pasó el dueño).
- Login: una única contraseña compartida (V1). Hash argon2id. Cookie de sesión aleatoria (32 B), `Secure; HttpOnly; SameSite=Strict`, guardada hasheada en `panel.db`.
- Bloqueo: `max_failures` fallos por IP en 15 min → 429 durante `lockout_minutes`. Comparación en tiempo constante.
- Toda ruta salvo `/login`, `/static/login*` exige sesión válida → si no, 401/redirect. **Por defecto denegar:** las rutas nuevas nacen protegidas (dependencia global, no por ruta).
- Acciones (POST) con token CSRF (doble envío) y confirmación explícita en la UI.
- Cabeceras: HSTS, `X-Frame-Options: DENY`, CSP `default-src 'self'`.
- Auditoría: cada login (ok/fallo, IP) y cada acción (quién = id de sesión+IP, qué, objetivo, resultado) en tabla `audit` de `panel.db`. Visible en la consola.
- El panel **no** sirve nunca la contraseña RCon ni ficheros arbitrarios (sin rutas de descarga genéricas).

## 4. Fuentes de datos (lectura) [DESIGN salvo citas]

Todas se leen **sin bloquear al juego**: abrir, leer, cerrar; reintentar si el fichero está a medio escribir. Nunca escribir en ellas salvo §5.3.

### 4.1 `groups.json` (`$profile:SimpleGroup/groups.json`)
- Formato v2, ver `refs/LFPG_GroupsStorage.c` (copia de `SimpleGroup/scripts/3_Game/`; leer entero: `Digest` ≈:30-50, construcción del envelope ≈:160-190) y DTOs en `refs/LFPG_GroupData.c:15-82,243-246`.
- Envelope: `m_Version=2, m_ExpectedGroups, m_Digest="adler32:<b>:<a>", m_PayloadBytes, m_PayloadParts[]`. Payload = concatenación de partes = JSON v1 `{m_Version:1, m_Groups:[...]}`. **Verificar** `m_PayloadBytes` (bytes UTF-8) y el digest (nota el orden `b:a`) y que `len(m_Groups)==m_ExpectedGroups`. Si no verifica → probar `groups.json.bak`; si tampoco → banner rojo «groups.json ilegible».
- Campos por grupo: `m_GroupID, m_GroupName, m_LeaderUID (Steam64), m_Members[{m_PlayerUID, m_PlayerName, m_JoinTimestamp}], m_Tier, m_DeployedCount, m_GardenPlotCount, m_FlagPosition[x,y,z]` (+ `m_DeployedItemNames`, `m_GardenItemNames` si aparecen).
- **Trampa:** `m_JoinTimestamp` son ms desde el arranque del servidor (`GetGame().GetTime()`, `LFPG_GroupManager.c:2035`), no epoch. Mostrarlo como «uptime al unirse», nunca como fecha.
- Si existe `groups.json.corrupt` o el log dice READ ONLY → banner rojo (el mod no guardará grupos esta sesión).
- **Estados de la fuente** (`sgpanel/sources/groups.py`, `GroupsState.status`): `ok`, `backup` (se usa `groups.json.bak`), `unreadable` (no verifica ni con `.bak`), `missing` (el mod está instalado —existe `SimpleGroup/`— pero falta `groups.json`) y `absent` (**SimpleGroup no está instalado**: bajo `profile_dir` no existen ni la carpeta `SimpleGroup/` ni `groups.json`, o no hay `profile_dir`). `absent` no es un fallo: no abre incidencia, `red` es `false` y la salud expone `groups.status = "absent"` para que la interfaz esconda la pestaña de Grupos. `missing` y `unreadable` siguen siendo rojos y abren `mod_read_only`: un `groups.json` desaparecido con el mod instalado es un problema real.
- Ejemplo para tests: `tests/fixtures/groups.json` (sacado de un servidor de pruebas, con identificadores anonimizados).

### 4.2 `vehicles.json` y `config.json`
- `vehicles.json`: `{m_Version:1, m_Queues:[{m_GroupID, m_Vehicles:["a:b:c:d", ...]}]}` → nº de vehículos protegidos por grupo. Fixture: misma carpeta.
- `config.json`: mostrar en solo lectura los límites relevantes (`m_MaxGroupSize`, `m_TierDeployLimits`, radios, `m_ValidationTickSeconds`). Fixture: misma carpeta. Sin hot reload en el mod → la UI lo dice.

### 4.3 `players.db` (SQLite vanilla)
- Esquema verificado (sobre un `players.db` de un servidor de pruebas): `Players(Id INTEGER PK, Alive INTEGER NOT NULL, UID CHAR(64) UNIQUE NOT NULL, Data BLOB NULL)`, `journal_mode=delete`. Muerto = `Alive=0, Data NULL`.
- Lectura: `sqlite3.connect("file:...?mode=ro", uri=True)` con `timeout=2`. Solo `Id, Alive, UID, length(Data)`. **Nunca parsear ni editar el blob `Data`**.
- `UID` no es Steam64: es igual al `id=` del ADM (verificado, ver §4.4). `UID = urlsafe_b64encode(sha256(str(steam64)))` está **verificado** con pares reales (Steam64 del RPT frente al `id=` del ADM del mismo jugador); `identity.steam64_to_uid()` lo implementa y `tests/test_identity.py` lo cubre con un par sintético.

### 4.4 `.ADM` (`-adminlog` activo)
- Último `.ADM` del `profile_dir`. Tail incremental (guardar offset por fichero en `panel.db`; si el fichero cambia → empezar el nuevo).
- El `id=` del ADM es `identity.GetId()` (scripts vanilla `4_world/plugins/pluginbase/pluginadminlog.c:86`).
- Formato verificado (fixture `tests/fixtures/sample.ADM`, de dos servidores DayZDiag reales): `HH:MM:SS | Player "<nombre>" (id=<id44> pos=<x, y, z>) is connected`, `... has been disconnected`, `... performed <Emote>`. La cabecera del fichero trae la fecha (`AdminLog started on YYYY-MM-DD at HH:MM:SS`): la hora de cada línea se combina con ella (si la hora retrocede, día+1).
- Solo connect/disconnect están verificados. Cualquier otra línea `Player "..." (id=... pos=...)` se guarda como evento genérico (texto tras el paréntesis). **No inventar formatos de muerte**: sin muestra, no se parsean como muerte.
- **Identidad verificada:** el `id=` del ADM es igual al `UID` de `players.db` (mismo valor en los dos fixtures). Formato: base64 urlsafe con padding, 44 caracteres.

### 4.5 RCon BattlEye
- Protocolo BE RCon v2 sobre UDP (login 0x00, comando 0x01, mensaje servidor 0x02 con ack; cabecera `'B','E'` + CRC32 LE + 0xFF). Implementación propia en `rcon.py` (~150 líneas), sin dependencias.
- Uso V1: `players` (lista online: nº, IP, ping, GUID, nombre) cada 15-30 s; `kick <n> <motivo>`.
- **GUID BE** = `md5(b"BE" + steam64.to_bytes(8,"little")).hexdigest()` (**hipótesis**; autoverificación: al arrancar y cada lista, cruzar los GUID de RCon con los calculados desde los Steam64 de los grupos; mostrar en salud «identidades BE: n/n cuadran»).

## 5. Pantalla «Consola» y acciones

### 5.1 Layout
- **Banner de salud** arriba: estado de `groups.json` (OK / backup usado / ilegible / READ ONLY), RCon (conectado / fallo), edad del último `.ADM` leído, «identidades BE cuadran», reloj del servidor.
- **Pestaña Jugadores:** tabla (nombre, online sí/no, Steam64 si se conoce, grupo, rol líder/miembro, Alive en players.db, última conexión/desconexión del ADM con posición). Buscador. Click → panel lateral con detalle + botones.
- **Pestaña Grupos:** tabla (nombre, líder, nº miembros/máx, tier, desplegables usados/límite del tier, parcelas, vehículos protegidos, posición de la bandera, miembros online). Click → miembros.
- **Pestaña Auditoría:** últimas 200 entradas de `audit`.
- Refresco: polling cada 15 s a `/api/state` (JSON); sin websockets en V1.

### 5.2 Echar (kick) — V1
- Solo si el jugador está online en la lista RCon. POST `/api/players/{steam64}/kick {reason}` → resolver nº de RCon por GUID → `kick`. Auditar. Si el GUID no casa → 409 con explicación, no adivinar por nombre.

### 5.3 Resetear personaje — V1 (verificado en DayZ)
- Precondición dura: jugador **no** está en la lista RCon `players` (si RCon falla → denegar: fail-closed).
- Antes de tocar: copia de seguridad de `players.db` con timestamp en `data_dir/backups/` (rotar, guardar 20).
- Operación por `[reset] mode`: `delete` (defecto, `DELETE FROM Players WHERE UID=?`), `alive0` (`UPDATE Players SET Alive=0 WHERE UID=?`), `queued` (cola «al próximo reinicio») o `pending` (botón deshabilitado, la API devuelve 409).
- Verificación de `alive0` (DayZDiag, 2026-12-09, servidor parado al editar): con `Alive=0` el jugador entra con un personaje nuevo (otra clase, punto inicial, sin el objeto de control); el control restaurando `Alive=1` devuelve el personaje anterior con su posición y su objeto. Sin probar: editar con el servidor en marcha y el jugador desconectado, que es el caso del panel (por eso las precondiciones RCon + ADM).
- Auditar con el resultado y la ruta del backup.

## 6. Estructura

```
SimpleGroupPanel/
  SPEC.md  GATES.md  README.md  pyproject.toml  panel.example.toml
  sgpanel/  __main__.py app.py config.py auth.py tls.py audit.py
            sources/groups.py vehicles.py modconfig.py playersdb.py adm.py
            identity.py rcon.py actions.py static/ (index.html, app.js, app.css, login.html)
  tests/    fixtures/ + test_*.py
```

## 7. Gates (VERDE mecánico) — detalle en GATES.md

1. `python -m pytest -q` sale 0 con ≥1 test por módulo de `sources/`, `identity.py`, `rcon.py` (contra un servidor UDP falso en el test), `auth.py`.
2. Parser de `groups.json`: fixture real verifica digest y bytes; fixture con 1 byte cambiado → error de integridad; fixture sin `.bak` y corrupto → estado «ilegible».
3. Fail-closed: arrancar con `password_hash=""` → exit ≠ 0. Petición sin cookie a `/api/state` → 401. Rutas registradas sin dependencia de auth: test que recorre `app.routes` y falla si alguna fuera de la lista blanca no está protegida.
4. Bloqueo: 5 logins fallidos desde la misma IP → el 6º (aunque sea correcto) da 429.
5. Arranque real: `python -m sgpanel --config tests/fixtures/panel.test.toml` levanta HTTPS en un puerto libre; `curl -k https://127.0.0.1:<p>/login` → 200; huella SHA-256 impresa coincide con `openssl x509 -fingerprint -sha256` del cert.
6. Reset con `mode="pending"` → 409; con jugador online (RCon falso) → 409; con RCon caído → 503. Nunca toca la BD en esos casos (checksum de la fixture igual antes/después).

Tope: 3 rondas de revisión; cierra el gate, no el revisor.

## 8. Fuera de alcance V1 (no implementar)

Ban, mapa, incidencias, inventario, multiusuario/roles, despliegue como servicio del SO (README explica arranque manual).

**V1.5:** sacar de grupo y disolver grupo **ya no están fuera de alcance**. Se implementan como órdenes panel → mod por ficheros, con el contrato en [`docs/ADMIN-QUEUE.md`](docs/ADMIN-QUEUE.md) (canal `SimpleGroup/admin/`, plazos y códigos de resultado). El panel nunca escribe `groups.json`: encola la orden y el mod la aplica con su propio `LFPG_GroupManager`.
