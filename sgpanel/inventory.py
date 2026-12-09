"""Ficha de inventario del jugador (V2a, `docs/SPEC-V2.md` §1.1 y §2).

Solo lectura: el panel encola `inventory_snapshot` por el canal de admin v2,
espera el resultado con los plazos del contrato (`sgpanel/orders.py`) y valida
la estructura de `m_Data` antes de devolverla. La foto al desconectar
(`m_Data.source = "disconnect"`) llega por el mismo camino.

La validación es la puerta de seguridad del panel: `m_Data` viene del mod, pero
no se confía en él. Nunca se propaga una excepción sin capturar hacia la API.
"""

from __future__ import annotations

import asyncio
import math
import time
from pathlib import Path
from typing import Any

from . import audit, orders
from .config import Config
from .sources import adminqueue

SNAPSHOT_ACTION = adminqueue.SNAPSHOT_ACTION

# Límites del contrato §1.1 (profundidad y número de objetos).
MAX_DEPTH = 6
MAX_OBJECTS = 400

# Sondeo del endpoint mientras espera el `outbox` (los plazos mandan).
WAIT_INTERVAL_SECONDS = 0.2

# `m_Data.source` cuando la foto es en vivo (la de desconexión la marca el mod).
SOURCE_LIVE = "live"
SOURCE_DISCONNECT = "disconnect"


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
    """El mod no anuncia `inventory_snapshot` (409: actualízalo)."""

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


def _check_net(value: Any, where: str) -> None:
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(_is_int(part) and part >= 0 for part in value)
    ):
        raise _bad(where, "'net' debe ser [low, high] de dos enteros no negativos")


def _check_path(path: Any, where: str) -> None:
    if not isinstance(path, list) or not path:
        raise _bad(where, "'path' debe ser una lista no vacía")
    if len(path) > MAX_DEPTH + 2:
        raise _bad(where, f"'path' con más de {MAX_DEPTH + 2} pasos")
    for index, step in enumerate(path):
        if not isinstance(step, dict) or not step:
            raise _bad(f"{where}.path[{index}]", "cada paso debe ser un objeto")
        has_slot = "slot" in step
        has_cargo = "cargo" in step
        if has_slot == has_cargo:
            raise _bad(f"{where}.path[{index}]", "cada paso lleva 'slot' o 'cargo' (uno solo)")
        if has_slot and (not isinstance(step["slot"], str) or not step["slot"]):
            raise _bad(f"{where}.path[{index}]", "'slot' debe ser texto no vacío")
        if has_cargo:
            cargo = step["cargo"]
            if (
                not isinstance(cargo, list)
                or len(cargo) != 2
                or not all(_is_int(part) and part >= 0 for part in cargo)
            ):
                raise _bad(f"{where}.path[{index}]", "'cargo' debe ser [fila, columna]")


def _check_item(item: Any, depth: int, where: str, counter: list[int]) -> None:
    if depth > MAX_DEPTH:
        raise _bad(where, f"profundidad mayor de {MAX_DEPTH}")
    if not isinstance(item, dict):
        raise _bad(where, "cada objeto debe ser un objeto JSON")
    counter[0] += 1
    if counter[0] > MAX_OBJECTS:
        raise _bad(where, f"más de {MAX_OBJECTS} objetos")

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

    Lanza `SnapshotDataError` (mensaje en `detail`) si no cumple §1.1.
    """
    try:
        if not isinstance(data, dict):
            raise _bad("raíz", "debe ser un objeto JSON")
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
    except (TypeError, ValueError, KeyError, IndexError, AttributeError) as exc:
        # Blindaje: cualquier rareza del mod se convierte en error controlado.
        raise SnapshotDataError(f"m_Data inválido: {exc}") from exc


# -- canal ------------------------------------------------------------------


def _channel(cfg: Config) -> dict[str, Any]:
    channel = adminqueue.channel_status(cfg.dayz.profile_dir)
    if not channel["alive"]:
        raise ChannelDown(f"Canal de admin inactivo: {channel['reason']}")
    if not adminqueue.supports(channel, SNAPSHOT_ACTION):
        version = channel.get("version")
        raise ModUnsupported(
            f"el mod no soporta inventario (actualízalo): canal v{version} sin "
            f"{SNAPSHOT_ACTION} en m_Actions"
        )
    return channel


def start_snapshot(cfg: Config, steam64: str, actor: str) -> tuple[str, dict[str, Any]]:
    """Comprueba el canal, encola `inventory_snapshot` y registra la auditoría."""
    channel = _channel(cfg)
    profile = cfg.dayz.profile_dir
    try:
        order_id = adminqueue.enqueue(profile, SNAPSHOT_ACTION, "", steam64, actor, args={})
    except adminqueue.AdminQueueError as exc:
        # Validación = 400; fallo al escribir el inbox = 503 (canal roto).
        code = 503 if str(exc).startswith("no se pudo encolar") else 400
        raise InventoryError(f"no se puede encolar la orden de inventario: {exc}", code) from exc

    created = time.time()
    audit.create_order(cfg.db_path, order_id, SNAPSHOT_ACTION, "", steam64, actor, created)
    orders.remember_poll_seconds(cfg, channel["poll_seconds"])
    audit.begin_inventory_op(cfg.db_path, order_id, actor, steam64, SNAPSHOT_ACTION, at=created)
    return order_id, channel


async def await_result(
    cfg: Config,
    order_id: str,
    *,
    interval: float = WAIT_INTERVAL_SECONDS,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Espera el `outbox` con los plazos de `orders.py`. Devuelve (fila, resultado).

    El documento se captura antes de `resolve_order`, porque cerrar la orden
    consume `outbox/<id>.json`.
    """
    profile = cfg.dayz.profile_dir
    channel = adminqueue.channel_status(profile)
    deadline = (
        time.time()
        + adminqueue.result_wait_seconds(orders.poll_seconds(cfg, channel))
        + orders.EXTRA_GRACE_SECONDS
        + 2.0
    )
    while True:
        doc = adminqueue.read_result(profile, order_id) if profile else None
        captured: dict[str, Any] = {}
        row = orders.resolve_order(cfg, order_id, capture=captured)
        if doc is None:
            # El mod pudo escribir el outbox entre las dos lecturas y
            # resolve_order ya lo consumió: usar el que leyó él.
            doc = captured.get("doc")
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
) -> dict[str, Any]:
    return {
        "ok": ok,
        "status": status,
        "result": result,
        "data": data,
        "source": source,
        "taken_at": taken_at,
        "detail": detail,
    }


def _taken_at(data: Any, received: float) -> Any:
    """Fecha de la foto: la que dé el mod, o el momento de recibirla."""
    if isinstance(data, dict):
        value = data.get("taken_at")
        if isinstance(value, str) and value:
            return value
        if _is_number(value):
            return float(value)
    return received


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
            count = validate_snapshot(data)
            expected = str((row or {}).get("player_uid") or "")
            player = data.get("player") if isinstance(data, dict) else None
            reported = str(player.get("steam64")) if isinstance(player, dict) else ""
            if expected and reported != expected:
                raise SnapshotDataError(
                    f"m_Data inválido: el mod devolvió el jugador {reported} y se pidió {expected}"
                )
        except SnapshotDataError as exc:
            audit.finish_inventory_op(cfg.db_path, order_id, "bad_data", None, str(exc), at=received)
            body = _body(ok=False, status=status, result="bad_data", detail=str(exc))
            return 502, body

        raw_source = data.get("source") if isinstance(data, dict) else None
        source = SOURCE_DISCONNECT if raw_source == SOURCE_DISCONNECT else SOURCE_LIVE
        taken_at = _taken_at(data, received)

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
