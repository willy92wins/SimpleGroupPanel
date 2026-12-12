# Datos de jugadores de StorageLogger (resumen del contrato)

Dos ficheros que escribe el mod de servidor StorageLogger en la misma carpeta que
su latido (`$profile:StorageLogger/`, junto a `status.json`, que no cambia). El
panel solo los lee, con `sgpanel/sources/slplayers.py`. Es un resumen del
contrato acordado con el mod; la fuente de verdad es el contrato del mod.

## `players.json` — conectados ahora

- Se reescribe en cada latido del mod (10 s por defecto), justo después de
  `status.json`, y también en `stopping` con la lista vacía.
- Un objeto JSON en una línea:

```json
{"schema":1,"ts_utc":"2026-12-12T10:00:00Z","players":[
  {"steam64":"76561190000000001","uid":"<id de DayZ>","name":"Superviviente","alive":true,
   "pos":[7500.1,250.2,8100.3],"connected_utc":"2026-12-12T09:41:10Z"}]}
```

- `steam64` es el `GetPlainId()` de la identidad, `uid` el `GetId()` y `name` el
  `GetName()`; `alive`, el `IsAlive()` de su cuerpo; `pos` es `[x, altura, z]`
  como en el ADM y `null` mientras la identidad no tiene cuerpo.
- Los nombres se escapan en JSON: los elige el jugador.
- Sin IPs.

## `identities.json` — quién es quién, persistente

```json
{"schema":1,"ts_utc":"…","identities":[
  {"uid":"<id de DayZ>","steam64":"7656…","name":"Superviviente","first_utc":"…","last_utc":"…"}]}
```

- El mapa de todos los jugadores que se han conectado alguna vez.
- Se reescribe entero como mucho una vez por latido, y solo si algo cambió, de
  forma atómica (`identities.json.tmp` + sustitución). Si al cargarlo está
  corrupto, el mod lo aparta como `identities.corrupt-<ts>.json` y empieza vacío.
- Sin límite de entradas.

## Obligaciones del lector (el panel)

- `players.json` no es atómico: si no parsea, se reintenta una vez tras 1 s y,
  si sigue roto, se conserva la última lectura buena y el error queda visible.
- **Frescura:** `ahora - ts_utc > 3 × interval_s` del latido es viejo: ese
  `players.json` se ignora y se vuelve a RCon. Las identidades no caducan.
- **Prioridad de fuentes:**
  - conectados: `players.json`, después RCon y, sin ninguno de los dos, el total
    del latido (`identities` de `status.json`, marcado «sin confirmar»);
  - Steam64 de un UID: `identities.json`, después SimpleGroup, después las
    identidades de BattlEye;
  - nombre: SimpleGroup, después `identities.json`, después el ADM;
  - posición de un conectado: `players.json`, después el último evento del ADM.

La salud de los ficheros viaja en `health.slplayers` de `/api/state`:
`{"status": "ok|missing|stale|error", "players": n, "identities": n, "error": "…"}`.
