"""Identidad de la sesión: `GET /api/me` y `GET /api/me/sessions` (SPEC-V3 §7) y
las cuentas alternativas de juego de la propia cuenta (BRIEF H5 §2).

Política `self` en las dos de §7: el objetivo sale de la sesión, nunca de la query.

`GET /api/me` devuelve el JSON de §7 más los nombres de persona del BRIEF H1, la
foto del BRIEF H3 y las alternativas del BRIEF H5:

    {"steam64", "name", "dayz_name", "steam_name", "avatar_url", "owner": bool,
     "perms": [..], "alts": ["7656119…", …],
     "session": {"session_id", "created_at", "idle_minutes", "absolute_hours"}}

`name` es el de DayZ y, si no, el de Steam; `dayz_name`, `steam_name` y
`avatar_url` van siempre (``""`` si no hay). Es la única diferencia con §7,
pedida por el dueño. `alts` son las cuentas de juego que esa cuenta del panel
declaró como suyas (las inversas se ven en la lista de la otra cuenta).

En modo central la respuesta lleva además ``"cftools": true|false``: si el
atajo al perfil de CFTools está activado en ``[central.cftools]`` **y** tiene
sus dos variables de entorno (BRIEF v2.1 §2), para que la interfaz sepa si
enseña el botón. En 1.x la clave no viaja: el contrato de §7 no cambia.

En modo `password` el principal es el de la V2 (deps.current_principal): `steam64`
vacío, `owner` true y el catálogo entero de permisos. La sesión también es la de
la V2, que solo vence en absoluto por `[auth] session_hours`: `created_at` sale de
`expires_at - session_hours` y `idle_minutes` se informa como 0 (no hay
inactividad que mostrar). En modo `steam` la sesión es la fila de
`user_sessions` que el principal ya validó.

`GET /api/me/sessions` es `sessions.history` filtrado por el Steam64 del
principal. El `token_hash` de las filas no se devuelve: es el hash del token de
la cookie y no tiene por qué salir de la base.

Alternativas propias: `GET`/`POST /api/me/alts` y `DELETE /api/me/alts/{alt}`
(BRIEF H5 §2), cualquier sesión Steam válida con CSRF en las escrituras. La
regla de «quién toca a quién» no aplica aquí: cada cuenta declara las suyas, y
la única restricción de datos (Steam64 válido, no la propia, y una alternativa
solo declarada por una cuenta) vive en `users.add_alt`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .. import audit, names, perms, sessions, users
from ..deps import (
    Principal,
    auth_mode,
    current_principal,
    form_or_json,
    get_config,
    now as request_now,
    require_csrf,
    require_session,
)
from ..turns import ActionRoute
from .access import alt_taken_detail, in_tx_self, require_steam_mode

router = APIRouter(route_class=ActionRoute)

#: Columnas de `user_sessions` que no salen por la API (hash del token de cookie).
HIDDEN_SESSION_COLUMNS = frozenset({"token_hash"})


def public_sessions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filas de `sessions.history` sin el hash del token."""
    return [
        {key: value for key, value in row.items() if key not in HIDDEN_SESSION_COLUMNS}
        for row in rows
    ]


def _stored_identity(db_path, principal: Principal) -> tuple[str, str]:
    """Nombre de la sesión y foto de `users`, con el perfil de Steam de respaldo."""
    if not principal.steam64:
        return (principal.name, "")
    try:
        record = users.get(db_path, principal.steam64) or {}
    except sqlite3.OperationalError:  # `users` la crea el login
        record = {}
    name = principal.name or record.get("name") or ""
    avatar = record.get("avatar_url") or ""
    if not avatar:
        profile = users.steam_profile(db_path, principal.steam64) or {}
        avatar = profile.get("avatar_url") or ""
        name = name or profile.get("name") or ""
    return (name, avatar)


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


def _cftools_enabled(request: Request) -> bool | None:
    """`true`/`false` en modo central; `None` en 1.x (la clave no viaja).

    El central enseña el atajo al perfil de CFTools solo si está activado en
    `[central.cftools]` **y** tiene las dos variables de entorno (BRIEF v2.1 §2).
    En 1.x la respuesta del §7 no cambia.
    """
    central = getattr(request.app.state, "central", None)
    if central is None:
        return None
    return bool(getattr(getattr(central, "cftools", None), "configured", False))


@router.get("/api/me")
async def api_me(request: Request, principal: Principal = Depends(current_principal)):
    cfg = get_config(request)
    steam_name, avatar_url = _stored_identity(cfg.db_path, principal)
    body: dict[str, Any] = {
        "steam64": principal.steam64,
        **identity_names(request, principal.steam64, steam_name, avatar_url),
        "owner": principal.owner,
        "perms": sorted(perms.effective(principal.perms, principal.owner)),
        "alts": list(users.alts_of(cfg.db_path, principal.steam64)),
        "session": await _session_block(request, principal),
    }
    cftools = _cftools_enabled(request)
    if cftools is not None:
        body["cftools"] = cftools
    return JSONResponse(body)


@router.get("/api/me/sessions")
def api_my_sessions(
    request: Request,
    principal: Principal = Depends(current_principal),
    limit: int = Query(50, ge=1),
    before: float | None = None,
):
    if auth_mode(request) != "steam":
        return JSONResponse({"sessions": []})  # sin Steam no hay tabla de sesiones, y mirarla la crearía
    db_path = get_config(request).db_path
    rows = sessions.history(db_path, principal.steam64, limit, before)
    return JSONResponse({"sessions": public_sessions(rows)})


# -- cuentas alternativas de juego de la propia cuenta (BRIEF H5 §2) ---------


def _own_steam64(principal: Principal) -> str:
    """Steam64 de la sesión del panel; la emergencia no tiene cuenta propia."""
    if not principal.steam64:
        raise HTTPException(400, "la sesión no tiene cuenta de Steam")
    return principal.steam64


def _alt_from_body(body: dict[str, Any]) -> str:
    """`{"steam64"}` de la petición, como texto; ausente o vacío es 400."""
    value = body.get("steam64")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise HTTPException(400, "falta steam64")
    text = str(value).strip()
    if not text:
        raise HTTPException(400, "falta steam64")
    return text


@router.get("/api/me/alts")
def api_my_alts(request: Request, principal: Principal = Depends(current_principal)):
    """Las cuentas de juego que declaró la propia cuenta, ordenadas."""
    require_steam_mode(request)
    own = _own_steam64(principal)
    alts = users.alts_of(get_config(request).db_path, own)
    return JSONResponse({"steam64": own, "alts": list(alts)})


@router.post("/api/me/alts")
def api_add_my_alt(request: Request, principal: Principal = Depends(current_principal)):
    """Declara `{"steam64"}` como cuenta alternativa de la propia cuenta (§1 y §2)."""
    require_steam_mode(request)
    require_csrf(request)
    own = _own_steam64(principal)
    alt = _alt_from_body(form_or_json(request))
    db_path = get_config(request).db_path
    users.init(db_path)
    try:
        added = users.add_alt(
            db_path,
            own,
            alt,
            principal.actor(),
            request_now(request),
            audit.writer,
            authorize=in_tx_self(request, principal),
        )
    except users.AltInvalid as exc:
        raise HTTPException(400, str(exc))
    except users.AltTaken as exc:
        raise HTTPException(409, alt_taken_detail(request, principal, exc.owner))
    except users.Denied as exc:
        raise HTTPException(403, exc.reason)
    return JSONResponse({"ok": True, "alt": alt, "added": added})


@router.delete("/api/me/alts/{alt}")
def api_remove_my_alt(
    alt: str, request: Request, principal: Principal = Depends(current_principal)
):
    """Da de baja una alternativa propia. 404 si no estaba declarada por esta cuenta."""
    require_steam_mode(request)
    require_csrf(request)
    own = _own_steam64(principal)
    try:
        checked = users.check_alt_steam64(alt)
    except users.AltInvalid as exc:
        raise HTTPException(400, str(exc))
    db_path = get_config(request).db_path
    users.init(db_path)
    try:
        removed = users.remove_alt(
            db_path,
            own,
            checked,
            principal.actor(),
            request_now(request),
            audit.writer,
            authorize=in_tx_self(request, principal),
        )
    except users.Denied as exc:
        raise HTTPException(403, exc.reason)
    if not removed:
        raise HTTPException(404, "esa cuenta no está declarada como alternativa")
    return JSONResponse({"ok": True, "alt": checked, "removed": True})
