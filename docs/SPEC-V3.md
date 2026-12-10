# V3: acceso con Steam, permisos, auditoría de sesiones y ficha única — especificación

Estado: borrador del 2026-12-10, a partir del council de ese día y las decisiones del dueño (§16). Nada
implementado. Base de código: `feat/v2c-panel` (V2 completa en el panel).

Notación: **[EXACT]** = firma o contrato que los encargos deben respetar al pie de la letra (otros carriles
dependen de él). **[DESIGN]** = intención; el implementador elige los detalles y los justifica en su entrega.

## 0. Alcance y fases

| Fase | Qué | Mod |
|---|---|---|
| **V3a** acceso | Dominio + TLS de confianza, login Steam, usuarios y permisos, sesiones con cierre registrado, auditoría por persona, límite de peticiones | No |
| **V3b** ficha única | Una ficha de personaje para el jugador (la suya) y para el admin (cualquiera), con estadísticas que no necesitan el mod | No (usa la foto V2a) |
| **V3c** vigilancia | Regla «conectado al panel y jugando», vistas de sesiones y auditoría con filtros | No |
| **V3d** estadísticas del mod (opcional) | Vitales, foto marcada al morir, eventos de muerte | Sí |

V3a–V3c no tocan el mod y avanzan en paralelo con el cierre de V2.

**Fuera de V3:** bans contra CFTools; telemetría en vivo del mapa (posiciones de jugadores online).

## 1. Despliegue [DESIGN]

- Dominio dinámico (decisión del dueño), p. ej. DuckDNS, apuntando a la IP pública del servidor DayZ.
- **Caddy** delante, con certificado Let's Encrypt automático. Puertos 80 y 443 abiertos hacia el servidor.
- El panel escucha en `127.0.0.1` y Caddy le reenvía. El cliente portable deja de ser la vía de acceso
  (queda para generar la imagen del mapa y como herramienta de V2).
- El servicio deja de correr como SYSTEM: cuenta de servicio con permisos solo sobre el perfil del servidor,
  `players.db` (reset), la carpeta de datos del panel y su configuración.
- El panel necesita salida HTTPS a `steamcommunity.com` (verificación OpenID).

## 2. Configuración nueva [EXACT]

```toml
[server]
bind = "127.0.0.1"                 # V3: por defecto loopback
port = 8443
public_url = "https://panel.example.duckdns.org"   # obligatoria con [auth] mode = "steam"
trusted_proxies = ["127.0.0.1/32", "::1/128"]      # solo de estos peers se cree X-Forwarded-For
tls = "proxy"                      # "proxy" (Caddy termina TLS, el panel sirve HTTP en loopback) | "self" (V2)

[auth]
mode = "steam"                     # "steam" (V3) | "password" (V2, compatibilidad)
owner_steam64 = ["76561190000000001"]   # uno o más; dueños irrevocables
idle_minutes = 30
absolute_hours = 12
emergency_password = false         # si true, /login por contraseña solo desde loopback
password_hash = ""                 # solo se usa con emergency_password o mode = "password"

[ratelimit]
per_ip_per_minute = 120
login_per_ip_per_minute = 10

[conflict]
scope = "privileged"               # "privileged" (cuentas con algún permiso) | "all"
include_owner = true
grace_seconds = 60
recent_logout_minutes = 0          # >0 activa el aviso menor «salió del panel y entró al juego»

[audit]
retention_days = 180
```

Arranque fail-closed (amplía `validate()`): con `mode = "steam"` hace falta `public_url` https y al menos un
`owner_steam64` válido (`^7656119[0-9]{10}$`); con `tls = "proxy"`, `bind` debe ser loopback. Con
`mode = "password"` el panel se comporta como V2.

## 3. Login con Steam (OpenID 2.0) [EXACT salvo indicado]

Rutas públicas nuevas (en la lista blanca): `GET /auth/steam`, `GET /auth/steam/return`, `GET /login`
(página con el botón), `GET /static/login.*`.

1. `GET /auth/steam`: genera `state` (32 bytes aleatorios, urlsafe), lo guarda en la cookie `sgp_oid`
   (`HttpOnly; Secure; SameSite=Lax; Path=/auth/steam; Max-Age=600`) y redirige (303) a
   `https://steamcommunity.com/openid/login` con `openid.ns=http://specs.openid.net/auth/2.0`,
   `openid.mode=checkid_setup`, `openid.claimed_id` e `openid.identity` =
   `http://specs.openid.net/auth/2.0/identifier_select`, `openid.return_to = {public_url}/auth/steam/return?state={state}`
   y `openid.realm = {public_url}/`. `return_to` y `realm` salen **solo** de `public_url`, nunca de `Host`.
2. `GET /auth/steam/return`, en este orden; cualquier fallo = 403 con página de error, sin sesión, auditado
   como `login_failed` con el motivo:
   1. `state` de la query == cookie `sgp_oid` (comparación en tiempo constante); la cookie se borra.
   2. `openid.mode == "id_res"`.
   3. `openid.return_to` empieza exactamente por `{public_url}/auth/steam/return`.
   4. `openid.op_endpoint == "https://steamcommunity.com/openid/login"`.
   5. `openid.claimed_id` casa con `^https://steamcommunity\.com/openid/id/(7656119[0-9]{10})$` e
      `openid.identity` es igual.
   6. `openid.signed` incluye `op_endpoint,claimed_id,identity,return_to,response_nonce,assoc_handle`.
   7. `openid.response_nonce` no visto antes (tabla `openid_nonces`, se guarda 1 día).
   8. POST servidor a servidor a `op_endpoint` con los mismos parámetros y `openid.mode=check_authentication`;
      la respuesta debe contener la línea `is_valid:true`. TLS verificado, timeout 10 s.
3. Éxito: alta o actualización en `users`, se abre sesión (§5), cookie de sesión `SameSite=Lax`, y se responde
   200 con una página propia mínima que redirige a `/` (no un 302 directo, para que la cookie de sesión viaje en
   la siguiente navegación de mismo sitio). Cookie CSRF como en V2.
4. Una cuenta `disabled` no abre sesión (403, `login_denied`).

Sin clave de API de Steam: el nombre visible sale del ADM, de `groups.json` o del propio usuario.

## 4. Usuarios y permisos [EXACT]

Tablas en `panel.db`:

```sql
CREATE TABLE IF NOT EXISTS users (
    steam64    TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    first_seen REAL NOT NULL,
    last_login REAL NOT NULL,
    disabled   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS grants (
    steam64    TEXT NOT NULL,
    perm       TEXT NOT NULL,
    granted_by TEXT NOT NULL,
    granted_at REAL NOT NULL,
    PRIMARY KEY (steam64, perm)
);
```

Catálogo de permisos (cerrado; un permiso desconocido es error):

| Permiso | Habilita |
|---|---|
| `players.view` | lista de jugadores, ficha ajena, `/api/state` completo |
| `map.view` | mapa global (`/api/map`, `/api/map/image`) |
| `inventory.view` | foto en vivo de un jugador, pendientes |
| `inventory.edit` | quitar, añadir, cancelar pendientes |
| `players.kick` | kick |
| `players.ban` | ban y desban |
| `players.reset` | reset de personaje |
| `groups.manage` | disolver grupo, sacar miembro |
| `incidents.view` | ver incidencias |
| `incidents.manage` | marcar vista y cerrar |
| `audit.view` | auditoría y sesiones de todos |
| `users.view` | lista de usuarios y sus permisos |
| `perms.grant` | conceder y revocar permisos |

- **Dueño**: Steam64 en `owner_steam64`. Tiene todos los permisos implícitos; no se puede revocar, deshabilitar
  ni quitarle nada desde la interfaz.
- **Registrado sin permisos**: solo ve su propia ficha (`self`).
- **Conceder** (decisión por defecto, §16): requiere `perms.grant` y solo permisos que el concedente tiene;
  `perms.grant` solo lo concede un dueño. Revocar sigue la misma regla. Nadie se modifica a sí mismo.
- Roles = plantillas en la interfaz (p. ej. «Moderador» = `players.view, map.view, inventory.view,
  incidents.view, players.kick`); en la base solo hay permisos sueltos.
- Los permisos se leen de la base en **cada petición** (no van en la cookie): revocar tiene efecto inmediato.
- Conceder y revocar se auditan en la misma transacción que el cambio.

## 5. Sesiones [EXACT]

```sql
CREATE TABLE IF NOT EXISTS user_sessions (
    session_id    TEXT PRIMARY KEY,      -- público, 16 hex, distinto del token
    token_hash    TEXT NOT NULL UNIQUE,  -- sha256 del token de la cookie
    steam64       TEXT NOT NULL,         -- '' para la sesión de emergencia
    kind          TEXT NOT NULL,         -- steam | emergency | password
    ip            TEXT NOT NULL DEFAULT '',
    user_agent    TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL,
    last_activity REAL NOT NULL,         -- actividad humana, no sondeo
    last_seen     REAL NOT NULL,         -- cualquier petición autenticada
    ended_at      REAL,                  -- NULL = abierta
    end_reason    TEXT                   -- logout | idle_timeout | absolute_timeout | revoked | disabled
);
```

- Vence por inactividad cuando `now - last_activity > idle_minutes`, y en absoluto cuando
  `now - created_at > absolute_hours`. La hora de cierre registrada es la del vencimiento
  (`last_activity + idle` o `created_at + absolute`), no la de detección.
- **Actividad humana**: los POST de acción y `POST /api/session/touch` (el frontend lo envía con interacción
  real, como mucho una vez por minuto). Los GET de sondeo (`/api/state`, `/api/incidents`, ...) solo actualizan
  `last_seen`.
- Barrido: tarea en `lifespan` cada 30 s y al arrancar; cierra las vencidas y registra el evento de auditoría
  (`session_end`, motivo). Cerrar una sesión es idempotente: la primera transición gana (`UPDATE ... WHERE
  ended_at IS NULL`) y solo esa escribe auditoría.
- `POST /logout` (CSRF) cierra con `logout`. Revocar permisos no cierra sesiones; deshabilitar un usuario sí
  (`disabled`), y el dueño puede cerrar una sesión concreta (`revoked`).
- La tabla `sessions` de V2 se conserva para `mode = "password"`.

## 6. Auditoría [EXACT para columnas y consulta]

Migración aditiva de `audit` (patrón de `audit._migrate`): columnas `steam64 TEXT DEFAULT ''`,
`session_id TEXT DEFAULT ''`, `ip TEXT DEFAULT ''`. `actor` se mantiene para filas V2 y para texto libre.

Se audita:
- `login_ok`, `login_failed` (motivo), `login_denied`, `session_end` (motivo).
- Toda mutación (las de V2 más conceder, revocar, deshabilitar, cerrar sesión ajena), con resultado.
- Lecturas sensibles: abrir una ficha ajena, pedir una foto en vivo, abrir el mapa global (una vez por sesión y
  objetivo cada 10 minutos, no por refresco).
- Para órdenes al mod: la intención se registra **antes** de escribir el `inbox/`, y el resultado después.

`GET /api/audit` con filtros `steam64`, `action`, `since`, `until` (ISO UTC), `before_id`, `limit` (≤ 500);
horas en ISO 8601 UTC. `GET /api/sessions` con `active=1` o historial filtrado por `steam64`. Retención:
`retention_days`, purga diaria.

## 7. Autorización por ruta [EXACT]

Cada ruta declara una política: `public`, `self` (cualquier sesión válida; el objetivo sale de la sesión), o
`perm:<permiso>`. El arranque **falla** si una ruta registrada no tiene política (amplía
`unprotected_routes`). Las escrituras siguen exigiendo CSRF. Fallo de permiso: 403 `{"detail": "permiso
requerido: <perm>"}`, sin efectos (no se escribe en `inbox/`, no se llama a RCon).

| Ruta | Política |
|---|---|
| `GET /login`, `GET /auth/steam`, `GET /auth/steam/return`, `GET /static/login.*`, `POST /login` (solo emergencia, solo loopback) | public |
| `GET /`, `GET /static/app.*`, `POST /logout`, `POST /api/session/touch`, `GET /api/me`, `GET /api/me/card` | self |
| `GET /api/state` | self: devuelve solo `me` y salud mínima; con `players.view`, el estado completo |
| `GET /api/players/{steam64}/card` | self si es el propio Steam64; si no, `players.view` |
| `GET /api/map`, `GET /api/map/image` | `map.view` (la ficha propia usa su propio marcador, §8) |
| `GET /api/audit`, `GET /api/sessions` (de todos) | `audit.view` |
| `GET /api/me/sessions` | self |
| `POST /api/players/{steam64}/kick` | `players.kick` |
| `POST /api/players/{steam64}/reset` | `players.reset` |
| `GET /api/bans`, `POST /api/players/{steam64}/ban`, `POST /api/bans/guid/{guid}/remove` | `players.ban` |
| `POST /api/groups/{id}/dissolve`, `POST /api/groups/{id}/members/{steam64}/remove` | `groups.manage` |
| `GET /api/orders/{order_id}` | el permiso de la acción de esa orden (se comprueba antes de resolverla) |
| `POST /api/players/{steam64}/inventory/snapshot`, `GET .../inventory/pending` | `inventory.view` |
| `POST .../inventory/remove`, `.../add`, `.../pending/{id}/cancel`, `GET /api/inventory/classes` | `inventory.edit` |
| `GET /api/incidents` | `incidents.view` |
| `POST /api/incidents/{id}/seen`, `.../close` | `incidents.manage` |
| `GET /api/users` | `users.view` |
| `POST /api/users/{steam64}/grants`, `DELETE /api/users/{steam64}/grants/{perm}` | `perms.grant` (+ regla §4) |
| `POST /api/users/{steam64}/disable`, `POST /api/sessions/{session_id}/close` | dueño |

`GET /api/me` [EXACT]: `{"steam64", "name", "owner": bool, "perms": [..], "session": {"session_id",
"created_at", "idle_minutes", "absolute_hours"}}`.

## 8. Ficha única [EXACT para el JSON]

Un solo contrato para `GET /api/me/card` y `GET /api/players/{steam64}/card`. El servidor **omite** los bloques
que la sesión no puede ver; la interfaz es la misma en los dos casos y se abre desde cualquier sitio (jugadores,
grupos, mapa, incidencias, auditoría, búsqueda).

```json
{
  "steam64": "76561190000000001",
  "uid": "...",
  "name": "Dev",
  "self": true,
  "alive": true,                     // players.db Alive; null si no hay fila o la fuente falla
  "online": false,                   // RCon/ADM; null si no se sabe
  "last_disconnect": {"at": "2026-12-10T12:03:26Z", "pos": [x, y, z], "source": "snapshot|adm"},
  "equipment": {"taken_at": "...", "source": "disconnect|live", "stale": false, "truncated": false,
                "items": <foto V2 validada>, "count": 7},
  "group": {"id": "...", "name": "...", "role": "...", "tier": 2},
  "stats": {"connections_30d": 12, "played_seconds_30d": 86400, "played_seconds_total": 360000,
            "first_seen": "...", "last_seen": "...", "names": ["Dev"], "coverage_since": "..."},
  "admin": {                         // solo con players.view
    "incidents": [...], "build_blocked_30d": 3, "admin_actions": [...], "inventory_ops": [...]
  },
  "actions": ["kick", "ban", "reset", "inventory.snapshot", "inventory.edit"]  // según permisos
}
```

- **Equipo** para el propio jugador: solo la foto guardada (`admin/snapshots/<steam64>.json`, o la última de
  `inventory_photos`), **nunca** una orden al mod. `stale = true` si `alive` es false y la foto es anterior a
  la muerte conocida, o si tiene más de 7 días; la interfaz lo dice («última foto, del …»).
- **Mapa propio**: la ficha lleva su marcador (`last_disconnect.pos`) y usa la imagen de `[map] image` si está
  configurada; sin ella, rejilla. Nunca otras posiciones.
- `stats` sale del ADM persistido (§9). `coverage_since` = primer evento ADM guardado; la interfaz avisa de que
  antes no hay datos.

## 9. ADM persistido e identidad [EXACT para tablas]

```sql
CREATE TABLE IF NOT EXISTS adm_events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    key     TEXT NOT NULL UNIQUE,   -- sha256(fichero|hora|uid|kind|texto): ingesta idempotente
    at      REAL NOT NULL,          -- unix UTC
    uid     TEXT NOT NULL,
    name    TEXT NOT NULL,
    kind    TEXT NOT NULL,          -- connected | disconnected
    x REAL, y REAL, z REAL
);
CREATE TABLE IF NOT EXISTS uid_map (
    uid     TEXT PRIMARY KEY,
    steam64 TEXT NOT NULL,
    source  TEXT NOT NULL,          -- group | user | snapshot | event
    seen_at REAL NOT NULL
);
```

- Se guardan solo `connected` y `disconnected` (los únicos formatos verificados). Sesión de juego = par
  connected → disconnected del mismo UID; un `connected` sin cierre se cierra al siguiente `connected` o al
  reinicio del ADM y no suma tiempo.
- `uid_map` se alimenta de `groups.json`, de `users`, de los nombres de fichero de fotos y de los eventos del
  mod, con `identity.steam64_to_uid`. Permite abrir la ficha de un jugador sin grupo.

## 10. Alerta «conectado al panel y jugando» [EXACT para la regla]

- Regla nueva `panel_while_playing` en la bandeja de V2c.
- **Sesión viva en el panel**: `ended_at IS NULL` y `now - last_seen <= 90 s`.
- **Jugando**: el Steam64 está online según RCon (`steam64_to_guid`) **o** según el ADM persistido (último
  evento del UID = `connected`). Si las dos fuentes fallan, la regla no se evalúa (como la de bandera).
- Alcance según `[conflict] scope` (por defecto solo cuentas con algún permiso; el dueño incluido).
- Un aviso por episodio: `entity_key = "player:<steam64>"`; se abre tras `grace_seconds` de solape continuo, se
  actualiza mientras dure y se resuelve al terminar el solape. Evidencia: sesiones implicadas, IP, primera y
  última hora de solape, acciones y lecturas sensibles durante el solape, salud de las fuentes.
- Opcional (`recent_logout_minutes > 0`): aviso menor si alguien conecta al juego menos de N minutos después de
  cerrar su sesión del panel.

## 11. Límite de peticiones e IP real [DESIGN]

- IP del cliente: `X-Forwarded-For` solo si el peer TCP está en `trusted_proxies` (último salto no confiable);
  si no, el peer.
- Token bucket en memoria por IP y por Steam64; `/auth/steam*` y `/login` con su propio límite. 429 al pasar.
- Tamaño máximo del cuerpo de las peticiones: 64 KB.

## 12. Acceso de emergencia [EXACT]

Con `emergency_password = true`, `POST /login` con la contraseña de V2 funciona **solo** si el peer es loopback
(sin mirar cabeceras). Abre una sesión `kind = emergency` con permisos de dueño, auditada como
`steam64 = ''`, `actor = "emergency"`. Con `false`, `POST /login` responde 404.

## 13. Módulos y firmas [EXACT]

Cada módulo nuevo trae su test. Ninguno importa `app.py`. Los tiempos se inyectan (`now: float`), y el acceso
a red se inyecta como función para poder probar sin red.

```python
# sgpanel/steam_openid.py
class OpenIdError(Exception): ...            # .reason: str (corto, para auditoría)
def new_state() -> str
def redirect_url(public_url: str, state: str) -> str
def verify_return(params: Mapping[str, str], public_url: str, state_cookie: str | None, *,
                  post: Callable[[str, dict[str, str]], str],
                  nonce_seen: Callable[[str], bool]) -> str        # devuelve steam64 o lanza OpenIdError
def http_post(url: str, data: dict[str, str], timeout: float = 10.0) -> str   # urllib, TLS verificado

# sgpanel/perms.py
PERMISSIONS: tuple[str, ...]
ROLE_TEMPLATES: dict[str, tuple[str, ...]]
def effective(granted: Iterable[str], is_owner: bool) -> frozenset[str]
def can_grant(actor_perms: frozenset[str], actor_is_owner: bool, perm: str,
              target_is_owner: bool, actor_steam64: str, target_steam64: str) -> tuple[bool, str]

# sgpanel/users.py
def init(db: Path) -> None
def record_login(db: Path, steam64: str, name: str, now: float) -> None
def get(db: Path, steam64: str) -> dict | None
def list_users(db: Path) -> list[dict]
def grants_of(db: Path, steam64: str) -> frozenset[str]
def grant(db: Path, steam64: str, perm: str, by: str, now: float) -> None
def revoke(db: Path, steam64: str, perm: str) -> bool
def set_disabled(db: Path, steam64: str, disabled: bool) -> None

# sgpanel/sessions.py
@dataclass(frozen=True)
class SessionInfo: session_id: str; steam64: str; kind: str; ip: str; created_at: float; last_activity: float
def init(db: Path) -> None
def open_session(db: Path, steam64: str, kind: str, ip: str, user_agent: str, now: float) -> tuple[str, SessionInfo]
def validate(db: Path, token: str | None, now: float, idle_s: float, absolute_s: float,
             activity: bool) -> SessionInfo | None   # vencida -> la cierra (evento) y devuelve None
def close(db: Path, session_id: str, reason: str, at: float) -> bool   # True solo si la cerró esta llamada
def sweep(db: Path, now: float, idle_s: float, absolute_s: float) -> list[tuple[str, str, float]]
def active(db: Path, now: float, seen_within_s: float | None = None) -> list[SessionInfo]
def history(db: Path, steam64: str | None, limit: int, before: float | None) -> list[dict]

# sgpanel/netguard.py
def client_ip(peer: str, forwarded_for: str | None, trusted: Sequence[str]) -> str
class RateLimiter:
    def __init__(self, per_minute: int, burst: int | None = None) -> None
    def allow(self, key: str, now: float) -> bool

# sgpanel/sources/admstore.py
def init(db: Path) -> None
def ingest(db: Path, file: str, events: Iterable[AdmEvent]) -> int          # nuevos insertados
def stats(db: Path, uid: str, now: float, window_days: int = 30) -> dict     # claves de card.stats
def last_disconnect(db: Path, uid: str) -> dict | None                        # {"at", "pos"}
def last_state(db: Path, uid: str) -> str | None                              # connected | disconnected

# sgpanel/identitymap.py
def init(db: Path) -> None
def remember(db: Path, steam64: str, source: str, now: float) -> str          # devuelve el uid
def steam64_for(db: Path, uid: str) -> str | None

# sgpanel/sources/snapshots.py
def read_saved(profile_dir: Path, steam64: str, max_bytes: int = 262144) -> dict | None
    # admin/snapshots/<steam64>.json; valida con inventory.validate_snapshot; comprueba que el steam64
    # interno coincide; fichero a medio escribir o inválido -> None (y log), nunca excepción

# sgpanel/conflict.py
@dataclass(frozen=True)
class Overlap: steam64: str; session_ids: tuple[str, ...]; sources: tuple[str, ...]
def overlaps(sessions: Sequence[SessionInfo], online_rcon: set[str] | None,
             online_adm: set[str] | None, in_scope: Callable[[str], bool]) -> list[Overlap] | None
    # None = ninguna fuente disponible (la regla no se evalúa)
```

## 14. Puertas (VERDE mecánico)

1. `python -m pytest -q -o addopts=""` en verde, sin tests saltados nuevos.
2. Test de arranque: toda ruta registrada tiene política (§7); una ruta sin política hace fallar `create_app`.
3. Matriz §7: para cada ruta, una sesión sin permisos recibe 403 (o su vista `self`), y no se escribe nada en
   `inbox/` ni se llama a RCon.
4. OpenID: firma falsa, `claimed_id` ajeno, `return_to` alterado, `state` distinto, nonce repetido y
   `is_valid:false` → 403 y `login_failed`; con Steam simulado válido → sesión.
5. Sesiones con reloj inyectado: inactividad, tope absoluto, logout y timeout concurrentes → un solo cierre y
   un solo evento, con la hora de vencimiento.
6. Ficha: dos cuentas sintéticas; la propia no contiene bloque `admin`, ni otros Steam64, ni encola órdenes.
7. E2E (orquestador): login real con Steam por el dominio, concesión de un permiso, ficha propia desde una cuenta
   sin permisos, alerta con DayZ (con OK del dueño).

## 15. Datos personales

Repo público: fixtures solo con Steam64 sintéticos (`7656119000000000x`). Steam64, IP y horarios viven en
`panel.db` en el servidor, con retención `retention_days`. El login muestra qué se guarda.

## 16. Decisiones del dueño (2026-12-10)

- Dominio dinámico + Caddy (pregunta del council).
- Por defecto, mientras no diga otra cosa: alerta solo para cuentas con algún permiso (dueño incluido); solo el
  dueño concede `perms.grant`; contraseña solo como emergencia desde loopback; estadísticas sin mod en la
  primera V3; V2.0 se publica con el panel V2 y el mod V2a.
