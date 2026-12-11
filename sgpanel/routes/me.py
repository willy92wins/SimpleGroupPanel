"""Identidad de la sesión: `GET /api/me` y `GET /api/me/sessions` (SPEC-V3 §7).

Política `self` en las dos: el objetivo sale de la sesión, nunca de la query.

`GET /api/me` devuelve el JSON de §7 más los nombres de persona del BRIEF H1 y
la foto del BRIEF H3:

    {"steam64", "name", "dayz_name", "steam_name", "avatar_url", "owner": bool,
     "perms": [..], "session": {"session_id", "created_at", "idle_minutes", "absolute_hours"}}

`name` es el de DayZ y, si no hay, el de Steam; `dayz_name`, `steam_name` y
`avatar_url` van siempre (``""`` si no hay). Es la única diferencia con §7,
pedida por el dueño.

En modo `password` el principal es el de la V2 (deps.current_principal): `steam64`
vacío, `owner` true y el catálogo entero de permisos. La sesión también es la de
la V2, que solo vence en absoluto por `[auth] session_hours`: `created_at` sale de
`expires_at - session_hours` y `idle_minutes` se informa como 0 (no hay
inactividad que mostrar). En modo `steam` la sesión es la fila de
`user_sessions` que el principal ya validó.

`GET /api/me/sessions` es `sessions.history` filtrado por el Steam64 del
principal. El `token_hash` de las filas no se devuelve: es el hash del token de
la cookie y no tiene por qué salir de la base.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from .. import audit, names, perms, sessions, users
from ..deps import Principal, current_principal, get_config, require_session

router = APIRouter()

#: Columnas de `user_sessions` que no salen por la API (hash del token de cookie).
HIDDEN_SESSION_COLUMNS = frozenset({"token_hash"})


def public_sessions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filas de `sessions.history` sin el hash del token."""
    return [
        {key: value for key, value in row.items() if key not in HIDDEN_SESSION_COLUMNS}
        for row in rows
    ]


def _stored_identity(db_path, principal: Principal) -> tuple[str, str]:
    """``(nombre de Steam, foto)`` del principal; de `users` si no vienen en él.

    El `Principal` trae el nombre de la cookie validada (`users.name`) pero no la
    foto; las dos se leen de una vez para no inventar lo que no está guardado.
    """
    if not principal.steam64:
        return (principal.name, "")
    try:
        record = users.get(db_path, principal.steam64)
    except sqlite3.OperationalError:  # `users` la crea el login; sin tabla no hay nada
        return (principal.name, "")
    if record is None:
        return (principal.name, "")
    return (principal.name or str(record["name"] or ""), str(record["avatar_url"] or ""))


def identity_names(
    request: Request, steam64: str, steam_name: str, avatar_url: str = ""
) -> dict[str, str]:
    """`name` (DayZ, si no Steam), `dayz_name`, `steam_name` y `avatar_url` (BRIEF H1 §4, H3)."""
    dayz_by_steam = names.dayz_names_of(request.app.state)
    return names.resolve(dayz_by_steam.get(steam64), steam_name, avatar_url)


def _steam_session_created_at(db_path, session_id: str) -> float | None:
    """`created_at` de una sesión de `user_sessions` (None si no hay fila ni tabla)."""
    if not session_id:
        return None
    try:
        conn = audit.connect(db_path)
        try:
            row = conn.execute(
                "SELECT created_at FROM user_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.OperationalError:
        return None
    return None if row is None else float(row["created_at"])


async def _session_block(request: Request, principal: Principal) -> dict[str, Any]:
    """Bloque `session` de `/api/me` (las cuatro claves de §7, siempre)."""
    cfg = get_config(request)
    if principal.kind == "password":
        # V2: la sesión se creó `session_hours` antes de su `expires_at`.
        session = await require_session(request)
        created_at = float(session.expires_at) - float(cfg.auth.session_hours) * 3600.0
        return {
            "session_id": principal.session_id,
            "created_at": created_at,
            "idle_minutes": 0,
            "absolute_hours": int(cfg.auth.session_hours),
        }
    return {
        "session_id": principal.session_id,
        "created_at": _steam_session_created_at(cfg.db_path, principal.session_id),
        "idle_minutes": int(cfg.auth.idle_minutes),
        "absolute_hours": int(cfg.auth.absolute_hours),
    }


@router.get("/api/me")
async def api_me(request: Request, principal: Principal = Depends(current_principal)):
    cfg = get_config(request)
    steam_name, avatar_url = _stored_identity(cfg.db_path, principal)
    return JSONResponse(
        {
            "steam64": principal.steam64,
            **identity_names(request, principal.steam64, steam_name, avatar_url),
            "owner": principal.owner,
            "perms": sorted(perms.effective(principal.perms, principal.owner)),
            "session": await _session_block(request, principal),
        }
    )


@router.get("/api/me/sessions")
async def api_my_sessions(
    request: Request,
    principal: Principal = Depends(current_principal),
    limit: int = Query(50, ge=1),
    before: float | None = None,
):
    db_path = get_config(request).db_path
    rows = sessions.history(db_path, principal.steam64, limit, before)
    return JSONResponse({"sessions": public_sessions(rows)})
