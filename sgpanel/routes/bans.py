"""Bans y desbans por RCon (V1.6, SPEC).

Política por ruta (SPEC-V3 §7): `players.ban` en las tres.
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
    require_csrf,
    require_perm,
)
from ..sources import groups as groups_source
from ..turns import ActionRoute
from .orders import actor_text

router = APIRouter(route_class=ActionRoute)


@router.get("/api/bans")
def api_bans(request: Request, principal: Principal = Depends(require_perm("players.ban"))):
    cfg = get_config(request)
    gstate = groups_source.read_server_groups(cfg)
    try:
        result = actions.list_bans(cfg, gstate)
    except actions.ActionError as exc:
        return action_failed(exc)
    return JSONResponse({"ok": True, **result})


@router.post("/api/players/{steam64}/ban")
def api_ban(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.ban")),
):
    cfg = get_config(request)
    require_csrf(request)
    body = form_or_json(request)
    gstate = groups_source.read_server_groups(cfg)
    try:
        result = actions.ban_player(
            cfg, gstate, steam64, body.get("minutes"), body.get("reason"), actor_text(principal)
        )
    except actions.ActionError as exc:
        return action_failed(exc)
    return JSONResponse({"ok": True, **result})


@router.post("/api/bans/guid/{guid}/remove")
def api_unban(
    guid: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.ban")),
):
    cfg = get_config(request)
    require_csrf(request)
    try:
        result = actions.unban_guid(cfg, guid, actor_text(principal))
    except actions.ActionError as exc:
        return action_failed(exc)
    return JSONResponse({"ok": True, **result})
