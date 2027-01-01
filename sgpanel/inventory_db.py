"""Documento de inventario del jugador (esquema 2) leído de `players.db`.

Contrato: `docs/inventory-db/PLAN.md` §3, congelado. El módulo hace tres cosas:

- `build_doc`: traduce un blob ya decodificado (``decode_blob`` de
  `sgpanel/sources/playersdb_blob.py`) y el catálogo de clases al documento del
  contrato. El árbol va plano, con índices, en preorden y en el orden del blob.
- `validate_doc`: puerta de seguridad del panel. Esquema cerrado, índices en
  rango, un solo padre por nodo, sin ciclos, `id` único y profundidad ≤ 32.
- `read_player`: lee una fila de `players.db` en solo lectura, con una
  transacción corta y un reintento ante `busy`/`locked`, y devuelve el
  documento montado.

El documento no lleva la posición del jugador: `decode_blob` la devuelve y aquí
no se copia. Tampoco lleva el UID: solo el Steam64 que pidió el panel.

La base se lee con `connect_readonly` (`mode=ro`), nunca con `read_db` de la
skill, que exige una copia inmutable sin `-wal`. Leer una fila ya es coherente y
no copia megas cada pocos minutos (PLAN §1).
"""

from __future__ import annotations

import datetime as dt
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .identity import IdentityError, steam64_to_uid
from .sources.playersdb import PlayerDbError, connect_readonly
from .sources.playersdb_blob import MAX_BYTES, DecodeError, decode_blob

SCHEMA = 2
SOURCE = "players.db"

STATUSES = ("ok", "partial", "no_row", "no_data", "catalog_building", "error")
CATALOG_STATES = ("ready", "building", "error")
MODS_SOURCES = ("process", "config", "none")
LEVELS = ("pristine", "worn", "damaged", "badly_damaged", "ruined", "unknown")
#: Orden en el que se emiten las marcas (PLAN §3). El documento queda estable y
#: el front no depende del orden de descubrimiento.
FLAGS = (
    "unknown_class",
    "state_unreadable",
    "cargo_ambiguous",
    "grid_inferred",
    "out_of_grid",
    "quantity_scale_unknown",
)
#: Códigos de líquido conocidos. Otro código viaja como número, sin nombre.
LIQUIDS = {512: "water", 8192: "gasoline"}
#: Cortes de `sgpanel/static/app.js:2129-2131`, en salud (1 = íntegro).
HEALTH_CUTS = ((0.3, "badly_damaged"), (0.5, "damaged"), (0.7, "worn"))

ROOT_KEYS = frozenset(
    {
        "schema",
        "source",
        "steam64",
        "status",
        "detail",
        "read_at",
        "saved",
        "catalog",
        "roots",
        "nodes",
    }
)
SAVED_KEYS = frozenset({"saved_at", "precision_s", "db_mtime", "alive", "storage_version"})
CATALOG_KEYS = frozenset(
    {"state", "fingerprint", "mods_source", "mods", "unreadable", "unknown_classes"}
)
NODE_KEYS = frozenset(
    {
        "id",
        "class",
        "display_name",
        "known",
        "mod",
        "at",
        "size",
        "span",
        "fits",
        "grid",
        "slots",
        "health",
        "quantity",
        "liquid",
        "flags",
        "children",
    }
)
GRID_KEYS = frozenset({"w", "h", "source"})
HEALTH_KEYS = frozenset({"value", "level", "explicit"})
QUANTITY_KEYS = frozenset({"value", "max", "approx"})
LIQUID_KEYS = frozenset({"code", "name"})

SLOT_AT_KEYS = frozenset({"kind", "slot"})
CARGO_AT_KEYS = frozenset({"kind", "col", "row", "flip"})

#: Un reintento a los 200 ms ante `busy`/`locked` (PLAN §1).
RETRY_DELAY_S = 0.2
#: `detail` acotado: nunca el UID ni el blob, y nunca un volcado de SQLite.
MAX_DETAIL = 200
#: El lector ya acota a 32 niveles y 4096 objetos; el validador lo comprueba.
MAX_DEPTH = 32
NO_ROW_DETAIL = "El jugador no tiene fila en players.db"
NO_DATA_DETAIL = "El jugador no tiene blob guardado en players.db"

_HEX_ID = re.compile(r"[0-9a-f]{32}")


# --------------------------------------------------------------------------- #
# Blob decodificado -> documento
# --------------------------------------------------------------------------- #


def _health_level(value: float) -> str:
    """Nivel de salud con los cortes del front (`app.js:2129-2131`)."""
    if value == 0:
        return "ruined"
    for limit, level in HEALTH_CUTS:
        if value <= limit:
            return level
    return "pristine"


def _node_id(id_candidate: Any) -> str | None:
    """`id_candidate` (uuid en texto del lector) en hex de sus 16 bytes."""
    if not isinstance(id_candidate, str):
        return None
    text = id_candidate.replace("-", "").lower()
    return text if _HEX_ID.fullmatch(text) else None


def _positive_pair(value: Any) -> list[int] | None:
    """`[w, h]` del catálogo, o `None`: 0, negativos y `bool` no son tamaños.

    Muchos configs anulan la carga heredada con `itemsCargoSize[] = {0, 0};`:
    un `[0, 0]` no es una rejilla y no puede llegar al documento §3 (Neon P1 #7).
    """
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    out: list[int] = []
    for item in value:
        if not isinstance(item, int) or isinstance(item, bool) or item < 1:
            return None
        out.append(int(item))
    return out


def _catalog_size(entry: dict[str, Any] | None) -> list[int] | None:
    return _positive_pair(entry.get("size") if entry else None)


def _catalog_grid(entry: dict[str, Any] | None) -> list[int] | None:
    return _positive_pair(entry.get("cargo") if entry else None)


def _span(item: dict[str, Any], lookup) -> list[int] | None:
    """Lo que se pinta: el tamaño configurado, intercambiado si el objeto gira."""
    entry = lookup(item.get("classname")) if callable(lookup) else None
    size = _catalog_size(entry)
    cargo = item.get("cargo")
    if size is None or not cargo:
        return None
    return [size[1], size[0]] if cargo.get("flip") else [size[0], size[1]]


def _inferred_grid(item: dict[str, Any], lookup) -> list[int] | None:
    """Caja mínima que contiene a los hijos en carga de una clase desconocida.

    Es un límite inferior: los hijos también desconocidos no aportan tamaño y se
    quedan fuera de la caja. Nunca se inventa un 1×1 (PLAN §2).
    """
    width = height = 0
    for child in item.get("children") or ():
        cargo = child.get("cargo")
        span = _span(child, lookup)
        if not cargo or span is None:
            continue
        width = max(width, int(cargo.get("column") or 0) + span[0])
        height = max(height, int(cargo.get("row") or 0) + span[1])
    return [width, height] if width and height else None


def _quantity(state: dict[str, Any], entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """Cantidad numérica del blob, con su máximo de catálogo."""
    if "quantity" not in state:
        return None
    value = state["quantity"]
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return None
    maximum = entry.get("qmax") if entry else None
    if not isinstance(maximum, int) or isinstance(maximum, bool):
        maximum = None
    return {
        "value": float(value),
        "max": maximum,
        "approx": abs(float(value) - round(float(value))) > 0.01,
    }


def _liquid(state: dict[str, Any]) -> dict[str, Any] | None:
    """Líquido del blob: 0 es ninguno, 512 agua, 8192 gasolina, resto número."""
    code = state.get("liquid_type")
    if not isinstance(code, int) or isinstance(code, bool) or code == 0:
        return None
    return {"code": code, "name": LIQUIDS.get(code)}


def _axis(value: Any) -> int:
    """Coordenada entera ≥ 0 (`column`, `row`, `offset` del blob)."""
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


#: Marcas para un campo que el blob trae vacío y el §3 exige con contenido.
UNKNOWN_CLASS = "unknown"
UNKNOWN_SLOT = "unknown"


def _slot_name(value: Any) -> str:
    text = value.strip() if isinstance(value, str) else ""
    return text or UNKNOWN_SLOT


def _build_node(
    item: dict[str, Any],
    lookup,
    parent_grid: list[int] | None,
    unknown_classes: set[str],
    ids: set[str],
) -> dict[str, Any]:
    classname = item.get("classname")
    # `class: ""` no es válido en el §3 y un `None` se colaría como "None".
    classname = classname.strip() if isinstance(classname, str) else ""
    if not classname:
        classname = UNKNOWN_CLASS
    entry = lookup(classname) if callable(lookup) else None
    if not isinstance(entry, dict):
        entry = None
    known = entry is not None
    if not known:
        unknown_classes.add(str(classname))

    state = item.get("state") if isinstance(item.get("state"), dict) else None
    damage = item.get("damage") if isinstance(item.get("damage"), dict) else {}
    cargo = item.get("cargo") if isinstance(item.get("cargo"), dict) else None

    identifier = _node_id(item.get("id_candidate"))
    if identifier is None:
        identifier = _node_id(str(item.get("offset")))
    if identifier is None:
        identifier = "0" * 32
    # El §3 exige `id` único: dos objetos con el mismo `id_candidate` (o ninguno
    # y el mismo `offset`) no pueden compartir popup. Se desambigua con el
    # desplazamiento y, si sigue chocando, con un contador (Neon P1 #7).
    base = identifier
    salt = _axis(item.get("offset")) & 0xFFFFFFFF
    guard = 0
    while identifier in ids:
        identifier = f"{base[:16]}{salt:08x}{guard:08x}"
        guard += 1
    ids.add(identifier)

    size = _catalog_size(entry)
    if cargo is not None:
        at: dict[str, Any] = {
            "kind": "cargo",
            "col": _axis(cargo.get("column")),
            "row": _axis(cargo.get("row")),
            "flip": bool(cargo.get("flip")),
        }
        span = _span(item, lookup)
    else:
        at = {"kind": "slot", "slot": _slot_name(item.get("slot"))}
        span = None

    if span is not None and parent_grid is not None:
        fits: bool | None = int(at["col"]) + span[0] <= parent_grid[0] and (
            int(at["row"]) + span[1] <= parent_grid[1]
        )
    else:
        fits = None

    cargo_size = _catalog_grid(entry)
    if cargo_size is not None:
        grid: dict[str, Any] | None = {
            "w": cargo_size[0],
            "h": cargo_size[1],
            "source": "catalog",
        }
    elif not known:
        inferred = _inferred_grid(item, lookup)
        grid = None if inferred is None else {"w": inferred[0], "h": inferred[1], "source": "inferred"}
    else:
        grid = None

    if state is None:
        health: dict[str, Any] | None = None
    else:
        candidate = damage.get("health01_candidate")
        if (
            isinstance(candidate, (int, float))
            and not isinstance(candidate, bool)
            and math.isfinite(candidate)
        ):
            value = min(max(float(candidate), 0.0), 1.0)
            health = {"value": value, "level": _health_level(value), "explicit": True}
        else:
            health = {"value": None, "level": "unknown", "explicit": False}

    quantity = _quantity(state or {}, entry)
    scale_unknown = bool(
        state
        and isinstance(state.get("encoding"), dict)
        and isinstance(state["encoding"].get("quantity"), dict)
        and state["encoding"]["quantity"].get("tag") == "c8"
    )

    marks = set()
    if not known:
        marks.add("unknown_class")
    if state is None:
        marks.add("state_unreadable")
    if entry is not None and entry.get("cargo_ambiguous") is True and cargo_size is not None:
        marks.add("cargo_ambiguous")
    if grid is not None and grid["source"] == "inferred":
        marks.add("grid_inferred")
    if fits is False:
        marks.add("out_of_grid")
    if scale_unknown:
        marks.add("quantity_scale_unknown")

    attachments = list(entry.get("attachments") or ()) if entry is not None else None

    return {
        "id": identifier,
        "class": str(classname),
        "display_name": entry.get("display_name") if entry else None,
        "known": known,
        "mod": entry.get("mod") if entry else None,
        "at": at,
        "size": size,
        "span": span,
        "fits": fits,
        "grid": grid,
        "slots": attachments,
        "health": health,
        "quantity": quantity,
        "liquid": _liquid(state or {}),
        "flags": [flag for flag in FLAGS if flag in marks],
        "children": [],
    }


def _saved_block(saved: dict[str, Any] | None, alive: Any, storage_version: Any) -> dict[str, Any]:
    saved = saved if isinstance(saved, dict) else {}
    if alive is None:
        alive = saved.get("alive")
    if alive is not None:
        alive = bool(alive)
    if not isinstance(storage_version, int) or isinstance(storage_version, bool):
        storage_version = saved.get("storage_version")
        if not isinstance(storage_version, int) or isinstance(storage_version, bool):
            storage_version = None
    precision = saved.get("precision_s")
    if not isinstance(precision, (int, float)) or isinstance(precision, bool):
        precision = None
    return {
        "saved_at": saved.get("saved_at"),
        "precision_s": precision,
        "db_mtime": saved.get("db_mtime"),
        "alive": alive,
        "storage_version": storage_version,
    }


def _catalog_block(
    catalog_meta: dict[str, Any] | None, unknown_classes: Iterable[str]
) -> dict[str, Any]:
    meta = catalog_meta if isinstance(catalog_meta, dict) else {}
    state = meta.get("state")
    if state not in CATALOG_STATES:
        state = "building"
    mods_source = meta.get("mods_source")
    if mods_source not in MODS_SOURCES:
        mods_source = "none"
    fingerprint = meta.get("fingerprint")
    if not isinstance(fingerprint, str):
        fingerprint = None
    names = {str(name) for name in unknown_classes}
    names.update(str(name) for name in meta.get("unknown_classes") or ())
    return {
        "state": state,
        "fingerprint": fingerprint,
        "mods_source": mods_source,
        "mods": [str(mod) for mod in meta.get("mods") or ()],
        "unreadable": [str(pbo) for pbo in meta.get("unreadable") or ()],
        "unknown_classes": sorted(names),
    }


def _document(
    *,
    steam64: str | int,
    status: str,
    detail: str,
    read_at: str,
    saved: dict[str, Any] | None,
    catalog_meta: dict[str, Any] | None,
    alive: Any = None,
    storage_version: Any = None,
    unknown_classes: set[str] | list[str] = (),
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "source": SOURCE,
        "steam64": str(steam64),
        "status": status,
        "detail": detail,
        "read_at": read_at,
        "saved": _saved_block(saved, alive, storage_version),
        "catalog": _catalog_block(catalog_meta, unknown_classes),
        "roots": [],
        "nodes": [],
    }


def build_doc(
    decoded: dict[str, Any],
    lookup: Callable[[str], dict[str, Any] | None],
    *,
    steam64: str | int,
    read_at: str,
    saved: dict[str, Any] | None = None,
    catalog_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Blob decodificado + catálogo -> documento del contrato (§3).

    `lookup(classname)` devuelve la entrada del catálogo (forma de
    `tests/fixtures/inventory_db/catalog_min.json`) o `None` si la clase es
    desconocida. Los nodos salen en preorden y en el orden del blob; `roots` y
    `children` son índices a `nodes`.
    """
    character = decoded.get("character") if isinstance(decoded, dict) else None
    character = character if isinstance(character, dict) else {}
    state = character.get("state")
    # `status: unsupported` del lector solo marca datos nativos (munición de
    # cargadores) que el panel no muestra; no hace parcial la lectura.
    if not isinstance(decoded, dict):
        detail = "lector: resultado ilegible"
    elif state is None:
        detail = "lector: estado del personaje ilegible; el resto se muestra"
    else:
        detail = ""
    status = "partial" if detail else "ok"

    doc = _document(
        steam64=steam64,
        status=status,
        detail=detail,
        read_at=read_at,
        saved=saved,
        catalog_meta=catalog_meta,
        alive=decoded.get("alive") if isinstance(decoded, dict) else None,
        storage_version=character.get("storage_version"),
    )
    nodes = doc["nodes"]
    unknown_classes: set[str] = set()
    ids: set[str] = set()

    def walk(item: dict[str, Any], parent_grid: list[int] | None) -> int:
        index = len(nodes)
        node = _build_node(item, lookup, parent_grid, unknown_classes, ids)
        nodes.append(node)
        grid = node["grid"]
        child_grid = [grid["w"], grid["h"]] if grid is not None else None
        node["children"] = [walk(child, child_grid) for child in item.get("children") or ()]
        return index

    inventory = decoded.get("inventory") if isinstance(decoded, dict) else None
    for item in inventory or ():
        if isinstance(item, dict):
            doc["roots"].append(walk(item, None))
    doc["catalog"] = _catalog_block(catalog_meta, unknown_classes)
    return doc


# --------------------------------------------------------------------------- #
# Validación (esquema cerrado)
# --------------------------------------------------------------------------- #


def _fail(where: str, reason: str) -> None:
    raise ValueError(f"documento inválido: {where}: {reason}")


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    # `float("nan") < 0` es False: sin `isfinite` un `NaN`/`Infinity` pasaba el
    # validador y rompía al serializar (`allow_nan=False`, `JSON.parse`).
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _keys(value: Any, expected: frozenset[str], where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(where, "se esperaba un objeto")
    if type(value) is dict and (type(expected) is frozenset or type(expected) is set):
        extra = set(value) - expected
        try:
            extra = sorted(extra) if extra else []
        except BaseException:
            del extra
            raise
        missing = expected - set(value)
        try:
            missing = sorted(missing) if missing else []
        except BaseException:
            del missing
            raise
    else:
        extra = sorted(set(value) - expected)
        missing = sorted(expected - set(value))
    if extra:
        _fail(where, f"claves inesperadas: {', '.join(extra)}")
    if missing:
        _fail(where, f"faltan claves: {', '.join(missing)}")
    return value


def _enum(value: Any, allowed: tuple[str, ...], where: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        _fail(where, f"valor no permitido: {value!r}")
    return value


def _opt_str(value: Any, where: str) -> None:
    if value is not None and not isinstance(value, str):
        _fail(where, "se esperaba texto o null")


def _size_pair(value: Any, where: str) -> None:
    if value is None:
        return
    if not isinstance(value, list) or len(value) != 2:
        _fail(where, "se esperaba [w, h] o null")
    for item in value:
        if not _is_int(item) or item < 1:
            _fail(where, "w y h deben ser enteros positivos")


def _index_list(value: Any, count: int, where: str) -> list[int]:
    if not isinstance(value, list):
        _fail(where, "se esperaba una lista de índices")
    out = []
    for position, item in enumerate(value):
        if not _is_int(item):
            _fail(f"{where}[{position}]", "se esperaba un entero")
        if not 0 <= item < count:
            _fail(f"{where}[{position}]", f"índice {item} fuera de rango (0..{count - 1})")
        out.append(item)
    return out


def _validate_at(at: Any, where: str) -> None:
    if not isinstance(at, dict):
        _fail(where, "se esperaba un objeto")
    kind = at.get("kind")
    if kind == "slot":
        _keys(at, SLOT_AT_KEYS, where)
        if not isinstance(at["slot"], str) or not at["slot"]:
            _fail(f"{where}.slot", "se esperaba el nombre literal de la ranura")
    elif kind == "cargo":
        _keys(at, CARGO_AT_KEYS, where)
        for axis in ("col", "row"):
            if not _is_int(at[axis]) or at[axis] < 0:
                _fail(f"{where}.{axis}", "se esperaba un entero ≥ 0")
        if not _is_bool(at["flip"]):
            _fail(f"{where}.flip", "se esperaba un booleano")
    else:
        _fail(where, f"at.kind no permitido: {kind!r}")


def _validate_grid(grid: Any, where: str) -> None:
    if grid is None:
        return
    _keys(grid, GRID_KEYS, where)
    for axis in ("w", "h"):
        if not _is_int(grid[axis]) or grid[axis] < 1:
            _fail(f"{where}.{axis}", "se esperaba un entero positivo")
    _enum(grid["source"], ("catalog", "inferred"), f"{where}.source")


def _validate_health(health: Any, where: str) -> None:
    if health is None:
        return
    _keys(health, HEALTH_KEYS, where)
    value = health["value"]
    if value is not None and (not _is_number(value) or not 0.0 <= float(value) <= 1.0):
        _fail(f"{where}.value", "se esperaba un número entre 0 y 1 o null")
    _enum(health["level"], LEVELS, f"{where}.level")
    if not _is_bool(health["explicit"]):
        _fail(f"{where}.explicit", "se esperaba un booleano")


def _validate_quantity(quantity: Any, where: str) -> None:
    if quantity is None:
        return
    _keys(quantity, QUANTITY_KEYS, where)
    if not _is_number(quantity["value"]):
        _fail(f"{where}.value", "se esperaba un número")
    maximum = quantity["max"]
    if maximum is not None and not _is_int(maximum):
        _fail(f"{where}.max", "se esperaba un entero o null")
    if not _is_bool(quantity["approx"]):
        _fail(f"{where}.approx", "se esperaba un booleano")


def _validate_liquid(liquid: Any, where: str) -> None:
    if liquid is None:
        return
    _keys(liquid, LIQUID_KEYS, where)
    if not _is_int(liquid["code"]) or liquid["code"] < 0:
        _fail(f"{where}.code", "se esperaba un entero ≥ 0")
    _opt_str(liquid["name"], f"{where}.name")


def _validate_node(node: Any, index: int, count: int, ids: set[str]) -> list[int]:
    where = f"nodes[{index}]"
    _keys(node, NODE_KEYS, where)

    identifier = node["id"]
    if not isinstance(identifier, str) or not _HEX_ID.fullmatch(identifier):
        _fail(f"{where}.id", "se esperaba 32 dígitos hex (16 bytes)")
    if identifier in ids:
        _fail(f"{where}.id", f"id duplicado: {identifier}")
    ids.add(identifier)

    if not isinstance(node["class"], str) or not node["class"]:
        _fail(f"{where}.class", "se esperaba el classname")
    _opt_str(node["display_name"], f"{where}.display_name")
    if not _is_bool(node["known"]):
        _fail(f"{where}.known", "se esperaba un booleano")
    _opt_str(node["mod"], f"{where}.mod")

    _validate_at(node["at"], f"{where}.at")
    _size_pair(node["size"], f"{where}.size")
    _size_pair(node["span"], f"{where}.span")
    if node["fits"] is not None and not _is_bool(node["fits"]):
        _fail(f"{where}.fits", "se esperaba un booleano o null")
    _validate_grid(node["grid"], f"{where}.grid")

    slots = node["slots"]
    if slots is not None and (
        not isinstance(slots, list) or not all(isinstance(name, str) for name in slots)
    ):
        _fail(f"{where}.slots", "se esperaba una lista de nombres o null")

    _validate_health(node["health"], f"{where}.health")
    _validate_quantity(node["quantity"], f"{where}.quantity")
    _validate_liquid(node["liquid"], f"{where}.liquid")

    flags = node["flags"]
    if not isinstance(flags, list):
        _fail(f"{where}.flags", "se esperaba una lista")
    for position, flag in enumerate(flags):
        _enum(flag, FLAGS, f"{where}.flags[{position}]")
    if len(set(flags)) != len(flags):
        _fail(f"{where}.flags", "marca repetida")

    return _index_list(node["children"], count, f"{where}.children")


def validate_doc(doc: Any) -> int:
    """Valida el documento §3 y devuelve el número de nodos.

    Esquema cerrado: claves exactas, tipos y enumerados. Lanza `ValueError` con
    el camino del primer problema encontrado.
    """
    _keys(doc, ROOT_KEYS, "raíz")
    if doc["schema"] != SCHEMA or not _is_int(doc["schema"]):
        _fail("schema", f"se esperaba {SCHEMA}")
    if doc["source"] != SOURCE:
        _fail("source", f"se esperaba {SOURCE!r}")
    if not isinstance(doc["steam64"], str) or not doc["steam64"]:
        _fail("steam64", "se esperaba el Steam64 en texto")
    _enum(doc["status"], STATUSES, "status")
    if not isinstance(doc["detail"], str):
        _fail("detail", "se esperaba texto")
    if not isinstance(doc["read_at"], str):
        _fail("read_at", "se esperaba texto")

    saved = _keys(doc["saved"], SAVED_KEYS, "saved")
    _opt_str(saved["saved_at"], "saved.saved_at")
    if saved["precision_s"] is not None and (
        not _is_number(saved["precision_s"]) or saved["precision_s"] < 0
    ):
        _fail("saved.precision_s", "se esperaba un número ≥ 0 o null")
    _opt_str(saved["db_mtime"], "saved.db_mtime")
    if saved["alive"] is not None and not _is_bool(saved["alive"]):
        _fail("saved.alive", "se esperaba un booleano o null")
    if saved["storage_version"] is not None and not _is_int(saved["storage_version"]):
        _fail("saved.storage_version", "se esperaba un entero o null")

    catalog = _keys(doc["catalog"], CATALOG_KEYS, "catalog")
    _enum(catalog["state"], CATALOG_STATES, "catalog.state")
    _opt_str(catalog["fingerprint"], "catalog.fingerprint")
    _enum(catalog["mods_source"], MODS_SOURCES, "catalog.mods_source")
    for key in ("mods", "unreadable", "unknown_classes"):
        value = catalog[key]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            _fail(f"catalog.{key}", "se esperaba una lista de textos")
    classes = catalog["unknown_classes"]
    if classes != sorted(set(classes)):
        _fail("catalog.unknown_classes", "se esperaba una lista ordenada y sin repetidos")

    nodes = doc["nodes"]
    if not isinstance(nodes, list):
        _fail("nodes", "se esperaba una lista")
    count = len(nodes)

    roots = _index_list(doc["roots"], count, "roots")
    ids: set[str] = set()
    children: list[list[int]] = []
    for index, node in enumerate(nodes):
        children.append(_validate_node(node, index, count, ids))

    parents: dict[int, int] = {}
    for root in roots:
        if root in parents:
            _fail("roots", f"el nodo {root} es raíz repetida o tiene padre")
        parents[root] = -1
    for index, kids in enumerate(children):
        for kid in kids:
            if kid in parents:
                _fail(f"nodes[{index}].children", f"el nodo {kid} tiene más de un padre")
            parents[kid] = index
    orphans = [index for index in range(count) if index not in parents]
    if orphans:
        _fail("nodes", f"nodos sin padre ni raíz: {orphans[:5]}")

    # Sin ciclos y sin pasar de 32 niveles: cada nodo sube por sus padres hasta
    # una raíz. Como cada nodo tiene un único padre, un ciclo alarga el camino
    # más allá del número de nodos.
    depth: dict[int, int] = {root: 1 for root in roots}
    for index in range(count):
        path: list[int] = []
        cursor = index
        while cursor not in depth:
            path.append(cursor)
            cursor = parents[cursor]
            if len(path) > count:
                _fail(f"nodes[{index}]", "ciclo en el árbol")
        steps = depth[cursor]
        for node in reversed(path):
            steps += 1
            depth[node] = steps
        if depth[index] > MAX_DEPTH:
            _fail(f"nodes[{index}]", f"profundidad mayor que {MAX_DEPTH}")
    return count


# --------------------------------------------------------------------------- #
# Lectura de players.db
# --------------------------------------------------------------------------- #


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_mtime(path: Path) -> str | None:
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return None
    return dt.datetime.fromtimestamp(stamp, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bounded(text: Any) -> str:
    """`detail` acotado y de una línea."""
    message = " ".join(str(text).split()) or type(text).__name__
    return message[:MAX_DETAIL]


def _busy(error: sqlite3.Error) -> bool:
    text = str(error).lower()
    return "locked" in text or "busy" in text


def read_player(
    db_path: str | Path,
    steam64: str | int,
    *,
    lookup: Callable[[str], dict[str, Any] | None],
    catalog_meta: dict[str, Any] | None = None,
    saved: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Lee una fila de `players.db` y devuelve el documento §3.

    - El UID sale de `identity.steam64_to_uid` y no aparece en el resultado ni en
      `detail`.
    - Conexión `mode=ro` y una sola consulta corta (`SELECT Alive, Data ...
      WHERE UID=?`). Un reintento a los 200 ms ante `busy`/`locked` (PLAN §1).
    - `no_row` si no hay fila, `no_data` si `Data` es NULL y `error` si la base
      no se puede abrir/leer o el blob no decodifica.
    """
    path = Path(db_path)
    saved = dict(saved or {})
    read_at = _now()
    if not saved.get("db_mtime"):
        saved["db_mtime"] = _iso_mtime(path)

    def shell(status: str, detail: str, alive: Any = None) -> dict[str, Any]:
        return _document(
            steam64=steam64,
            status=status,
            detail=_bounded(detail) if status == "error" else detail,
            read_at=read_at,
            saved=saved,
            catalog_meta=catalog_meta,
            alive=alive,
        )

    try:
        uid = steam64_to_uid(steam64)
    except IdentityError as exc:
        return shell("error", f"Steam64 inválido: {exc}")

    try:
        conn = connect_readonly(path)
    except PlayerDbError as exc:
        # Solo el tipo: el mensaje de SQLite puede llevar rutas locales
        # (Neon P2 #5).
        return shell("error", f"players.db ilegible: {type(exc).__name__}")

    # `Data` solo debería ser BLOB. Con `text_factory=bytes` una celda TEXT no
    # tumba la consulta por UTF-8 ni arrastra su contenido a `detail`: llega como
    # bytes y el lector la rechaza como firma desconocida.
    conn.text_factory = bytes

    row = None
    try:
        for attempt in (0, 1):
            try:
                row = conn.execute("SELECT Alive, Data FROM Players WHERE UID = ?", (uid,)).fetchone()
                break
            except sqlite3.Error as exc:
                if attempt == 0 and _busy(exc):
                    time.sleep(RETRY_DELAY_S)
                    continue
                return shell("error", f"consulta fallida: {type(exc).__name__}")
    finally:
        conn.close()

    if row is None:
        return shell("no_row", NO_ROW_DETAIL)

    alive = row["Alive"] if isinstance(row["Alive"], int) and not isinstance(row["Alive"], bool) else None
    if alive is not None and alive not in (0, 1):
        alive = None
    data = row["Data"]
    if data is None:
        return shell("no_data", NO_DATA_DETAIL, alive=alive)
    if not isinstance(data, bytes):
        return shell("error", "Data no es un blob BLOB", alive=alive)
    if len(data) > MAX_BYTES:
        return shell("error", f"Data supera el límite del lector ({MAX_BYTES} bytes)", alive=alive)

    try:
        decoded = decode_blob(data)
    except DecodeError as exc:
        return shell("error", f"blob ilegible: {type(exc).__name__}", alive=alive)
    except (MemoryError, OverflowError, ValueError) as exc:
        return shell("error", f"blob ilegible: {type(exc).__name__}", alive=alive)

    saved["alive"] = alive
    return build_doc(
        decoded,
        lookup,
        steam64=steam64,
        read_at=read_at,
        saved=saved,
        catalog_meta=catalog_meta,
    )
