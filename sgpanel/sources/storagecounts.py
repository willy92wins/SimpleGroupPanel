"""Recuento de almacenes de SimpleGroup (`admin/storage_counts.json`, SPEC-F2).

SimpleGroup escribe el recuento por grupo de lo desplegado en su territorio y de
sus vehículos protegidos. El mod solo conoce classnames; el panel los agrupa en
categorías con la tabla `[storage.categories]` de `panel.toml` (patrones con
`*`, primera coincidencia gana, lo que no casa va a «Otros»).

Solo lectura, tolerante: fichero ausente, JSON a medio escribir o versión no
soportada se devuelven como estado, nunca como excepción hacia la ruta.
"""

from __future__ import annotations

import fnmatch
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from . import groups as groups_source

FILE_VERSION = 1
SCOPE = "furniture_limit"
OTHERS = "Otros"

#: Tabla por defecto si `panel.toml` no trae `[storage.categories]`.
DEFAULT_CATEGORIES: dict[str, tuple[str, ...]] = {
    "Bidones": ("Barrel_*",),
    "Cajas": ("WoodenCrate", "*Crate*"),
    "Cofres": ("SeaChest", "*Chest*"),
}


@dataclass
class GroupStorage:
    """Un grupo de `storage_counts.json`, ya normalizado."""

    group: str
    scanned_at: str = ""
    deployed_total: int = 0
    garden_total: int = 0
    deployed_by_type: dict[str, int] = field(default_factory=dict)
    garden_by_type: dict[str, int] = field(default_factory=dict)
    vehicles_total: int = 0
    vehicles_by_type: dict[str, int] = field(default_factory=dict)
    vehicles_unbound: int = 0
    #: Nombre del grupo en `groups.json`; vacío si el panel no lo conoce.
    group_name: str = ""
    known: bool = False


@dataclass
class StorageCountsState:
    status: str  # ok | missing | unreadable
    groups: dict[str, GroupStorage] = field(default_factory=dict)
    written_at: str = ""
    scan_interval_s: int | None = None
    scope: str = ""
    source: str = ""
    error: str = ""

    @property
    def readable(self) -> bool:
        return self.status == "ok"


def storage_counts_path(profile_dir: str | Path | None) -> Path | None:
    """`$profile:SimpleGroup/admin/storage_counts.json` (o el despliegue plano)."""
    if profile_dir is None or str(profile_dir).strip() == "":
        return None
    base = Path(profile_dir)
    nested = base / "SimpleGroup" / "admin" / "storage_counts.json"
    if nested.exists():
        return nested
    flat = base / "admin" / "storage_counts.json"
    if flat.exists():
        return flat
    # Sin fichero todavía: se informa de la ruta real del mod.
    return nested


def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _counts(value: Any) -> dict[str, int]:
    """Diccionario classname → cantidad; claves desconocidas o basura se ignoran."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, int] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key or isinstance(raw, bool):
            continue
        try:
            count = int(raw)
        except (TypeError, ValueError):
            continue
        if count < 0:
            continue
        out[key] = count
    return out


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _build_group(raw: Any) -> GroupStorage | None:
    if not isinstance(raw, dict):
        return None
    group_id = raw.get("group")
    if not isinstance(group_id, str) or not group_id:
        return None
    return GroupStorage(
        group=group_id,
        scanned_at=_text(raw.get("scanned_at")),
        deployed_total=_int(raw.get("deployed_total")),
        garden_total=_int(raw.get("garden_total")),
        deployed_by_type=_counts(raw.get("deployed_by_type")),
        garden_by_type=_counts(raw.get("garden_by_type")),
        vehicles_total=_int(raw.get("vehicles_total")),
        vehicles_by_type=_counts(raw.get("vehicles_by_type")),
        vehicles_unbound=_int(raw.get("vehicles_unbound")),
    )


def parse_storage_counts(doc: Any) -> tuple[dict[str, GroupStorage], dict[str, Any]]:
    """Valida el documento y devuelve `(grupos, metadatos)`. Lanza ValueError."""
    if not isinstance(doc, dict):
        raise ValueError("la raíz no es un objeto JSON")
    version = doc.get("v")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError(f"v ausente o no entero: {version!r}")
    if version != FILE_VERSION:
        raise ValueError(f"versión no soportada: {version!r} (se espera {FILE_VERSION})")
    scope = doc.get("scope")
    if scope != SCOPE:
        raise ValueError(f"scope no soportado: {scope!r} (se espera {SCOPE!r})")

    groups_raw = doc.get("groups")
    if not isinstance(groups_raw, list):
        raise ValueError("groups no es una lista")

    groups: dict[str, GroupStorage] = {}
    for raw in groups_raw:
        parsed = _build_group(raw)
        if parsed is not None:
            groups.setdefault(parsed.group, parsed)

    scan_interval = doc.get("scan_interval_s")
    meta = {
        "written_at": _text(doc.get("written_at")),
        "scan_interval_s": _int(scan_interval) if scan_interval is not None else None,
        "scope": scope,
    }
    return groups, meta


def _known_group_names(profile_dir: str | Path | None) -> dict[str, str]:
    state = groups_source.read_groups(profile_dir)
    return {group.id: group.name for group in state.groups}


def read_storage_counts(
    profile_dir: str | Path | None,
    *,
    known_groups: Mapping[str, str] | None = None,
) -> StorageCountsState:
    """Lee el fichero. `known_groups` (id → nombre) evita releer `groups.json`."""
    path = storage_counts_path(profile_dir)
    if path is None:
        return StorageCountsState(
            status="missing", error="dayz.profile_dir no configurado"
        )
    if not path.exists():
        return StorageCountsState(status="missing", source=str(path), error=f"no existe {path}")

    # Escritura atómica por parte del mod, pero se reintenta igual que vehicles.py.
    last_error = ""
    for attempt in range(3):
        try:
            raw = path.read_bytes()
            doc = json.loads(raw.decode("utf-8-sig"))
            groups, meta = parse_storage_counts(doc)
        except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
            last_error = str(exc)
            if attempt < 2:
                time.sleep(0.05)
            continue

        names = dict(known_groups) if known_groups is not None else _known_group_names(profile_dir)
        for group_id, storage in groups.items():
            if group_id in names:
                storage.group_name = names[group_id]
                storage.known = True
        return StorageCountsState(
            status="ok",
            groups=groups,
            written_at=meta["written_at"],
            scan_interval_s=meta["scan_interval_s"],
            scope=meta["scope"],
            source=str(path),
        )

    return StorageCountsState(status="unreadable", source=str(path), error=last_error)


def match_category(classname: str, categories: Mapping[str, tuple[str, ...]] | None) -> str:
    """Primera categoría cuyo patrón casa; si ninguna, «Otros»."""
    for name, patterns in (categories or DEFAULT_CATEGORIES).items():
        for pattern in patterns:
            if fnmatch.fnmatchcase(classname, pattern):
                return name
    return OTHERS


def categorize(
    by_type: Mapping[str, int], categories: Mapping[str, tuple[str, ...]] | None = None
) -> dict[str, int]:
    """Recuento por categoría; todas las categorías configuradas y «Otros»."""
    table = categories or DEFAULT_CATEGORIES
    out: dict[str, int] = {name: 0 for name in table}
    out[OTHERS] = 0
    # Setup costs outweigh the saving for small snapshots. Keep the existing
    # traversal for custom tables, and never cache caller-owned patterns.
    if table is not DEFAULT_CATEGORIES or len(by_type) < 16:
        for classname, count in by_type.items():
            out[match_category(classname, table)] += count
        return out

    pairs = [(pattern, name) for name, patterns in table.items() for pattern in patterns]
    match = fnmatch.fnmatchcase
    for classname, count in by_type.items():
        for pattern, name in pairs:
            if match(classname, pattern):
                out[name] += count
                break
        else:
            out[OTHERS] += count
    return out


def group_json(
    storage: GroupStorage | None,
    categories: Mapping[str, tuple[str, ...]] | None = None,
) -> dict[str, Any] | None:
    """Campo `storage` de un grupo de `/api/state`; None si no hay dato."""
    if storage is None:
        return None
    return {
        "scanned_at": storage.scanned_at,
        "deployed_total": storage.deployed_total,
        "garden_total": storage.garden_total,
        "by_category": categorize(storage.deployed_by_type, categories),
        "by_type": dict(storage.deployed_by_type),
        "vehicles_total": storage.vehicles_total,
        "vehicles_by_type": dict(storage.vehicles_by_type),
        "vehicles_unbound": storage.vehicles_unbound,
    }


def meta_json(state: StorageCountsState) -> dict[str, Any]:
    """Raíz `storage_meta` de `/api/state`."""
    return {
        "written_at": state.written_at,
        "scan_interval_s": state.scan_interval_s,
        "scope": state.scope,
        "available": state.readable,
    }
