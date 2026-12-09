# Canal de órdenes de admin panel → mod (V1.5), contrato v1

El mod SimpleGroup no deja al admin sacar a alguien de un grupo ni disolverlo (sus RPC exigen ser
líder o miembro). V1.5 añade un canal por ficheros en la carpeta de perfil del servidor: el panel
deja una orden, el mod la ejecuta en el servidor con su propio `LFPG_GroupManager` y deja el resultado.
Panel y mod se escriben por separado contra este documento; si uno de los dos necesita cambiarlo,
se sube `m_Version` y se avisa al otro lado.

## Rutas

Todo bajo `<profile_dir>/SimpleGroup/admin/` (en el mod, `$profile:SimpleGroup/admin/`):

| Ruta | Escribe | Lee | Borra |
|---|---|---|---|
| `inbox/<id>.json` | panel | mod | mod al procesar; panel al cancelar |
| `outbox/<id>.json` | mod | panel | panel tras leerlo; ficheros de más de 7 días, panel |
| `status.json` | mod (cada sondeo) | panel | nadie |

El mod crea `admin/`, `inbox/` y `outbox/` si faltan, solo con el canal activado.
`<id>`: 32 caracteres hex en minúscula (`uuid4().hex`). El mod ignora cualquier fichero de `inbox/`
cuyo nombre no sea `<32 hex>.json` (y no lo borra).

## Activación (fail-closed)

En `config.json` del mod:

- `m_AdminQueueEnabled` (bool, por defecto **false**). Con false el mod no crea carpetas, no lee
  `inbox/` y no escribe `status.json`.
- `m_AdminQueuePollSeconds` (int, por defecto 5, se acota a [2, 60]).

Las dos claves entran con la migración de versión de config que ya usa el mod (claves que faltan
toman el valor por defecto).

## `status.json` (latido)

El mod lo reescribe en cada sondeo mientras el canal está activo:

```json
{"m_Version": 1, "m_PollSeconds": 5}
```

El panel da el canal por vivo si el fichero existe, se parsea con `m_Version == 1` y su **mtime** tiene
como mucho `3 * m_PollSeconds + 5` segundos. Si no está vivo, el panel **no encola** nada (503).

## Orden: `inbox/<id>.json`

El panel escribe `inbox/<id>.tmp` y lo renombra a `inbox/<id>.json` (`os.replace`): el mod solo lista
`*.json`, así que nunca ve un fichero a medias.

```json
{"m_Version": 1, "m_Id": "<id>", "m_Action": "remove_member", "m_GroupId": "<groupID>", "m_PlayerUid": "<UID>", "m_Actor": "panel"}
{"m_Version": 1, "m_Id": "<id>", "m_Action": "dissolve_group", "m_GroupId": "<groupID>", "m_PlayerUid": "", "m_Actor": "panel"}
```

- `m_GroupId`: la clave del grupo tal como está en `groups.json`.
- `m_PlayerUid`: el `m_PlayerUID` del miembro **tal cual está en `groups.json`**. El mod lo guarda con
  `identity.GetPlainId()`, es decir, el Steam64 (17 cifras); no es el `id=` del `.ADM`. El panel valida
  `^7656119[0-9]{10}$`.
- `m_Actor`: texto libre para el log del mod (≤ 64 caracteres).

## Ejecución en el mod

En cada sondeo, como mucho 10 órdenes, en orden de nombre:

1. Si `outbox/<id>.json` ya existe: la orden ya se ejecutó; borrar el `inbox/<id>.json` y seguir
   (idempotencia frente a un borrado que no llegó a hacerse).
2. Parsear. Si falla, `m_Version != 1`, `m_Id` no casa con el nombre, o faltan campos →
   resultado `bad_request`.
3. `remove_member`: equivalente a que el jugador abandone por su cuenta, por el camino de
   `LFPG_GroupManager.RemoveMember(groupID, playerUID)`: si era líder, pasa al miembro más antiguo;
   si era el último, el grupo se disuelve y la bandera queda abandonada como hoy.
4. `dissolve_group`: el grupo desaparece y **la bandera se queda en el mundo, abandonada**, igual que
   cuando se va el último miembro (sin grupo, 0 miembros, invitación desactivada, izado a cero,
   posición en la caché como abandonada). Se respeta `m_DestroyDeployedOnDissolve`.
5. Escribir `outbox/<id>.json` y después borrar `inbox/<id>.json`.

Códigos de `m_Result`:

| Código | Cuándo |
|---|---|
| `ok` | Aplicado y guardado (`SaveGroups`) |
| `bad_request` | Ver paso 2, o `m_Action` desconocida |
| `unknown_group` | `m_GroupId` no existe |
| `not_member` | `remove_member` con un UID que no es miembro de ese grupo |
| `read_only` | El mod está en solo lectura (grupos que no cargaron, `CanMutateGroups()` falso) |
| `shutting_down` | Reservado: el mod **no lo emite** (ver abajo) |
| `failed` | Cualquier otro fallo; detalle en `m_Detail`. Incluye «applied in memory, save failed, will retry» si el cambio se aplicó pero `SaveGroups` falló (el tick de validación reintenta el guardado) |

**Apagado y arranque:** durante el apagado, y en el arranque hasta que termina la auditoría de arranque
(≈1 s tras `Init`), el mod no procesa órdenes, no escribe `outbox`, no borra nada del `inbox` y no
refresca `status.json`. Los plazos del panel resuelven esos casos (`cancelled` o `unknown`).
`read_only` solo se emite cuando falló la carga de grupos (`m_GroupsLoadFailed`), estado de toda la sesión.

**Activación:** el mod nunca reescribe un `config.json` existente; las claves que faltan valen su
defecto en memoria. Para activar el canal hay que añadir a mano `"m_AdminQueueEnabled": true`.

## Resultado: `outbox/<id>.json`

```json
{"m_Version": 1, "m_Id": "<id>", "m_Result": "ok", "m_Detail": "texto libre para el admin"}
```

El panel trata un `outbox/<id>.json` que no se parsea como «aún no hay resultado» y vuelve a mirar.

## Plazos del panel

- Espera de resultado: `3 * m_PollSeconds + 10` segundos.
- Si vence: el panel intenta borrar `inbox/<id>.json`. Si lo borra → la orden **no se aplicó**
  (`cancelled`). Si ya no estaba (el mod la cogió) → espera 30 s más al `outbox`; si tampoco llega →
  `unknown` y el admin lo comprueba en la lista de grupos. Todo queda en la auditoría del panel.
