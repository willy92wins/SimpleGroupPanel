"""Ruta del historial de los grupos del mod (modo central).

`GET /api/servers/{server_id}/group-history`, permiso `players.view`. Los
parámetros se leen a mano para responder 400 con `{"ok": false, "error": ...}`
en vez del 422 de FastAPI.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ..config import STEAM64_RE
from ..deps import Principal, require_perm
from .history import DEFAULT_LIMIT, MAX_GROUP_ID_CHARS, MAX_LIMIT
from .routes import _server_or_404
from .store import decode_before

router = APIRouter()

PATH = "/api/servers/{server_id}/group-history"


def _bad(message: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=400)


@router.get(PATH)
def api_server_group_history(
    server_id: str,
    request: Request,
    principal: Principal = Depends(require_perm("players.view")),
) -> JSONResponse:
    """Historial de los grupos de ese servidor, del evento más nuevo al más viejo."""
    server = _server_or_404(request, server_id)
    params = request.query_params

    group_id = params.get("group_id")
    if group_id is not None and len(group_id) > MAX_GROUP_ID_CHARS:
        return _bad(f"group_id no puede superar {MAX_GROUP_ID_CHARS} caracteres")

    steam64 = params.get("steam64")
    if steam64 is not None and not STEAM64_RE.fullmatch(steam64):
        return _bad("steam64 inválido")

    before = params.get("before")
    if before is not None:
        try:
            decode_before(before)
        except ValueError:
            return _bad("before no es un cursor válido")

    limit_raw = params.get("limit")
    limit = DEFAULT_LIMIT
    if limit_raw is not None:
        try:
            limit = int(limit_raw)
        except ValueError:
            return _bad("limit debe ser un entero >= 1")
        if limit < 1:
            return _bad("limit debe ser un entero >= 1")
        if limit > MAX_LIMIT:
            limit = MAX_LIMIT

    history: Any = request.app.state.central.history
    return JSONResponse(
        history.group_events(
            server.id,
            group_id=group_id or None,
            steam64=steam64,
            before=before,
            limit=limit,
        )
    )
