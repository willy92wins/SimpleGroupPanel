"""Ficha de inventario del jugador (V2a) y edición (V2b): `docs/SPEC-V2.md` §1 y §2.

- V2a (solo lectura): el panel encola `inventory_snapshot` por el canal de admin
  v2, espera el resultado con los plazos del contrato (`sgpanel/orders.py`) y
  valida la estructura de `m_Data` antes de devolverla. La foto al desconectar
  (`m_Data.source = "disconnect"`) llega por el mismo camino.
- V2b (edición): `inventory_remove` e `inventory_add`, con `net` (jugador
  conectado) o `path` (direccionamiento estable, §1.5). Si el mod responde
  `queued` el panel deja la orden en ese estado (no final) y la vuelve a mirar
  en segundo plano (`queued_poller`) hasta que llegue el resultado final.

La validación es la puerta de seguridad del panel: `m_Data` viene del mod, pero
no se confía en él. Nunca se propaga una excepción sin capturar hacia la API.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import sqlite3
import time
from typing import Any

from . import audit, background, inventory_db, orders
from .config import Config
from .sources import adminqueue
from .turns import run_in_turn

SNAPSHOT_ACTION = adminqueue.SNAPSHOT_ACTION
REMOVE_ACTION = adminqueue.REMOVE_ACTION
ADD_ACTION = adminqueue.ADD_ACTION
CANCEL_ACTION = adminqueue.CANCEL_ACTION
EDIT_ACTIONS = (REMOVE_ACTION, ADD_ACTION)

# Límites del contrato §1.1 (profundidad y número de objetos).
MAX_DEPTH = 6
MAX_OBJECTS = 400

#: Profundidad máxima de anidamiento de TODO el documento, claves conocidas o
#: no. Cada nivel de objetos del contrato añade cuatro (`cargo` -> `items` ->
#: celda -> `item`), así que esta cota cubre el contrato con holgura y deja
#: fuera los documentos que tumbaban `copy.deepcopy` o `scrub_positions`
#: (revisión de Neon, P1 #6).
MAX_JSON_DEPTH = 4 * MAX_DEPTH + 16

#: Claves del contrato en la raíz de `m_Data` (§1.1). Las que no están en esta
#: lista no se interpretan: la foto las conserva (un vehículo, por ejemplo) y
#: solo las acota la profundidad.
ROOT_KEYS = frozenset(
    {"source", "taken_at", "taken_at_tick", "player", "hands", "attachments", "truncated"}
)
PLAYER_KEYS = frozenset({"steam64", "name", "type", "pos", "alive"})
ITEM_KEYS = frozenset(
    {
        "net",
        "path",
        "type",
        "slot",
        "health01",
        "quantity",
        "quantity_max",
        "truncated",
        "cargo",
        "attachments",
    }
)
CARGO_KEYS = frozenset({"w", "h", "items"})
CELL_KEYS = frozenset({"row", "col", "w", "h", "item"})

# Sondeo del endpoint mientras espera el `outbox` (los plazos mandan).
WAIT_INTERVAL_SECONDS = 0.2

# §1.5: el panel vuelve a mirar las órdenes en cola cada minuto.
POLL_QUEUED_INTERVAL_SECONDS = 60.0

# `m_Data.source` cuando la foto es en vivo (la de desconexión la marca el mod).
SOURCE_LIVE = "live"
SOURCE_DISCONNECT = "disconnect"

# §1.5 y §2: `type` es una clase de `CfgVehicles`/`CfgMagazines`.
TYPE_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,64}$")

# Detalle del panel cuando la edición se aplicó y el mod no mandó foto nueva.
APPLIED_WITHOUT_PHOTO_DETAIL = "edición aplicada; el mod no devolvió la foto nueva"

# Códigos de §1.4 que son respuesta válida del mod (no error del panel).
BUSINESS_RESULTS = (
    "not_online",
    "not_alive",
    "not_found",
    "type_mismatch",
    "bad_class",
    "no_space",
    "cancelled",
    "expired",
)


class InventoryError(ValueError):
    """Error controlado que la API traduce a HTTP con `status_code`."""

    status_code = 400

    def __init__(self, detail: str, status_code: int | None = None):
        super().__init__(detail)
        if status_code is not None:
            self.status_code = status_code

    @property
    def detail(self) -> str:
        return str(self)


class ChannelDown(InventoryError):
    """El canal no está vivo: fail-closed (503)."""

    status_code = 503


class ModUnsupported(InventoryError):
    """El mod no anuncia la acción pedida (409: actualízalo)."""

    status_code = 409


class SnapshotDataError(InventoryError):
    """`m_Data` no cumple la estructura del contrato (502)."""

    status_code = 502


# -- validación de `m_Data` -------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _bad(where: str, detail: str) -> SnapshotDataError:
    return SnapshotDataError(f"m_Data inválido en {where}: {detail}")


def check_json_depth(value: Any, limit: int = MAX_JSON_DEPTH) -> int:
    """Profundidad de anidamiento del documento; lanza si pasa de `limit`.

    Es la cota que impide que una foto aceptada tumbe `copy.deepcopy` o
    `scrub_positions` (revisión de Neon, P1 #6). Iterativa y con `seen`: ni
    puede caer ella misma ni se cuelga con una estructura circular.
    """
    deepest = 0
    seen: set[int] = set()
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        if isinstance(current, dict):
            children = current.values()
        elif isinstance(current, list):
            children = current
        else:
            continue
        if depth > deepest:
            deepest = depth
        if depth > limit:
            raise SnapshotDataError(
                f"m_Data inválido: profundidad mayor de {limit} niveles"
            )
        marker = id(current)
        if marker in seen:
            continue
        seen.add(marker)
        stack.extend((child, depth + 1) for child in children)
    return deepest


def _prune_keys(value: dict[str, Any], allowed: frozenset[str]) -> None:
    """Poda las claves que no son del contrato en un objeto que el panel lee.

    `player`, `item`, `cargo` y la celda de carga tienen forma cerrada en §1.1:
    lo que sobra no se interpreta ni se sirve. Las claves extra de la raíz de
    la foto no se tocan (son datos opacos del mod) y solo las acota la
    profundidad (revisión de Neon, P1 #6).
    """
    for key in [name for name in value if name not in allowed]:
        del value[key]


def _net_problem(value: Any) -> str | None:
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(_is_int(part) and part >= 0 for part in value)
    ):
        return "'net' debe ser [low, high] de dos enteros no negativos"
    return None


def _check_net(value: Any, where: str) -> None:
    problem = _net_problem(value)
    if problem:
        raise _bad(where, problem)


def _path_problem(path: Any) -> tuple[str, str] | None:
    """(dónde, qué) del primer problema de una `path`, o None si es válida."""
    if not isinstance(path, list) or not path:
        return ("", "'path' debe ser una lista no vacía")
    if len(path) > MAX_DEPTH + 2:
        return ("", f"'path' con más de {MAX_DEPTH + 2} pasos")
    for index, step in enumerate(path):
        if not isinstance(step, dict) or not step:
            return (f"[{index}]", "cada paso debe ser un objeto")
        if "hands" in step:
            # Objeto en las manos: solo como primer paso y sin más claves.
            if index != 0 or step != {"hands": True}:
                return (f"[{index}]", "'hands' solo como primer paso: {\"hands\": true}")
            continue
        has_slot = "slot" in step
        has_cargo = "cargo" in step
        if has_slot == has_cargo:
            return (f"[{index}]", "cada paso lleva 'slot' o 'cargo' (uno solo)")
        if has_slot and (not isinstance(step["slot"], str) or not step["slot"]):
            return (f"[{index}]", "'slot' debe ser texto no vacío")
        if has_cargo:
            cargo = step["cargo"]
            if (
                not isinstance(cargo, list)
                or len(cargo) != 2
                or not all(_is_int(part) and part >= 0 for part in cargo)
            ):
                return (f"[{index}]", "'cargo' debe ser [fila, columna]")
    return None


def _check_path(path: Any, where: str) -> None:
    problem = _path_problem(path)
    if problem:
        raise _bad(f"{where}.path{problem[0]}", problem[1])


def _check_item(item: Any, depth: int, where: str, counter: list[int]) -> None:
    if depth > MAX_DEPTH:
        raise _bad(where, f"profundidad mayor de {MAX_DEPTH}")
    if not isinstance(item, dict):
        raise _bad(where, "cada objeto debe ser un objeto JSON")
    counter[0] += 1
    if counter[0] > MAX_OBJECTS:
        raise _bad(where, f"más de {MAX_OBJECTS} objetos")

    _prune_keys(item, ITEM_KEYS)
    _check_net(item.get("net"), where)
    if not isinstance(item.get("type"), str) or not item["type"]:
        raise _bad(where, "'type' debe ser texto no vacío")

    if "path" in item:
        _check_path(item["path"], where)
    if "slot" in item and (not isinstance(item["slot"], str) or not item["slot"]):
        raise _bad(where, "'slot' debe ser texto no vacío")
    if "health01" in item:
        health = item["health01"]
        if not _is_number(health) or not (0.0 <= float(health) <= 1.0):
            raise _bad(where, "'health01' debe ser un número entre 0 y 1")
    for key in ("quantity", "quantity_max"):
        if key in item and (not _is_int(item[key]) or item[key] < 0):
            raise _bad(where, f"'{key}' debe ser un entero no negativo")
    if "truncated" in item and not isinstance(item["truncated"], bool):
        raise _bad(where, "'truncated' debe ser booleano")

    cargo = item.get("cargo")
    if cargo is not None:
        if not isinstance(cargo, dict):
            raise _bad(f"{where}.cargo", "debe ser un objeto")
        _prune_keys(cargo, CARGO_KEYS)
        width, height = cargo.get("w"), cargo.get("h")
        if not _is_int(width) or not _is_int(height) or width < 0 or height < 0:
            raise _bad(f"{where}.cargo", "'w' y 'h' deben ser enteros no negativos")
        entries = cargo.get("items")
        if not isinstance(entries, list):
            raise _bad(f"{where}.cargo", "'items' debe ser una lista")
        for index, entry in enumerate(entries):
            place = f"{where}.cargo.items[{index}]"
            if not isinstance(entry, dict):
                raise _bad(place, "cada celda debe ser un objeto")
            _prune_keys(entry, CELL_KEYS)
            for key in ("row", "col", "w", "h"):
                if not _is_int(entry.get(key)) or entry[key] < 0:
                    raise _bad(place, f"'{key}' debe ser un entero no negativo")
            if entry["w"] < 1 or entry["h"] < 1:
                raise _bad(place, "'w' y 'h' deben ser al menos 1")
            if not isinstance(entry.get("item"), dict):
                raise _bad(place, "'item' debe ser un objeto")
            _check_item(entry["item"], depth + 1, f"{place}.item", counter)

    attachments = item.get("attachments")
    if attachments is not None:
        if not isinstance(attachments, list):
            raise _bad(f"{where}.attachments", "debe ser una lista")
        for index, child in enumerate(attachments):
            _check_item(child, depth + 1, f"{where}.attachments[{index}]", counter)


def _check_player(player: Any) -> None:
    if not isinstance(player, dict):
        raise _bad("player", "debe ser un objeto")
    _prune_keys(player, PLAYER_KEYS)
    steam64 = player.get("steam64")
    if not isinstance(steam64, str) or not adminqueue.PLAYER_UID_PATTERN.match(steam64):
        raise _bad("player.steam64", "debe ser el Steam64 (17 cifras) en texto")
    if not isinstance(player.get("name"), str):
        raise _bad("player.name", "debe ser texto")
    if not isinstance(player.get("type"), str) or not player["type"]:
        raise _bad("player.type", "debe ser texto no vacío")
    pos = player.get("pos")
    if not isinstance(pos, list) or len(pos) != 3 or not all(_is_number(part) for part in pos):
        raise _bad("player.pos", "debe ser [x, alt, z] con tres números")
    if not isinstance(player.get("alive"), bool):
        raise _bad("player.alive", "debe ser booleano")


def validate_snapshot(data: Any) -> int:
    """Valida `m_Data` de `inventory_snapshot` y devuelve el número de objetos.

    La puerta de seguridad de la foto: lista cerrada de claves (§1.1), los
    tipos de cada campo, la profundidad de los objetos y la de **todo** el
    documento (para que ni `copy.deepcopy` ni `scrub_positions` tengan que
    recorrer algo desmedido). Lanza `SnapshotDataError` (mensaje en `detail`)
    si no cumple §1.1.
    """
    try:
        if not isinstance(data, dict):
            raise _bad("raíz", "debe ser un objeto JSON")
        check_json_depth(data)
        _check_player(data.get("player"))
        tick = data.get("taken_at_tick")
        if not _is_int(tick) or tick < 0:
            raise _bad("taken_at_tick", "debe ser un entero no negativo")
        if "hands" not in data:
            raise _bad("hands", "falta el campo")
        if "attachments" not in data:
            raise _bad("attachments", "falta el campo")
        if "source" in data and (not isinstance(data["source"], str) or not data["source"]):
            raise _bad("source", "debe ser texto no vacío")
        if "truncated" in data and not isinstance(data["truncated"], bool):
            raise _bad("truncated", "debe ser booleano")

        counter = [0]
        hands = data.get("hands")
        if hands is not None:
            _check_item(hands, 1, "hands", counter)
        attachments = data.get("attachments")
        if not isinstance(attachments, list):
            raise _bad("attachments", "debe ser una lista")
        for index, item in enumerate(attachments):
            _check_item(item, 1, f"attachments[{index}]", counter)
        return counter[0]
    except SnapshotDataError:
        raise
    except (TypeError, ValueError, KeyError, IndexError, AttributeError, RecursionError) as exc:
        # Blindaje: cualquier rareza del mod se convierte en error controlado.
        raise SnapshotDataError(f"m_Data inválido: {exc}") from exc


def is_db_document(doc: Any) -> bool:
    """True si el documento es de esquema 2 (el de `players.db`, PLAN §3)."""
    return isinstance(doc, dict) and doc.get("schema") == 2


def validate_photo(doc: Any) -> int:
    """Valida la foto del jugador y devuelve su número de objetos.

    B3 (PLAN §1): reparte por esquema. Esquema 2 → `inventory_db.validate_doc`
    (esquema cerrado, índices, un solo padre y profundidad); cualquier otro →
    `validate_snapshot`, que es la foto del mod y sigue intacta. Los dos caminos
    lanzan `SnapshotDataError`, que es lo que ya esperan las cinco puertas.
    """
    if is_db_document(doc):
        try:
            return inventory_db.validate_doc(doc)
        except SnapshotDataError:
            raise
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            raise SnapshotDataError(str(exc) or "documento inválido") from exc
    return validate_snapshot(doc)


def photo_steam64(doc: Any) -> str:
    """Steam64 del que es la foto, en los dos esquemas ("" si no lo dice)."""
    if not isinstance(doc, dict):
        return ""
    if is_db_document(doc):
        value = doc.get("steam64")
        return str(value) if isinstance(value, str) else ""
    player = doc.get("player")
    if not isinstance(player, dict):
        return ""
    value = player.get("steam64")
    return str(value) if value is not None else ""


# -- canal ------------------------------------------------------------------


def check_channel(cfg: Config, action: str = SNAPSHOT_ACTION) -> dict[str, Any]:
    """Canal vivo que anuncia `action`; si no, `ChannelDown`/`ModUnsupported`.

    El canal se elige **por acción**: StorageLogger si su `status.json` está
    vivo y la anuncia, y si no SimpleGroup (BRIEF v2.1 §2). El estado devuelto
    lleva `mod` (para recordarlo en la orden) y `base` (la carpeta `admin/` del
    mod, para encolar y leer en el canal correcto).

    Sin ningún canal vivo es el error de siempre con el canal apagado (503);
    con el mod vivo pero sin anunciar la acción, el 409 de «actualízalo».
    """
    from .sources import inventorysource

    profile = cfg.dayz.profile_dir
    channel = inventorysource.channel_for(profile, action)
    if channel is not None:
        mod, base, status = channel
        return {**status, "mod": mod, "base": base}
    alive = [
        (mod, adminqueue.channel_status(profile, base=base))
        for mod, base in inventorysource.admin_sources(profile)
    ]
    alive = [(mod, status) for mod, status in alive if status.get("alive")]
    if not alive:
        raise ChannelDown(
            f"Canal de admin inactivo: {inventorysource.channel_reason(profile, action)}"
        )
    label = "inventario" if action == SNAPSHOT_ACTION else action
    detail = "; ".join(
        f"{mod}: canal v{status.get('version')} sin {action} en m_Actions"
        for mod, status in alive
    )
    raise ModUnsupported(f"el mod no soporta {label} (actualízalo): {detail}")


def _channel_of_mod(cfg: Config, mod: str, action: str) -> dict[str, Any]:
    """Canal concreto `mod`, vivo y anunciando `action`, o el error de siempre.

    Se usa al cancelar una orden pendiente: la cancelación tiene que ir al mismo
    canal donde espera la pendiente, no al que toque por prioridad.
    """
    profile = cfg.dayz.profile_dir
    base = adminqueue.channel_base(profile, mod)
    if base is None:
        raise ChannelDown("Canal de admin inactivo: dayz.profile_dir no configurado")
    status = adminqueue.channel_status(profile, base=base)
    if not status["alive"]:
        raise ChannelDown(f"Canal de admin inactivo: {mod}: {status['reason']}")
    if not adminqueue.supports(status, action):
        raise ModUnsupported(
            f"el mod no soporta {action} (actualízalo): canal v{status.get('version')} "
            f"sin {action} en m_Actions"
        )
    return {**status, "mod": mod, "base": base}


# Nombre interno que usaban `start_snapshot` y `start_edit`.
_channel = check_channel


def _enqueue(
    cfg: Config,
    action: str,
    steam64: str,
    actor: str,
    channel: dict[str, Any],
    args: dict[str, Any],
) -> str:
    """Encola la orden en el canal elegido y registra `admin_orders`. Devuelve el id."""
    base = channel.get("base")
    try:
        order_id = adminqueue.enqueue(
            cfg.dayz.profile_dir, action, "", steam64, actor, args=args, base=base
        )
    except adminqueue.AdminQueueError as exc:
        # Validación = 400; fallo al escribir el inbox = 503 (canal roto).
        code = 503 if str(exc).startswith("no se pudo encolar") else 400
        raise InventoryError(f"no se puede encolar la orden de inventario: {exc}", code) from exc
    created = time.time()
    # La orden recuerda su canal: `resolve_order`/`cancel`/`read_result` miran
    # el `inbox`/`outbox` de ese mod, no siempre el de SimpleGroup.
    audit.create_order(
        cfg.db_path,
        order_id,
        action,
        "",
        steam64,
        actor,
        created,
        channel=str(channel.get("mod") or adminqueue.MOD_SIMPLEGROUP),
    )
    orders.remember_poll_seconds(cfg, channel["poll_seconds"])
    return order_id


def start_snapshot(cfg: Config, steam64: str, actor: str) -> tuple[str, dict[str, Any]]:
    """Comprueba el canal, encola `inventory_snapshot` y registra la auditoría."""
    channel = _channel(cfg)
    order_id = _enqueue(cfg, SNAPSHOT_ACTION, steam64, actor, channel, {})
    audit.begin_inventory_op(cfg.db_path, order_id, actor, steam64, SNAPSHOT_ACTION)
    return order_id, channel


def start_edit(
    cfg: Config,
    steam64: str,
    actor: str,
    action: str,
    args: dict[str, Any],
    *,
    item_type: str,
    net: list[int] | None = None,
    item_path: list[Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Encola una edición (`inventory_remove`/`inventory_add`) y la audita (§2).

    La foto «de antes» es la última que tenga el panel de ese jugador, si la hay.
    """
    if action not in EDIT_ACTIONS:
        raise InventoryError(f"acción de edición desconocida: {action!r}", 400)
    channel = _channel(cfg, action)
    order_id = _enqueue(cfg, action, steam64, actor, channel, args)
    before = audit.latest_inventory_photo(cfg.db_path, steam64)
    audit.begin_inventory_op(
        cfg.db_path,
        order_id,
        actor,
        steam64,
        action,
        item_type=item_type,
        net="" if net is None else json.dumps(net),
        item_path="" if item_path is None else json.dumps(item_path),
        photo_before=None if before is None else before["blob"],
    )
    return order_id, channel


async def await_result(
    cfg: Config,
    order_id: str,
    *,
    interval: float = WAIT_INTERVAL_SECONDS,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Espera el `outbox` con los plazos de `orders.py`. Devuelve (fila, resultado).

    El documento se captura antes de `resolve_order`, porque cerrar la orden
    consume `outbox/<id>.json` (salvo con `queued`, que no se consume). El
    `outbox` se lee en el canal que guarda la orden (`channel`).
    """
    profile = cfg.dayz.profile_dir

    def sent() -> tuple[Any, float]:
        base = orders.order_base(profile, audit.get_order(cfg.db_path, order_id))
        channel = adminqueue.channel_status(profile, base=base)
        return base, adminqueue.result_wait_seconds(orders.poll_seconds(cfg, channel))

    base, wait = await asyncio.to_thread(sent)
    deadline = time.time() + wait + orders.EXTRA_GRACE_SECONDS + 2.0
    while True:
        doc = await asyncio.to_thread(adminqueue.read_result, profile, order_id, base=base) if profile else None
        captured: dict[str, Any] = {}
        row = await run_in_turn(orders.resolve_order, cfg, order_id, capture=captured)
        # El mod pudo escribir el outbox entre las dos lecturas, y resolve_order ya
        # lo consumió: vale el que leyó él.
        doc = captured.get("doc", doc)
        if doc is not None or row is None or row["status"] in orders.TERMINAL:
            return row, doc
        if time.time() >= deadline:
            return row, doc
        await asyncio.sleep(interval)


def _body(
    *,
    ok: bool,
    status: str,
    result: str,
    data: Any = None,
    source: str | None = None,
    taken_at: Any = None,
    detail: str = "",
    order_id: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "ok": ok,
        "status": status,
        "result": result,
        "data": data,
        "source": source,
        "taken_at": taken_at,
        "detail": detail,
    }
    if order_id is not None:
        body["order_id"] = order_id
    return body


def _flags(
    body: dict[str, Any],
    *,
    applied: bool,
    has_photo: bool,
) -> dict[str, Any]:
    """Añade a la respuesta de una edición los dos campos que lee la interfaz.

    - `applied`: el mod dio la edición por aplicada (`m_Result = ok`). Con
      `has_photo` falso dice exactamente «se aplicó, pero no hay foto nueva»
      (mod V2b cuando la foto pasa de 256 KB, ver `complete_edit`).
    - `has_photo`: llegó la foto «de después» y es válida (`data` no es null).
    """
    body["applied"] = applied
    body["has_photo"] = has_photo
    return body


def _taken_at(data: Any, received: float) -> Any:
    """Fecha de la foto: la que dé el mod, o el momento de recibirla."""
    if isinstance(data, dict):
        value = data.get("taken_at")
        if isinstance(value, str) and value:
            return value
        if _is_number(value):
            return float(value)
    return received


def _source_of(data: Any) -> str:
    raw = data.get("source") if isinstance(data, dict) else None
    return SOURCE_DISCONNECT if raw == SOURCE_DISCONNECT else SOURCE_LIVE


def _validated(data: Any, row: dict[str, Any] | None) -> int:
    """Valida la foto y que sea del jugador pedido. Lanza `SnapshotDataError`."""
    count = validate_photo(data)
    expected = str((row or {}).get("player_uid") or "")
    reported = photo_steam64(data)
    if expected and reported != expected:
        raise SnapshotDataError(
            f"m_Data inválido: el mod devolvió el jugador {reported} y se pidió {expected}"
        )
    return count


#: Acciones que tienen fila en `inventory_ops` (las que el finalizador cierra).
FINALIZE_ACTIONS = (SNAPSHOT_ACTION,) + EDIT_ACTIONS


def result_persistence(
    row: dict[str, Any] | None,
    doc: dict[str, Any] | None,
    result: str = "",
    detail: str = "",
) -> dict[str, Any]:
    """Lo que el finalizador escribe junto al estado de una orden (sin tocar la BD).

    Calcula qué foto (`inventory_photos`), qué foto «de después» y qué cierre de
    `inventory_ops` corresponden al resultado del `outbox`, con las mismas reglas
    que `complete`/`complete_edit` (validación incluida). `orders` lo pasa a
    `audit.commit_order_result`, de modo que estado, foto, cierre y auditoría se
    confirman en una transacción **antes** de consumir el fichero (SPEC-V3 §6).
    `result`/`detail` son los que se están confirmando (para un cierre sin
    `outbox`: plazo vencido).

    Devuelve `{"photo"?, "photo_after"?, "op"?}`; `{}` si la orden no es de
    inventario, si aún no es final (`queued`) o si no hay nada que persistir.
    """
    action = str((row or {}).get("action") or "")
    if action not in FINALIZE_ACTIONS:
        return {}
    edit = action in EDIT_ACTIONS
    if doc is None:
        # Cierre sin resultado del mod (plazo vencido / sin confirmar).
        return {
            "op": {
                "result": str(result or (row or {}).get("status") or "unknown"),
                "object_count": None,
                "detail": str(detail or ""),
            }
        }
    code = str(doc.get("m_Result") or "failed")
    detail = str(doc.get("m_Detail") or "")
    if code == adminqueue.QUEUED_RESULT:  # no final: la fila sigue abierta
        return {}
    if code != "ok":
        return {"op": {"result": code, "object_count": None, "detail": detail}}

    data = doc.get("m_Data")
    if data is None and edit:
        # El mod aplicó la edición pero la foto no cabía en el outbox (V2b).
        return {
            "op": {
                "result": "ok",
                "object_count": None,
                "detail": detail or APPLIED_WITHOUT_PHOTO_DETAIL,
            }
        }
    try:
        count = _validated(data, row)
    except SnapshotDataError as exc:
        return {"op": {"result": "bad_data", "object_count": None, "detail": str(exc)}}

    steam64 = str((row or {}).get("player_uid") or _snapshot_steam(data))
    payload: dict[str, Any] = {
        "photo": {"steam64": steam64, "source": _source_of(data), "data": data},
        "op": {"result": "ok", "object_count": count, "detail": detail},
    }
    if edit:
        payload["photo_after"] = data
    return payload


def complete(
    cfg: Config,
    order_id: str,
    row: dict[str, Any] | None,
    doc: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    """Cierra la orden, valida la foto y construye `(http_status, cuerpo)`."""
    status = str((row or {}).get("status") or "unknown")
    received = time.time()

    if doc is None:
        result = str((row or {}).get("result") or status)
        detail = str((row or {}).get("detail") or "sin resultado del mod")
        audit.finish_inventory_op(cfg.db_path, order_id, result, None, detail, at=received)
        return 200, _body(ok=False, status=status, result=result, detail=detail)

    code = str(doc.get("m_Result") or "failed")
    detail = str(doc.get("m_Detail") or "")
    data = doc.get("m_Data")
    count: int | None = None
    source: str | None = None
    taken_at: Any = None

    if code == "ok":
        try:
            count = _validated(data, row)
        except SnapshotDataError as exc:
            audit.finish_inventory_op(cfg.db_path, order_id, "bad_data", None, str(exc), at=received)
            body = _body(ok=False, status=status, result="bad_data", detail=str(exc))
            return 502, body

        source = _source_of(data)
        taken_at = _taken_at(data, received)
        # Última foto válida del jugador: la «de antes» de la próxima edición.
        steam64 = str((row or {}).get("player_uid") or _snapshot_steam(data))
        audit.save_inventory_photo(cfg.db_path, steam64, data, source=source, at=received)

    audit.finish_inventory_op(cfg.db_path, order_id, code, count, detail, at=received)
    ok = code in ("ok", "not_online", "not_alive")
    return 200, _body(
        ok=ok,
        status=status,
        result=code,
        data=data if code == "ok" else None,
        source=source,
        taken_at=taken_at,
        detail=detail,
    )


def complete_edit(
    cfg: Config,
    order_id: str,
    row: dict[str, Any] | None,
    doc: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    """Cierra una edición (§2) y construye `(http_status, cuerpo)`.

    - `ok` con `m_Data`: 200 con la foto nueva validada (y la guarda como «de después»).
    - `ok` sin `m_Data`: 200, edición aplicada sin foto nueva (mod V2b cuando la
      foto pasa de 256 KB: `m_Detail` acaba en «; snapshot too large»). Se
      registra `ok` con `object_count` NULL y sin foto «de después»; la
      respuesta lo dice con `applied: true` + `has_photo: false`.
    - `ok` con `m_Data` inválido: 502 `bad_data` (el mod sí dio la edición por
      aplicada: `applied: true`, `has_photo: false`).
    - `queued`: 202, orden no final; la fila de auditoría sigue abierta.
    - código de §1.4 (`not_found`, `bad_class`, ...): 200 con ese `result`.

    Todas las respuestas llevan `applied` y `has_photo` (ver `_flags`).
    """
    received = time.time()
    status = str((row or {}).get("status") or "unknown")

    if doc is None:
        result = str((row or {}).get("result") or status)
        detail = str((row or {}).get("detail") or "sin resultado del mod")
        audit.finish_inventory_op(cfg.db_path, order_id, result, None, detail, at=received)
        return 200, _flags(
            _body(ok=False, status=status, result=result, detail=detail, order_id=order_id),
            applied=False,
            has_photo=False,
        )

    code = str(doc.get("m_Result") or "failed")
    detail = str(doc.get("m_Detail") or "")
    data = doc.get("m_Data")

    if code == adminqueue.QUEUED_RESULT:
        # §1.5: no final. La orden espera al jugador; la fila sigue abierta.
        audit.mark_inventory_queued(cfg.db_path, order_id, detail, at=received)
        body = _body(
            ok=True,
            status=orders.QUEUED,
            result=adminqueue.QUEUED_RESULT,
            detail=detail,
            order_id=order_id,
        )
        body["id"] = order_id
        body["pending"] = True
        return 202, _flags(body, applied=False, has_photo=False)

    if code == "ok" and data is None:
        # §1.1 + V2b: el mod aplicó la edición pero la foto nueva no cabía en el
        # outbox (256 KB) y responde `ok` SIN `m_Data`, con `m_Detail`
        # terminado en «; snapshot too large». La edición SÍ se aplicó: se
        # registra `ok` sin foto «de después» (la última foto no se toca) y la
        # respuesta lo dice con `applied: true` + `has_photo: false`.
        detail = detail or APPLIED_WITHOUT_PHOTO_DETAIL
        audit.finish_inventory_op(
            cfg.db_path, order_id, "ok", None, detail, at=received
        )
        return 200, _flags(
            _body(
                ok=True,
                status="ok",
                result="ok",
                detail=detail,
                order_id=order_id,
            ),
            applied=True,
            has_photo=False,
        )

    if code == "ok":
        try:
            count = _validated(data, row)
        except SnapshotDataError as exc:
            audit.finish_inventory_op(
                cfg.db_path, order_id, "bad_data", None, str(exc), at=received
            )
            return 502, _flags(
                _body(
                    ok=False,
                    status=status,
                    result="bad_data",
                    detail=str(exc),
                    order_id=order_id,
                ),
                # El mod dio la edición por aplicada; lo que no llegó es la foto.
                applied=True,
                has_photo=False,
            )

        source = _source_of(data)
        taken_at = _taken_at(data, received)
        audit.set_inventory_after(cfg.db_path, order_id, data)
        steam64 = str((row or {}).get("player_uid") or _snapshot_steam(data))
        audit.save_inventory_photo(cfg.db_path, steam64, data, source=source, at=received)
        audit.finish_inventory_op(cfg.db_path, order_id, "ok", count, detail, at=received)
        return 200, _flags(
            _body(
                ok=True,
                status="ok",
                result="ok",
                data=data,
                source=source,
                taken_at=taken_at,
                detail=detail,
                order_id=order_id,
            ),
            applied=True,
            has_photo=True,
        )

    audit.finish_inventory_op(cfg.db_path, order_id, code, None, detail, at=received)
    return 200, _flags(
        _body(
            ok=code in BUSINESS_RESULTS,
            status=status,
            result=code,
            detail=detail,
            order_id=order_id,
        ),
        applied=False,
        has_photo=False,
    )


# -- cola de órdenes pendientes (§1.5) --------------------------------------


def _snapshot_steam(data: Any) -> str:
    player = data.get("player") if isinstance(data, dict) else None
    return str(player.get("steam64")) if isinstance(player, dict) else ""


def start_cancel(cfg: Config, steam64: str, pending_id: str, actor: str) -> str:
    """Encola `inventory_cancel {"id": pending_id}` (§1.5). Devuelve el id del cancel.

    La cancelación va **al canal de la orden pendiente** (el que guarda su fila),
    porque es ese mod el que tiene la cola `pending/<steam64>/` y el que
    reescribirá su `outbox`.

    Es una orden sin vuelta atrás propia: el resultado final (`cancelled`) lo
    escribe el mod en el `outbox` de la orden pendiente, y el sondeo la cierra.
    """
    pending = audit.get_order(cfg.db_path, pending_id)
    mod = str((pending or {}).get("channel") or adminqueue.MOD_SIMPLEGROUP)
    channel = _channel_of_mod(cfg, mod, CANCEL_ACTION)
    try:
        cancel_id = adminqueue.enqueue(
            cfg.dayz.profile_dir,
            CANCEL_ACTION,
            "",
            steam64,
            actor,
            args={"id": pending_id},
            base=channel.get("base"),
        )
    except adminqueue.AdminQueueError as exc:
        code = 503 if str(exc).startswith("no se pudo encolar") else 400
        raise InventoryError(f"no se puede encolar la cancelación: {exc}", code) from exc
    audit.log(
        cfg.db_path,
        CANCEL_ACTION,
        actor,
        target=steam64,
        result="pending",
        detail=f"orden={cancel_id} cancela la pendiente {pending_id}",
    )
    return cancel_id


def poll_queued_orders(cfg: Config) -> list[dict[str, Any]]:
    """Resuelve las órdenes en cola y concilia las tardías.

    Idempotente: si el mod aún no ha dejado resultado final la orden sigue
    `queued` y no se toca nada; si lo dejó, `resolve_order` la cierra con el
    finalizador único (estado, foto «de después», cierre de `inventory_ops` y
    auditoría en una transacción, antes de consumir el `outbox`).

    V2q: además recoge los resultados que llegaron después de que el panel
    cancelara por plazo (`orders.reconcile_late`), con el mismo finalizador.
    """
    closed: list[dict[str, Any]] = []
    for order_id in audit.queued_order_ids(cfg.db_path):
        row = orders.resolve_order(cfg, order_id)
        if row is None or row.get("status") == orders.QUEUED:
            continue  # sigue esperando al jugador
        closed.append(row)
    closed.extend(_complete_reconciled(cfg))
    return closed


def _complete_reconciled(cfg: Config) -> list[dict[str, Any]]:
    """Recoge las órdenes que `orders.reconcile_late` concilió.

    El estado, la foto «de después» y el cierre de `inventory_ops` ya los dejó
    el finalizador único de `orders` (`audit.commit_order_result`) en su
    transacción, antes de consumir el `outbox`; aquí solo se devuelven las filas
    para el recuento del sondeo.
    """
    return [item["row"] for item in orders.reconcile_late(cfg)]


async def queued_poller(cfg: Config, interval: float = POLL_QUEUED_INTERVAL_SECONDS) -> None:
    """Tarea del ciclo de vida de la app: sondea las órdenes en cola cada `interval` s.

    La BD rota no debe matar el sondeo: el error se ignora hasta el siguiente
    ciclo. Al cerrar la app la tarea se cancela (`CancelledError` propaga).
    """
    delay = max(0.01, float(interval))
    while True:
        await asyncio.sleep(delay)
        try:
            await background.to_thread_waiting(poll_queued_orders, cfg)
        except (sqlite3.Error, OSError):
            continue


def pending_orders(
    cfg: Config, steam64: str, *, with_details: bool = False
) -> list[dict[str, Any]]:
    """Órdenes `queued` de un jugador, en la forma que consume la interfaz.

    `actor` sale como **etiqueta de operador** (Steam64, o «panel» en modo
    password): nunca su IP ni su id de sesión (`BRIEF` 8; el texto completo solo
    con `audit.view`). Con `with_details=True` se devuelve el texto de auditoría
    completo, para una ruta cuya sesión tenga `audit.view`.
    """
    out: list[dict[str, Any]] = []
    for row in audit.player_queued_orders(cfg.db_path, steam64):
        net = _loads_or_none(row.get("net"))
        item_path = _loads_or_none(row.get("item_path"))
        created = row.get("created")
        actor = str(row.get("actor") or "")
        out.append(
            {
                "id": row["id"],
                "action": row["action"],
                "type": row.get("item_type") or "",
                "net": net,
                "path": item_path,
                "created": created,
                "created_iso": _iso(created),
                "actor": actor if with_details else orders.operator_label(actor),
                "detail": row.get("detail") or "",
            }
        )
    return out


def _loads_or_none(value: Any) -> Any:
    if not isinstance(value, str) or not value:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return None


def _iso(stamp: Any) -> str | None:
    if not isinstance(stamp, (int, float)) or isinstance(stamp, bool):
        return None
    import datetime as dt

    return dt.datetime.fromtimestamp(float(stamp)).isoformat(timespec="seconds")


def check_confirm(body: dict[str, Any]) -> None:
    """`confirm: true` explícito en el cuerpo (§5: sin confirmación, 400)."""
    value = body.get("confirm")
    if value is not True and str(value).strip().lower() not in ("true", "1", "on", "yes"):
        raise InventoryError("falta 'confirm: true' en el cuerpo de la petición", 400)


def request_type(value: Any) -> str:
    """Valida el formato de `type` (§2, §5): la existencia la decide el mod."""
    if not isinstance(value, str) or not TYPE_PATTERN.match(value):
        raise InventoryError(
            "'type' inválido: se espera una clase de 1-64 caracteres [A-Za-z0-9_]", 400
        )
    return value


def request_net(value: Any) -> list[int]:
    """Valida el formato de `net` en la petición (400, no 502: es del panel)."""
    problem = _net_problem(value)
    if problem:
        raise InventoryError(problem, 400)
    return list(value)


def request_path(value: Any) -> list[Any]:
    """Valida el formato de `path` en la petición (§1.5)."""
    problem = _path_problem(value)
    if problem:
        suffix = f".path{problem[0]}" if problem[0] else ".path"
        raise InventoryError(f"{suffix}: {problem[1]}", 400)
    return list(value)


def request_quantity(value: Any) -> int | None:
    """`quantity` opcional: entero 1..1000000, o None."""
    if value is None:
        return None
    if not _is_int(value) or value < 1 or value > 1_000_000:
        raise InventoryError("'quantity' inválido: entero entre 1 y 1000000", 400)
    return value
