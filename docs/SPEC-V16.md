# V1.6: bans y mapa — especificación

Parte de V1.5 (`docs/ADMIN-QUEUE.md`). Dos funciones nuevas y un pulido profesional de toda la UI.

## 1. Bans (BattlEye RCon)

Mismo cliente `sgpanel/rcon.py`, mismas reglas que el kick: fail-closed si RCon no responde (503), nunca se
actúa por nombre, todo queda en la auditoría.

Comandos BE RCon que se usan (formato de BattlEye; **sin verificar contra un servidor real**, el parser debe
ser tolerante y los tests usan textos de ejemplo):

| Comando | Uso |
|---|---|
| `bans` | Lista. Dos bloques: `GUID Bans:` y `IP Bans:`, cada uno con cabecera `[#] [GUID\|IP Address] [Minutes left] [Reason]`, una línea de guiones y filas `<#> <guid\|ip> <minutos\|perm\|-> <motivo>` |
| `ban <slot> <minutos> <motivo>` | Banear a un jugador **online** por su nº de la lista `players` |
| `addBan <guid> <minutos> <motivo>` | Banear por GUID (jugador offline) |
| `removeBan <#>` | Quitar un ban por su índice en la lista `bans` |

`minutos = 0` es permanente. El índice de `removeBan` cambia cuando cambia la lista: **siempre** se relee
`bans` justo antes, se localiza la fila por GUID (o IP) y se usa ese índice; después se relee y se comprueba
que ya no está (si sigue, 409 con explicación).

Resolución del objetivo de un ban por Steam64:
1. GUID = `identity.steam64_to_guid` (hipótesis md5 «BE»+int64 LE; la UI lo dice).
2. Si ese GUID está en `players` → `ban <slot>`; si no → `addBan <guid>` (offline). La respuesta indica cuál.
3. Tras banear, se relee `bans` y se confirma que el GUID aparece; si no, 502 «RCon aceptó la orden pero el ban
   no aparece en la lista».

API (protegida + CSRF en los POST):

- `GET /api/bans` → `{"ok": true, "guid_bans": [{"index", "guid", "minutes_left": int|null (null = perm), "reason",
  "steam64": str|null, "name": str|null}], "ip_bans": [{"index", "ip", "minutes_left", "reason"}]}`.
  `steam64`/`name` se rellenan cuando el GUID casa con algún Steam64 conocido (miembros de grupos).
- `POST /api/players/{steam64}/ban` cuerpo `{"minutes": int >= 0, "reason": str}` → `{"ok": true, "mode":
  "online"|"offline", "guid", "minutes", "reason"}`. `minutes` fuera de [0, 5256000] → 400.
- `POST /api/bans/guid/{guid}/remove` → `{"ok": true, "removed_index"}`; GUID no presente → 404.
- Motivo: se sanea como en kick (`actions.sanitize_reason`), máximo 120 caracteres.

## 2. Mapa (Chernarus)

Coordenadas del mundo: X este, Z norte, origen abajo a la izquierda, `world_size = 15360` (configurable).

- Banderas: `groups.json` `m_FlagPosition = [x, altura, z]`.
- Jugadores: última posición del `.ADM` por UID: `pos=<x, z, altura>` (orden distinto al de groups.json).
  Online si su GUID está en `players` de RCon (para miembros de grupos con Steam64 conocido) — si no se puede
  saber, `online: null`.

Config nueva, opcional:

```toml
[map]
world_size = 15360
image = ""        # ruta a una imagen del mapa (PNG/JPG/WebP) que cubra el mundo entero; vacía = solo rejilla
```

El repo **no** incluye ninguna imagen del mapa (derechos): el admin pone la suya.

API:

- `GET /api/map` → `{"ok": true, "world_size": 15360, "has_image": bool,
  "flags": [{"group_id", "name", "tier", "x", "z", "members": int, "online_members": int|null}],
  "players": [{"uid", "steam64": str|null, "name", "x", "z", "event": "connected|disconnected|...",
  "age_seconds": float, "online": bool|null, "group_id": str|null}]}`.
  Coordenadas fuera de `[0, world_size]` se descartan.
- `GET /api/map/image` → la imagen configurada con su `Content-Type` (404 si no hay); protegida.

## 3. Interfaz

Pestañas nuevas «Mapa» y «Bans»; diálogo de ban (duración con presets 1 h / 1 día / 7 días / 30 días /
permanente, motivo obligatorio, aviso de que el GUID es calculado); botón «Quitar ban» con confirmación.
Mapa con zoom y desplazamiento, rejilla en km, capas conmutables (banderas, jugadores online, jugadores
offline con antigüedad), etiquetas al pasar el ratón y clic → detalle de grupo/jugador. Y un pulido
profesional de toda la UI existente (login incluido) sin dependencias externas ni CDN.
