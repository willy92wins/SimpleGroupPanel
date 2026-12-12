"""Foto de inventario que el mod deja al desconectarse (SPEC-V3 §8, §13).

El mod escribe `<profile_dir>/SimpleGroup/admin/snapshots/<steam64>.json` con el
mismo `m_Data` de `inventory_snapshot` (SPEC-V2 §1.5). El panel solo lee: este
módulo no crea, no escribe y no borra nada dentro del perfil del servidor.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .. import inventory
from . import adminqueue

log = logging.getLogger(__name__)

#: Clave que `read_saved` añade al documento: objetos validados de la foto.
COUNT_KEY = "_count"


def _photo_path(
    profile_dir: Path | str | None,
    steam64: str,
    base: Path | str | None = None,
) -> Path | None:
    """Ruta de la foto, con el mismo criterio de layout que `adminqueue.admin_dir`.

    `base` permite leer la carpeta de otro mod del mismo perfil (StorageLogger).
    La ruta se resuelve y se confina en la carpeta del mod: ni `snapshots/` ni
    el fichero pueden ser un enlace o junction que salga de ella (P1 #7).
    """
    try:
        folder = adminqueue.base_dir(profile_dir, base)
    except adminqueue.AdminQueueError as exc:
        log.warning("foto de %s no leída: %s", steam64, exc)
        return None
    target = adminqueue.confined_path(folder, "snapshots", f"{steam64}.json")
    if target is None:
        log.warning(
            "foto de %s no leída: no hay carpeta de fotos o sale de la carpeta del mod", steam64
        )
        return None
    return target


def read_saved(
    profile_dir: Path | str | None,
    steam64: str,
    max_bytes: int = 262144,
    *,
    base: Path | str | None = None,
) -> dict | None:
    """Lee y valida la foto guardada del jugador (SPEC-V3 §13).

    Devuelve el documento de la foto con `"_count"` (objetos validados) o
    `None` con un `logging.warning` si algo no cuadra: Steam64 mal formado,
    carpeta o fichero ausente, fichero mayor de `max_bytes`, JSON a medio
    escribir o inválido, foto que no pasa `inventory.validate_snapshot`, foto
    de otro jugador o ruta que sale de la carpeta del mod por un enlace.
    Nunca lanza. `base` lee la carpeta `admin/` de otro mod.
    """
    # El Steam64 va en el nombre del fichero: sin validarlo habría traversal.
    if not isinstance(steam64, str) or not adminqueue.PLAYER_UID_PATTERN.match(steam64):
        log.warning("foto no leída: Steam64 inválido %r", steam64)
        return None

    path = _photo_path(profile_dir, steam64, base)
    if path is None:
        return None

    try:
        # Tamaño antes de leer (y de nuevo tras leer, por si creció entre medias).
        if path.stat().st_size > max_bytes:
            log.warning("foto de %s no leída: más de %d bytes", steam64, max_bytes)
            return None
        with path.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError as exc:
        log.warning("foto de %s no leída: %s", steam64, exc)
        return None

    if len(raw) > max_bytes:
        log.warning("foto de %s no leída: más de %d bytes", steam64, max_bytes)
        return None
    if not raw:
        log.warning("foto de %s no leída: fichero vacío (¿a medio escribir?)", steam64)
        return None

    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        # json.JSONDecodeError es ValueError; RecursionError, un JSON muy anidado.
        log.warning("foto de %s no leída: JSON inválido o a medio escribir: %s", steam64, exc)
        return None

    try:
        count = inventory.validate_snapshot(data)
    except inventory.SnapshotDataError as exc:
        log.warning("foto de %s no leída: %s", steam64, exc)
        return None

    player = data.get("player") if isinstance(data, dict) else None
    reported = player.get("steam64") if isinstance(player, dict) else None
    if reported != steam64:
        log.warning("foto de %s no leída: la foto es de %r", steam64, reported)
        return None

    data[COUNT_KEY] = count
    return data
