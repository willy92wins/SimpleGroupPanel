"""Bans y desbans por RCon (V1.6, SPEC)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import actions
from ..deps import (
    action_failed,
    actor,
    form_or_json,
    get_config,
    require_csrf,
    require_session,
)
from ..sources import groups as groups_source

router = APIRouter(dependencies=[Depends(require_session)])


@router.get("/api/bans")
async def api_bans(request: Request):
    cfg = get_config(request)
    gstate = groups_source.read_groups(cfg.dayz.profile_dir)
    try:
        result = actions.list_bans(cfg, gstate)
    except actions.ActionError as exc:
        return action_failed(exc)
    return JSONResponse({"ok": True, **result})


@router.post("/api/players/{steam64}/ban")
async def api_ban(steam64: str, request: Request):
    cfg = get_config(request)
    session = await require_session(request)
    require_csrf(request)
    body = await form_or_json(request)
    gstate = groups_source.read_groups(cfg.dayz.profile_dir)
    try:
        result = actions.ban_player(
            cfg, gstate, steam64, body.get("minutes"), body.get("reason"), actor(request, session)
        )
    except actions.ActionError as exc:
        return action_failed(exc)
    return JSONResponse({"ok": True, **result})


@router.post("/api/bans/guid/{guid}/remove")
async def api_unban(guid: str, request: Request):
    cfg = get_config(request)
    session = await require_session(request)
    require_csrf(request)
    try:
        result = actions.unban_guid(cfg, guid, actor(request, session))
    except actions.ActionError as exc:
        return action_failed(exc)
    return JSONResponse({"ok": True, **result})
