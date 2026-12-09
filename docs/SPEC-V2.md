# V2: ficha del jugador con inventario e incidencias — especificación (BORRADOR)

Estado: borrador para que el dueño decida los puntos de §8. Nada de esto está implementado.
Origen del alcance: council del 2026-12-08 («Panel admin SimpleGroups», hoja de ruta V1 / V1.5 / V2) y
`SPEC.md` §8 («incidencias, inventario (V2)»).

## 0. Alcance y orden

| Fase | Qué | Cambios en el mod | Depende de |
|---|---|---|---|
| **V2a** | Ficha del jugador: inventario **de solo lectura**, bajo demanda, jugador conectado | Sí: acción `inventory_snapshot` en el canal de órdenes | Canal V1.5 (`docs/ADMIN-QUEUE.md`) |
| **V2b** | Edición del inventario: borrar una pieza, añadir una pieza por clase | Sí: acciones `inventory_remove` e `inventory_add` | V2a |
| **V2c** | Bandeja de incidencias | Sí: registro de eventos del mod (§3) | Independiente de V2a/b |

Orden propuesto: V2a → V2b → V2c. V2c puede ir en paralelo a V2a/b porque toca otra parte del mod.

**Fuera de V2** (ver §7): bans contra CFTools (versión posterior a V2), roles/multiusuario, edición de
personajes desconectados.

Los cambios del mod los implementa la sesión del mod contra este documento y contra
`docs/ADMIN-QUEUE.md` v2 (§1); el panel no toca el repo del mod.

## 1. Canal de órdenes: contrato v2

Se amplía `docs/ADMIN-QUEUE.md` (mismo directorio, mismos plazos, misma activación). Cambios:

- `m_Version` pasa a **2**. El mod v2 acepta órdenes v1 y v2; el panel V2 solo encola v2 si
  `status.json` dice `m_Version >= 2`, y si no, la ficha muestra «el mod no soporta inventario» (no 503
  genérico).
- `status.json` v2: `{"m_Version": 2, "m_PollSeconds": 5, "m_Actions": ["remove_member", "dissolve_group", "inventory_snapshot", "inventory_remove", "inventory_add"]}`.
  El panel habilita cada botón según `m_Actions`.
- Campo nuevo opcional en la orden: `m_Args` (objeto). Las órdenes v1 lo omiten.
- Resultado v2: campo nuevo opcional `m_Data` (objeto). Tamaño máximo del `outbox/<id>.json`: 256 KB;
  si el inventario no cabe, `m_Result = failed`, `m_Detail = "snapshot too large"`.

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

Tras `not_found` o `type_mismatch`, el panel pide una foto nueva y no reintenta la orden.

Edición con el jugador **desconectado**: no en V2 (ver §8, decisión 2). El mod responde `not_online`.

## 2. Panel: ficha del jugador (V2a/V2b)

- **API** (todas con sesión y CSRF como el resto):
  - `POST /api/players/{steam64}/inventory/snapshot` → encola y espera el resultado con los plazos del
    contrato; devuelve la foto o el código.
  - `POST /api/players/{steam64}/inventory/remove` `{net, type, confirm: true}`.
  - `POST /api/players/{steam64}/inventory/add` `{type, parent_net, quantity, confirm: true}`.
- **Auditoría**: tabla nueva `inventory_ops` (quién, cuándo, jugador, acción, objeto, resultado) y foto
  de antes y después (JSON comprimido) para cada edición.
- **Precondición**: jugador conectado según RCon antes de encolar (si RCon falla, se encola igual: el mod
  responde `not_online` si no está; aquí la fuente de verdad es el mod, no RCon).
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

Tipos mínimos (los que marcó el council como críticos o altos):

| `type` | Dónde se engancha en el mod | Campos extra |
|---|---|---|
| `group_created` | creación del grupo | `name`, `leader` |
| `member_added` | `AddMember` | `uid`, `by` |
| `member_removed` | `RemoveMember` y handlers de salir/expulsar | `uid`, `by`, `reason` |
| `leader_changed` | `TransferLeadership` y sucesión | `from`, `to`, `reason` |
| `group_renamed` | `HandleSetGroupName` | `old`, `new` |
| `group_dissolved` | llamadores de `DissolveGroup` | `reason` (`flag_deleted`, `orphan`, `stale`, `last_member`, `admin`) |
| `flag_abandoned` | rama de último miembro / disolución | `pos` |
| `build_blocked` | puntos de log de construcción bloqueada | `uid`, `count` (agregado por grupo y sondeo) |
| `save_failed` | fallo de `SaveGroups` | `detail` |
| `read_only` | arranque con `m_GroupsLoadFailed` | — |

Activación con `m_EventsEnabled` (por defecto false), misma migración de config que el canal.
**[DESIGN]**: los nombres de función son los del council; la sesión del mod cita `path:line` reales.

## 4. Panel: bandeja de incidencias (V2c)

- Ingesta: tail de `events/*.jsonl` a SQLite (tabla `events`, offset por fichero como el ADM).
- Reglas → incidencias (tabla `incidents`: regla, severidad, entidad, evidencia, estado
  abierta/vista/cerrada, quién la cerró):

| Regla | Severidad | Fuente |
|---|---|---|
| Mod en solo lectura / fallo de guardado | crítica | `read_only`, `save_failed`, salud V1 |
| Bandera abandonada | aviso | `flag_abandoned` |
| Grupo disuelto por causa no voluntaria (`orphan`, `stale`, `flag_deleted`) | aviso | `group_dissolved` |
| Expulsión o cambio de líder | info | `member_removed` (`kicked`), `leader_changed` |
| Muchas construcciones bloqueadas de un mismo jugador en un día (umbral en config) | aviso | `build_blocked` |
| Bandera que caduca pronto con 0 miembros conectados | aviso | `groups.json` + RCon (sin evento nuevo) |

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
   comprobar con `loadout_get` del dayz-mcp; añadir uno y comprobarlo igual; jugador desconectado →
   `not_online`.

Tope: 2 rondas de revisión, cierra el gate.

## 7. Fuera de alcance de V2

- **Bans contra CFTools.** El servidor real usa CFTools, así que los bans tendrán que ir contra su API
  en lugar de (o además de) BattlEye RCon. Se diseña en una versión posterior a V2. Hasta entonces, los
  bans de V1.6 por RCon quedan como están y el README lo dice.
- Roles y multiusuario.
- Editar el inventario de jugadores desconectados.
- Telemetría en vivo del mapa (posición de jugadores conectados por el canal): candidato a V2.x.

## 8. Decisiones del dueño

1. **Orden de fases.** Propuesta: V2a (lectura) → V2b (edición) → V2c (incidencias).
2. **Jugador desconectado.** Propuesta: V2 solo edita con el jugador conectado (`not_online`). La cola
   «aplicar al reconectar» que mencionó el council queda fuera: añade estado en el mod y casos de carrera.
3. **Añadir objetos: qué clases.** Propuesta: cualquier clase de inventario que el mod valide, con un
   buscador sobre una lista de clases que genera el propio panel desde los `types.xml` de la misión.
   Alternativa: lista blanca corta en `panel.toml`.
4. **Incidencias: reglas.** La tabla de §4 es la propuesta; quitar o añadir reglas antes de implementar.
