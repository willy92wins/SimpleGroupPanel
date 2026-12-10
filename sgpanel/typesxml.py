"""Lista de clases de inventario desde los `types.xml` de la misión (§8, decisión 3).

El panel no conoce `CfgVehicles`: saca los nombres del `types.xml` que el dueño
configure en `[dayz] types_xml` (ruta a un fichero o glob). Sirve solo para el
buscador de «añadir pieza»; la validez final de una clase la decide el mod
(`bad_class`).

- Sin `types_xml` configurado: `{"available": false, "classes": []}`.
- Parseo tolerante con `xml.etree`: un fichero corrupto (o con DOCTYPE, para no
  expandir entidades) se salta y se cuenta en `skipped`; el resto se lee.
- Caché por `(mtime, tamaño)` de cada fichero: el endpoint es barato.
"""

from __future__ import annotations

import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .config import Config

# Tope de lectura por fichero: un types.xml real ronda 1-8 MB.
MAX_FILE_BYTES = 32 * 1024 * 1024
# Límite de la respuesta (§2): el buscador filtra en cliente lo que ya tiene.
DEFAULT_LIMIT = 50

# path -> (mtime_ns, tamaño, nombres | None si el fichero no parsea)
_CACHE: dict[str, tuple[int, int, tuple[str, ...] | None]] = {}
_LOCK = threading.Lock()


def configured_path(cfg: Config) -> Path | None:
    value = getattr(cfg.dayz, "types_xml", None)
    return Path(value) if value is not None else None


def _files(cfg: Config) -> list[Path]:
    target = configured_path(cfg)
    if target is None:
        return []
    if any(ch in str(target) for ch in "*?["):
        try:
            return sorted(item for item in target.parent.glob(target.name) if item.is_file())
        except OSError:
            return []
    return [target] if target.is_file() else []


def _parse(path: Path) -> tuple[str, ...] | None:
    """Nombres de `<type name="...">` del fichero; None si no parsea."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if not raw or len(raw) > MAX_FILE_BYTES:
        return None
    # ElementTree expandiría entidades internas de un DTD: no se aceptan.
    if b"<!DOCTYPE" in raw[:1024] or b"<!ENTITY" in raw:
        return None
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, ValueError):
        return None
    names: list[str] = []
    for element in root.iter("type"):
        name = element.get("name")
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return tuple(names)


def _names(path: Path) -> tuple[str, ...] | None:
    """Nombres cacheados por (mtime_ns, tamaño)."""
    try:
        stat = path.stat()
    except OSError:
        return None
    key = str(path)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2]
    names = _parse(path)
    with _LOCK:
        _CACHE[key] = (stat.st_mtime_ns, stat.st_size, names)
    return names


def clear_cache() -> None:
    """Vacía la caché (tests)."""
    with _LOCK:
        _CACHE.clear()


def list_classes(cfg: Config, query: str = "", limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Hasta `limit` clases que contengan `query` (sin distinguir mayúsculas)."""
    if configured_path(cfg) is None:
        return {"available": False, "classes": [], "total": 0, "skipped": 0, "files": 0}

    files = _files(cfg)
    seen: dict[str, str] = {}
    skipped = 0
    for path in files:
        names = _names(path)
        if names is None:
            skipped += 1
            continue
        for name in names:
            seen.setdefault(name.casefold(), name)

    needle = (query or "").strip().casefold()
    matches = sorted(
        (name for key, name in seen.items() if not needle or needle in key),
        key=str.casefold,
    )
    limit = max(0, min(int(limit), 500))
    return {
        "available": True,
        "classes": matches[:limit],
        "total": len(matches),
        "skipped": skipped,
        "files": len(files),
    }
