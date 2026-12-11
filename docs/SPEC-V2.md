# V2: ficha del jugador con inventario e incidencias — especificación (BORRADOR)

Estado: decisiones del dueño cerradas el 2026-12-09 (§8). Nada de esto está implementado todavía.
Origen del alcance: council del 2026-12-08 («Panel admin SimpleGroups», hoja de ruta V1 / V1.5 / V2) y
`SPEC.md` §8 («incidencias, inventario (V2)»).

## 0. Alcance y orden

| Fase | Qué | Cambios en el mod | Depende de |
|---|---|---|---|
| **V2a** | Ficha del jugador: inventario **de solo lectura**, bajo demanda, jugador conectado | Sí: acción `inventory_snapshot` en el canal de órdenes | Canal V1.5 (`docs/ADMIN-QUEUE.md`) |
| **V2b** | Edición del inventario: borrar una pieza, añadir una pieza por clase | Sí: acciones `inventory_remove` e `inventory_add` | V2a |
| **V2c** | Bandeja de incidencias | Sí: registro de eventos del mod (§3) | Independiente de V2a/b |

Orden decidido: V2a → V2b → V2c.

**Fuera de V2** (ver §7): bans contra CFTools (versión posterior a V2), roles/multiusuario.

Los cambios del mod los implementa la sesión del mod contra este documento y contra
`docs/ADMIN-QUEUE.md` v2 (§1); el panel no toca el repo del mod.

## 1. Canal de órdenes: contrato v2

Se amplía `docs/ADMIN-QUEUE.md` (mismo directorio, mismos plazos, misma activación). Cambios:

- `m_Version` pasa a **2**. El mod v2 acepta órdenes v1 y v2; el panel V2 solo encola v2 si
  `status.json` dice `m_Version >= 2`, y si no, la ficha muestra «el mod no soporta inventario» (no 503
  genérico).
- `status.json` v2: `{"m_Version": 2, "m_PollSeconds": 5, "m_Actions": ["remove_member", "dissolve_group", "inventory_snapshot", "inventory_remove", "inventory_add", "inventory_cancel"]}`.
  El panel habilita cada botón según `m_Actions`.
- Campo nuevo opcional en la orden: `m_Args` (objeto). Las órdenes v1 lo omiten.
- Resultado v2: campo nuevo opcional `m_Data` (objeto). Tamaño máximo del `outbox/<id>.json`: 256 KB;
  si la foto de `inventory_snapshot` no cabe, `m_Result = failed`, `m_Detail = "snapshot too large"`. En
  `inventory_remove`/`inventory_add` la edición ya se aplicó: `m_Result = ok` **sin** `m_Data` y `m_Detail`
  terminado en `"; snapshot too large"`; el panel lo registra como aplicado sin foto (`applied: true`,
  `has_photo: false`).

Identificación del jugador en las tres acciones: `m_PlayerUid` = Steam64 (`identity.GetPlainId()`),
igual que en v1. `m_GroupId` va vacío.

Latencia esperada: entre 0 y `m_PollSeconds` (5 s por defecto) más la escritura. Suficiente para una
consulta bajo demanda; no hace falta el canal rápido que discutió el council.

### 1.1 `inventory_snapshot`

```json
{"m_Version": 2, "m_Id": "<id>", "m_Action": "inventory_snapshot", "m_GroupId": "", "m_PlayerUid": "<steam64>", "m_Actor": "panel", "m_Args": {}}
```

El mod busca al jugador **conectado** por `GetPlainId()`. Si no está → `not_online`. Si está muerto →
`not_alive`. Si no, recorre su inventario y devuelve `m_Data`:

```json
{
  "player": {"steam64": "...", "name": "...", "type": "SurvivorM_Mirek", "pos": [x, alt, z], "alive": true},
  "taken_at_tick": 123456,
  "hands": <item|null>,
  "attachments": [<item>, ...]
}
```

`<item>`:

```json
{
  "net": [low, high],
  "path": [{"slot": "Shoulder"}, {"slot": "Mag"}],
  "type": "Mag_STANAG_30Rnd",
  "slot": "Shoulder",
  "health01": 0.72,
  "quantity": 22,
  "quantity_max": 30,
  "cargo": {"w": 6, "h": 8, "items": [{"row": 0, "col": 2, "w": 1, "h": 2, "item": <item>}]},
  "attachments": [<item>, ...]
}
```

- `net`: `Object.GetNetworkID(out low, out high)` (`P:/scripts/3_game/entities/object.c:819`). Es la
  clave para editar (§1.2); no sobrevive a un reinicio, así que solo vale dentro de la misma sesión.
- `slot`: nombre de ranura (`InventorySlots.GetSlotName`), solo en `attachments`.
- Carga: `GetInventory().GetCargo()`, `GetItemCount()`, `GetItem(i)`, `GetItemRowCol(i, out row, out col)`,
  `GetItemSize(i, out w, out h)`, `GetWidth()`, `GetHeight()` (`P:/scripts/3_game/systems/inventory/cargo.c:28-51`).
- Adjuntos: `GetInventory().AttachmentCount()` y `GetAttachmentFromIndex(i)`
  (`P:/scripts/3_game/systems/inventory/inventory.c:206,221`).
- `quantity`/`quantity_max`: cargadores (`GetAmmoCount`/`GetAmmoMax`), y para el resto
  `GetQuantity`/`GetQuantityMax` si `HasQuantity()`; si no, se omiten. **[DESIGN]**: comprobar las firmas
  exactas en el mod al implementar (cita `path:line` en el PR del mod).
- Límites: profundidad máxima 6, como mucho 400 objetos; si se pasa, se corta y `m_Data.truncated = true`.

**Precisiones acordadas con la sesión del mod (2026-12-10).** Son aditivas al contrato de arriba:

1. `status.json` v2 anuncia en `m_Actions` solo lo que el mod implementa ya. La V2a del mod da
   `["remove_member", "dissolve_group", "inventory_snapshot"]`, y la V2b añadirá el resto. El panel V2
   acepta `m_Version` 1 o 2 y habilita cada acción por `m_Actions`. Un panel V1 (que exige `m_Version == 1`)
   da el canal por caído con un mod v2: **se despliegan juntos**.
2. `m_Version` del `outbox` es el de la orden (1 para v1, 2 para v2), y 2 si la orden no se pudo parsear.
3. `m_Data.source` es `"live"` en la foto en vivo y `"disconnect"` en la de desconexión. En las dos van
   también `m_Data.taken_at = "AAAA-MM-DDTHH:MM:SSZ"` (UTC) y `m_Data.truncated`, booleano siempre presente.
4. `path` del objeto en las manos: `[{"hands": true}]`, solo como primer paso. Un objeto de su carga añade
   `{"cargo": [row, col]}`, y un adjunto, `{"slot": "<nombre>"}`. El ejemplo de `<item>` de arriba con
   `{"slot": "Shoulder"}` era el arma al hombro, no las manos.
5. `m_PlayerUid` se valida con `^7656119[0-9]{10}$`, porque va en el nombre de `snapshots/<steam64>.json`; si
   no casa → `bad_request`. `m_GroupId` va vacío.

### 1.2 `inventory_remove`

```json
{"m_Version": 2, "m_Id": "<id>", "m_Action": "inventory_remove", "m_GroupId": "", "m_PlayerUid": "<steam64>", "m_Actor": "panel", "m_Args": {"net": [low, high], "type": "Mag_STANAG_30Rnd"}}
```

El mod busca el objeto por `net` **dentro del inventario de ese jugador conectado** (recorrido, no
búsqueda global). Debe coincidir `GetType()` con `type`. Borra el objeto **y su contenido**
(cargadores dentro, adjuntos) y devuelve en `m_Data` un `inventory_snapshot` nuevo.

### 1.3 `inventory_add`

```json
{"m_Version": 2, "m_Id": "<id>", "m_Action": "inventory_add", "m_GroupId": "", "m_PlayerUid": "<steam64>", "m_Actor": "panel", "m_Args": {"type": "BandageDressing", "parent_net": [low, high] | null, "quantity": null}}
```

- `parent_net` null: al inventario del jugador (`CreateInInventory`); si no, dentro de ese contenedor
  del inventario del jugador (adjunto o carga, lo que admita).
- `type` debe existir en `CfgVehicles` o `CfgMagazines` y ser un objeto de inventario. Una pieza por orden.
- `quantity`: opcional; cargadores = munición (≤ capacidad), resto = cantidad (≤ máximo).
- Devuelve en `m_Data` un `inventory_snapshot` nuevo.

### 1.4 Códigos de resultado nuevos

| Código | Cuándo |
|---|---|
| `not_online` | El jugador no está conectado |
| `not_alive` | Está conectado pero muerto |
| `not_found` | `net` no está en el inventario de ese jugador (lo movió, lo tiró o se reinició el servidor) |
| `type_mismatch` | `net` existe pero `GetType()` no casa con `type` |
| `bad_class` | `inventory_add` con una clase que no existe o no es de inventario |
| `no_space` | No cabe donde se pidió |
| `queued` | **No final.** Jugador desconectado; la orden espera en `pending/` (§1.5) |
| `cancelled` | Pendiente cancelada desde el panel |
| `expired` | Pendiente de más de 30 días |

Tras `not_found` o `type_mismatch`, el panel pide una foto nueva y no reintenta la orden.

### 1.5 Jugador desconectado: foto al salir y cola al reconectar

Decisión del dueño: las ediciones a un jugador desconectado se encolan y se aplican cuando vuelve.

- **Foto al salir.** Al desconectarse un jugador vivo, el mod escribe
  `$profile:SimpleGroup/admin/snapshots/<steam64>.json` con el mismo formato que `m_Data` de §1.1 y
  `"source": "disconnect"`. `inventory_snapshot` de un jugador desconectado devuelve esa foto con
  `m_Result = "ok"` y `m_Data.source = "disconnect"` (o `not_online` si no hay foto). El panel muestra
  la fecha de la foto.
- **Direccionamiento estable.** `net` no sobrevive a un reinicio, así que en la cola cada objeto se
  identifica por **ruta** desde el jugador y por `type`:
  `"path": [{"slot": "Back"}, {"cargo": [row, col]}, {"slot": "Mag"}]`. La foto incluye `path` en
  cada `<item>`. Con el jugador conectado, `inventory_remove` acepta `net` o `path`; desconectado, solo
  `path`. `inventory_add` con `parent_path` en lugar de `parent_net`.
- **Encolado.** Si el jugador no está conectado, el mod mueve la orden a
  `admin/pending/<steam64>/<id>.json`, escribe `outbox/<id>.json` con `m_Result = "queued"` (resultado
  **no final**) y borra el `inbox`. La cola sobrevive a reinicios (está en disco).
- **Aplicación.** Cuando el jugador vuelve y su personaje ya está cargado y vivo, el mod aplica sus
  órdenes pendientes en orden de nombre y, por cada una, reescribe `outbox/<id>.json` (tmp + rename)
  con el resultado final. Si el personaje es nuevo (murió o se reseteó), todas las pendientes terminan
  en `not_found` con `m_Detail = "character changed"`.
- **Panel.** Guarda las órdenes `queued` como pendientes (tabla `inventory_ops`, estado `queued`), no
  borra su `outbox` hasta tener un resultado final, y lo vuelve a mirar en segundo plano cada minuto.
  Se pueden cancelar desde el panel solo mientras el jugador siga desconectado: el panel encola
  `inventory_cancel {"id": "<id pendiente>"}` y el mod borra el pendiente y deja `cancelled` en su
  `outbox`.
- **Caducidad.** Una pendiente de más de 30 días la cierra el mod con `expired`.

## 2. Panel: ficha del jugador (V2a/V2b)

- **API** (todas con sesión y CSRF como el resto):
  - `POST /api/players/{steam64}/inventory/snapshot` → encola y espera el resultado con los plazos del
    contrato; devuelve la foto o el código.
  - `POST /api/players/{steam64}/inventory/remove` `{net, type, confirm: true}`.
  - `POST /api/players/{steam64}/inventory/add` `{type, parent_net, quantity, confirm: true}`.
- **Auditoría**: tabla nueva `inventory_ops` (quién, cuándo, jugador, acción, objeto, resultado) y foto
  de antes y después (JSON comprimido) para cada edición.
- **Conectado o no**: el panel no lo decide; la fuente de verdad es el mod (aplica o encola, §1.5).
  La ficha muestra si la foto es en vivo o «al desconectar, hace N h» y las órdenes pendientes con su
  botón de cancelar.
- **UI** (la hace Astra): pestaña «Inventario» en la ficha del jugador, con equipo por ranuras, rejillas
  de carga a escala (fila, columna, tamaño), panel de detalle del objeto seleccionado y la antigüedad
  de la foto («foto de hace 2 s»). Borrar y añadir piden confirmación en el diálogo propio. Añadir lleva
  un buscador de clases sobre una lista local (§8, decisión 3).

## 3. Registro de eventos del mod (V2c)

El mod escribe eventos en `$profile:SimpleGroup/events/events-<AAAAMMDD>.jsonl`, una línea por evento,
**con buffer en memoria y un volcado por sondeo del canal** (sin eventos, sin E/S). Rotación diaria;
el panel borra los de más de 30 días.

```json
{"v": 1, "t": "2026-12-09T18:40:12Z", "type": "member_removed", "group": "<groupID>", "uid": "<steam64>", "by": "<steam64|admin|system>", "reason": "left|kicked|admin|last_member"}
```

Tipos de V2 (solo los que necesitan las reglas elegidas por el dueño, §4):

| `type` | Dónde se engancha en el mod | Campos extra |
|---|---|---|
| `build_blocked` | puntos de log de construcción/colocación bloqueada | `uid`, `group`, `count`, `kind` (agregado por jugador y sondeo) |
| `save_failed` | fallo de `SaveGroups` | `detail` |
| `read_only` | arranque con `m_GroupsLoadFailed` | — |

El formato admite más tipos (altas, bajas, líder, disoluciones) para versiones posteriores sin cambiar
la versión `v`.

Activación con `m_EventsEnabled` (por defecto false), misma migración de config que el canal.
**[DESIGN]**: los nombres de función son los del council; la sesión del mod cita `path:line` reales.

## 4. Panel: bandeja de incidencias (V2c)

- Ingesta: tail de `events/*.jsonl` a SQLite (tabla `events`, offset por fichero como el ADM).
- Reglas → incidencias (tabla `incidents`: regla, severidad, entidad, evidencia, estado
  abierta/vista/cerrada, quién la cerró):

| Regla | Severidad | Fuente |
|---|---|---|
| Mod en solo lectura / fallo de guardado | crítica | `read_only`, `save_failed`, salud V1 |
| Muchas colocaciones bloqueadas (`kind` `build`/`deploy`) de un mismo jugador en un día (umbral `[incidents] build_blocked_per_day`, defecto 20) | aviso | `build_blocked` |
| Muchos objetos soltados en sitio prohibido (`kind` `drop`) de un mismo jugador en un día (umbral `[incidents] drop_blocked_per_day`, defecto 60). Con un cliente legítimo, el holograma rojo corta la colocación en el cliente y el servidor no la ve: los `build_blocked` de una partida normal son casi todos soltados | aviso | `build_blocked` |
| Bandera que caduca en menos de `[incidents] flag_expiry_hours` (defecto 24) con 0 miembros conectados | aviso | `groups.json` (`m_FlagExpiresAt`, campo nuevo) + RCon |

**Corrección (2026-12-10):** `groups.json` no guarda la vida de la bandera (los campos del grupo están en
`scripts/3_Game/LFPG_GroupData.c:51-78`: `m_Tier`, `m_FlagPosition`…, nada de tiempo). La regla de bandera necesita
un campo nuevo por grupo, **`m_FlagExpiresAt`** (entero, segundos Unix UTC en que la bandera desaparece si nadie la
refresca; `0` = sin bandera o desconocido), que el mod calcula al guardar desde la vida que le quede a la bandera.
**[DESIGN]**: la sesión del mod decide de dónde sale el dato y cita `path:line`. Sin el campo, el panel no evalúa
la regla y lo dice en la bandeja («el mod no informa de la caducidad de las banderas»).

Reglas elegidas por el dueño el 2026-12-09. Bandera abandonada, disoluciones, expulsiones y cambios de
líder quedan fuera de V2.

- UI (Astra): pestaña «Incidencias» con abiertas / historial, filtro por severidad, enlace a la ficha del
  grupo o del jugador, y cierre con nota.

## 5. Seguridad

- Todas las acciones nuevas siguen fail-closed: canal no vivo → 503; versión del mod < 2 → 409 con texto
  claro; sin `confirm` → 400.
- `type` y `net` se validan en el panel (formato) y en el mod (existencia, pertenencia al jugador).
- El panel nunca escribe `players.db` para inventario (el council lo descartó: el blob no está documentado).

## 6. Puertas (VERDE mecánico)

1. `pytest -q -o addopts=""` sale 0, con tests nuevos contra el mod falso (`tests/fakemod.py`
   ampliado a v2): snapshot, remove con `not_found`/`type_mismatch`, add con `bad_class`/`no_space`,
   versión v1 del mod → 409, outbox > 256 KB → `failed`.
2. Ingesta de eventos: fixture `.jsonl` con todos los tipos → incidencias esperadas; línea corrupta →
   se salta y se cuenta, no para la ingesta.
3. E2E en DayZDiag (con el OK del dueño): snapshot real de «Dev» con objetos conocidos; borrar uno y
   comprobar con `loadout_get` del dayz-mcp; añadir uno y comprobarlo igual. Cola: desconectar, encolar
   un borrado y un añadido por `path` (→ `queued`), reiniciar el servidor, reconectar y comprobar los dos
   resultados finales y el inventario; y un caso con personaje nuevo → `not_found` «character changed».

Tope: 2 rondas de revisión, cierra el gate.

## 7. Fuera de alcance de V2

- **Bans contra CFTools.** El servidor real usa CFTools, así que los bans tendrán que ir contra su API
  en lugar de (o además de) BattlEye RCon. Se diseña en una versión posterior a V2. Hasta entonces, los
  bans de V1.6 por RCon quedan como están y el README lo dice.
- Roles y multiusuario.
- Telemetría en vivo del mapa (posición de jugadores conectados por el canal): candidato a V2.x.

## 8. Decisiones del dueño (2026-12-09)

1. **Orden de fases:** V2a (lectura) → V2b (edición) → V2c (incidencias).
2. **Jugador desconectado:** las ediciones se encolan y se aplican al reconectar (§1.5), con foto al
   desconectar y direccionamiento por ruta.
3. **Añadir objetos:** cualquier clase de inventario que valide el mod, con un buscador sobre la lista
   que el panel saca de los `types.xml` de la misión (`[dayz] types_xml`, ruta o glob; sin ella, campo
   de texto libre).
4. **Incidencias:** solo lectura / fallo de guardado, construcciones bloqueadas y bandera que caduca
   sin miembros conectados (§4).
