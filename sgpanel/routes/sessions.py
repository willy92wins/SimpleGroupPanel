"""Sesiones del panel vistas por el dueño (SPEC-V3 §5 y §7).

- `GET /api/sessions` → `audit.view`: historial (por defecto) o las sesiones
  abiertas con `active=1`, filtrables por `steam64`; `limit`/`before` paginan el
  historial (§6).
- `POST /api/sessions/{session_id}/close` → dueño: cierra con el motivo
  `revoked` y deja su `session_end` en la misma transacción
  (`sessions.close` → `audit.writer`).

Son rutas «de otros»: en modo `password` no existen (404 «solo en modo steam»).
El `token_hash` de las filas no sale por la API.
"""

from __future__ import annotations

import time
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .. import audit, sessions
from ..deps import (
    Principal,
    auth_mode,
    get_config,
    require_csrf,
    require_owner,
    require_perm,
)
from .me import public_sessions

router = APIRouter()

STEAM_ONLY = "solo en modo steam"


def require_steam_mode(request: Request) -> None:
    """Estas rutas solo existen en modo `steam` (§2): en `password`, 404."""
    if auth_mode(request) != "steam":
        raise HTTPException(404, STEAM_ONLY)


@router.get("/api/sessions")
async def api_sessions(
    request: Request,
    principal: Principal = Depends(require_perm("audit.view")),
    active: int = Query(0, ge=0, le=1),
    steam64: str | None = None,
    limit: int = Query(50, ge=1),
    before: float | None = None,
):
    """`active=1`: sesiones abiertas; si no, historial (más recientes primero)."""
    require_steam_mode(request)
    db_path = get_config(request).db_path
    if active:
        rows = [
            asdict(info)
            for info in sessions.active(db_path, time.time())
            if steam64 is None or info.steam64 == steam64
        ]
        return JSONResponse({"sessions": rows, "active": True})
    rows = sessions.history(db_path, steam64, limit, before)
    return JSONResponse({"sessions": public_sessions(rows), "active": False})


@router.post("/api/sessions/{session_id}/close")
async def api_close_session(
    session_id: str,
    request: Request,
    principal: Principal = Depends(require_owner),
):
    """Revoca una sesión concreta: cierra con `revoked` y audita el cierre."""
    require_steam_mode(request)
    require_csrf(request)
    db_path = get_config(request).db_path
    closed = sessions.close(
        db_path, session_id, "revoked", time.time(), principal.actor(), audit.writer
    )
    if not closed:
        raise HTTPException(404, "sesión no encontrada o ya cerrada")
    return JSONResponse({"ok": True})

