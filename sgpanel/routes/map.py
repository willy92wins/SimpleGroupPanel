"""Mapa global: datos y PNG (V1.6, SPEC §2).

Política por ruta (SPEC-V3 §7): `map.view` en las dos. El mapa propio de la ficha
no pasa por aquí (§8).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from ..deps import Principal, get_config, get_panel, require_perm
from ..sources import groups as groups_source
from ..sources import mapdata

router = APIRouter()


@router.get("/api/map")
async def api_map(request: Request, principal: Principal = Depends(require_perm("map.view"))):
    cfg = get_config(request)
    panel = get_panel(request)
    gstate = groups_source.read_groups(cfg.dayz.profile_dir)
    adm_state = panel.tailer.poll()
    rcon_players, rcon_error = panel.rcon_snapshot()
    online_guids = None if rcon_error else {player.guid.lower() for player in rcon_players}
    return JSONResponse(mapdata.build_map(cfg, gstate, adm_state.latest, online_guids))


@router.get("/api/map/image")
async def api_map_image(request: Request, principal: Principal = Depends(require_perm("map.view"))):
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
