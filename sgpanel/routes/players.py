"""Acciones sobre jugadores: kick y reset de personaje (V1).

Política por ruta (SPEC-V3 §7): `players.kick` y `players.reset`.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import actions
from ..deps import (
    Principal,
    action_failed,
    form_or_json,
    get_config,
    get_panel,
    require_csrf,
    require_perm,
)
from ..sources import groups as groups_source
from .orders import actor_text

router = APIRouter()


@router.post("/api/players/{steam64}/kick")
async def api_kick(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.kick")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = await form_or_json(request)
    gstate = groups_source.read_groups(cfg.dayz.profile_dir)
    try:
        result = actions.kick_player(cfg, gstate, steam64, body.get("reason"), actor_text(principal))
    except actions.ActionError as exc:
        return action_failed(exc)
    return JSONResponse({"ok": True, **result})


@router.post("/api/players/{steam64}/reset")
async def api_reset(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.reset")),
):
    cfg = get_config(request)
    panel = get_panel(request)
    require_csrf(request)
    body = await form_or_json(request)
    gstate = groups_source.read_groups(cfg.dayz.profile_dir)
    who = actor_text(principal)
    confirm = body.get("confirm") is True or str(body.get("confirm", "")).lower() in ("true", "1", "on", "yes")
    adm_latest = panel.tailer.poll().latest
    try:
        result = actions.reset_character(cfg, gstate, steam64, who, confirm, adm_latest=adm_latest)
    except actions.ActionError as exc:
        return action_failed(exc)
    return JSONResponse({"ok": True, **result})
