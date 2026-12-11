"""Datos de `/api/map` (SPEC V1.6 §2): banderas de grupos y jugadores del `.ADM`.

Transformación de ejes (la spec es explícita):

- `groups.json` `m_FlagPosition = [x, altura, z]` -> aquí `x, z`.
- `.ADM` `pos=<x, z, altura>` -> aquí `x, z` (la altura es el tercer valor).

`online` es `None` cuando no se puede saber (RCon caído o Steam64 desconocido);
el mapa nunca falla por RCon: como mucho pierde la columna `online`.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any

from .. import identity
from ..config import Config
from ..sources.adm import AdmEvent, to_epoch, zone_for
from ..sources.groups import Group, GroupsState

# Extensiones de imagen admitidas -> Content-Type de `/api/map/image`.
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def image_target(cfg: Config) -> tuple[Path, str] | None:
    """(ruta, content-type) de la imagen configurada, o None si no se puede servir."""
    raw = cfg.map.image
    if raw is None:
        return None
    path = Path(raw)
    media_type = IMAGE_TYPES.get(path.suffix.lower())
    if media_type is None or not path.is_file():
        return None
    return path, media_type


def _coordinate(value: Any, world_size: float) -> float | None:
    """Coordenada dentro de `[0, world_size]` o None (NaN/inf también se descartan)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0 or number > world_size:
        return None
    return number


def _guid_for(steam: str) -> str | None:
    try:
        return identity.steam64_to_guid(steam)
    except identity.IdentityError:
        return None


def _known_members(groups: list[Group]) -> dict[str, tuple[str, Group, Any]]:
    """UID DayZ -> (Steam64, grupo, miembro). La primera aparición gana."""
    known: dict[str, tuple[str, Group, Any]] = {}
    for group in groups:
        for member in group.members:
            try:
                uid = identity.steam64_to_uid(member.uid)
            except identity.IdentityError:
                continue
            known.setdefault(uid, (member.uid, group, member))
    return known


def build_map(
    cfg: Config,
    groups_state: GroupsState,
    latest: dict[str, AdmEvent],
    online_guids: set[str] | None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """JSON de `/api/map`.

    `online_guids` = GUIDs BattlEye online (minúsculas); `None` significa que no
    se pudo preguntar a RCon y todo lo que dependa de ello queda en `null`.
    """
    stamp = time.time() if now is None else now
    world_size = int(cfg.map.world_size)
    # La hora de `AdmEvent.at` es hora de pared del `.ADM` (local del servidor):
    # se convierte con la zona configurada, igual que el resto del panel
    # (`sources/adm.py:to_epoch`). Antes se hacía `at.timestamp()` (zona de la
    # máquina) y `age_seconds` salía con el desfase del huso.
    zone = zone_for(cfg)
    groups = groups_state.groups if groups_state.readable else []
    online = {guid.lower() for guid in online_guids} if online_guids is not None else None

    flags: list[dict[str, Any]] = []
    for group in groups:
        position = group.flag_position
        if not position or len(position) < 3:
            continue
        x = _coordinate(position[0], world_size)
        z = _coordinate(position[2], world_size)  # [x, altura, z]
        if x is None or z is None:
            continue
        if online is None:
            online_members: int | None = None
        else:
            online_members = 0
            for member in group.members:
                guid = _guid_for(member.uid)
                if guid is not None and guid in online:
                    online_members += 1
        flags.append(
            {
                "group_id": group.id,
                "name": group.name,
                "tier": group.tier,
                "x": x,
                "z": z,
                "members": len(group.members),
                "online_members": online_members,
            }
        )

    known = _known_members(groups)
    players: list[dict[str, Any]] = []
    for uid, event in latest.items():
        position = event.position
        if not position or len(position) < 2:
            continue
        x = _coordinate(position[0], world_size)
        z = _coordinate(position[1], world_size)  # <x, z, altura>
        if x is None or z is None:
            continue
        steam, group, member = known.get(uid, (None, None, None))
        if online is None or steam is None:
            is_online: bool | None = None
        else:
            guid = _guid_for(steam)
            is_online = guid in online if guid is not None else None
        players.append(
            {
                "uid": uid,
                "steam64": steam,
                "name": event.name or (member.name if member is not None else ""),
                "x": x,
                "z": z,
                "event": event.kind,
                "age_seconds": round(max(0.0, stamp - to_epoch(event.at, zone)), 1),
                "online": is_online,
                "group_id": group.id if group is not None else None,
            }
        )
    players.sort(key=lambda item: ((item["name"] or "").lower(), item["uid"]))

    return {
        "ok": True,
        "world_size": world_size,
        "has_image": image_target(cfg) is not None,
        "flags": flags,
        "players": players,
    }
