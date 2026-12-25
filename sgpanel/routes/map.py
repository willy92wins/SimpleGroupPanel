"""Mapa global: datos, PNG y capas de botín (V1.6, SPEC §2).

Política por ruta (SPEC-V3 §7): `map.view` en todas. El mapa propio de la ficha
no pasa por aquí (§8).
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from ..deps import Principal, get_config, get_panel, require_perm
from ..loottiers import LootTiers
from ..sources import groups as groups_source
from ..sources import heartbeat, mapdata

router = APIRouter()


@router.get("/api/map")
def api_map(request: Request, principal: Principal = Depends(require_perm("map.view"))):
    cfg = get_config(request)
    panel = get_panel(request)
    gstate = groups_source.read_server_groups(cfg)
    adm_state = panel.tailer.poll()
    # RCon y, si falla, los conectados de `players.json` (BRIEF §2).
    online_guids = panel.online_guids()
    world = heartbeat.read_heartbeat(cfg.dayz.profile_dir).world
    doc = mapdata.build_map(cfg, gstate, adm_state.latest, online_guids, world=world)
    # El estado local es la foto de este instante: posición en vivo y conexión
    # de cada jugador salen de ahí (misma unión que hace el central).
    state = panel.build_state()
    moment = state.get("now")
    if isinstance(moment, bool) or not isinstance(moment, (int, float)):
        moment = time.time()
    doc["players"] = mapdata.merge_players(
        doc, state, now=float(moment), received_at=float(moment), fresh=True
    )
    doc["loot_tiers"] = cfg.map.loot_tiers.public() if cfg.map.loot_tiers else None
    return JSONResponse(doc)


@router.get("/api/map/image")
def api_map_image(request: Request, principal: Principal = Depends(require_perm("map.view"))):
    cfg = get_config(request)
    target = mapdata.image_target(cfg)
    if target is None:
        raise HTTPException(404, "no hay imagen de mapa configurada")
    path, media_type = target
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise HTTPException(404, f"no se puede leer la imagen del mapa: {exc}") from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=300"},
    )


def loot_tier_image(catalog: LootTiers | None, tier_id: str) -> Response:
    path = catalog.image(tier_id) if catalog else None
    if path is None:
        raise HTTPException(404, "no hay una capa de botín con ese id")
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise HTTPException(404, "no se puede leer la capa de botín") from exc
    return Response(content, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


@router.get("/api/map/loot-tiers/{tier_id}")
def api_map_loot_tier(
    tier_id: str, request: Request, principal: Principal = Depends(require_perm("map.view"))
) -> Response:
    return loot_tier_image(get_config(request).map.loot_tiers, tier_id)
