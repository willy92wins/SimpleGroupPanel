"""Usuarios, concesiones y deshabilitación (SPEC-V3 §4 y §7).

Políticas:

- `GET /api/users` → `users.view`.
- `POST /api/users/{steam64}/grants` y `DELETE .../grants/{perm}` → `perms.grant`
  más la regla de §4 (`perms.can_grant` con los permisos efectivos del actor: no
  se modifica uno a sí mismo, no se toca a un dueño, no se da lo que no se tiene
  y `perms.grant` solo lo concede un dueño). Si `can_grant` dice no, 403 con su
  motivo.
- `POST /api/users/{steam64}/disable` → dueño. Deshabilitar cierra las sesiones
  vivas en la misma transacción (`sessions.close_all_in_tx`, motivo `disabled`).
  Un dueño no se deshabilita.

Estas rutas son «de otros»: en modo `password` no existen (404 «solo en modo
steam», §2). Las escrituras exigen CSRF. Cada mutación deja su fila de auditoría
en la misma transacción (`users.*` recibe `audit.writer`); el recibo es mínimo
(`{"ok": ...}`).
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import audit, identity, perms, sessions, users
from ..deps import (
    Principal,
    auth_mode,
    form_or_json,
    get_config,
    require_csrf,
    require_owner,
    require_perm,
)

router = APIRouter()

STEAM_ONLY = "solo en modo steam"


def require_steam_mode(request: Request) -> None:
    """Estas rutas solo existen en modo `steam` (§2): en `password`, 404."""
    if auth_mode(request) != "steam":
        raise HTTPException(404, STEAM_ONLY)


def owner_ids(request: Request) -> frozenset[str]:
    """Dueños irrevocables de la configuración (`[auth] owner_steam64`)."""
    return frozenset(get_config(request).auth.owner_steam64 or ())


def _checked_steam64(value: str) -> str:
    """Valida el Steam64 del path; la clave de las tablas es el texto canónico."""
    try:
        identity.normalize_steam64(value)
    except identity.IdentityError:
        raise HTTPException(400, "Steam64 inválido")
    return value


def _bool_body(value: Any) -> bool:
    """Acepta el booleano JSON y los textos de un formulario."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "1", "on", "yes", "si"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "0", "off", "no"):
        return False
    raise HTTPException(400, "disabled debe ser booleano")


@router.get("/api/users")
async def api_users(request: Request, principal: Principal = Depends(require_perm("users.view"))):
    """Todos los usuarios con sus permisos efectivos, `owner`, `disabled` y último login."""
    require_steam_mode(request)
    db_path = get_config(request).db_path
    users.init(db_path)
    owners = owner_ids(request)
    out: list[dict[str, Any]] = []
    for row in users.list_users(db_path):
        is_owner = row["steam64"] in owners
        granted = users.grants_of(db_path, row["steam64"])
        out.append(
            {
                "steam64": row["steam64"],
                "name": row["name"],
                "owner": is_owner,
                "disabled": bool(row["disabled"]),
                "last_login": row["last_login"],
                "perms": sorted(perms.effective(granted, is_owner)),
            }
        )
    return JSONResponse({"users": out})


@router.post("/api/users/{steam64}/grants")
async def api_grant(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("perms.grant")),
):
    """Concede `{"perm"}` a otro usuario si la regla de §4 lo permite."""
    require_steam_mode(request)
    require_csrf(request)
    target = _checked_steam64(steam64)
    body = await form_or_json(request)
    perm = body.get("perm")
    if not isinstance(perm, str) or not perm.strip():
        raise HTTPException(400, "falta perm")
    db_path = get_config(request).db_path
    ok, reason = perms.can_grant(
        principal.perms,
        principal.owner,
        perm,
        target in owner_ids(request),
        principal.steam64,
        target,
    )
    if not ok:
        raise HTTPException(403, reason)
    users.init(db_path)
    if users.get(db_path, target) is None:
        raise HTTPException(404, "usuario desconocido")
    users.grant(db_path, target, perm, principal.actor(), time.time(), audit.writer)
    return JSONResponse({"ok": True})


@router.delete("/api/users/{steam64}/grants/{perm}")
async def api_revoke(
    steam64: str,
    perm: str,
    request: Request,
    principal: Principal = Depends(require_perm("perms.grant")),
):
    """Retira `perm` con la misma regla de §4 (la misma para conceder y revocar)."""
    require_steam_mode(request)
    require_csrf(request)
    target = _checked_steam64(steam64)
    ok, reason = perms.can_grant(
        principal.perms,
        principal.owner,
        perm,
        target in owner_ids(request),
        principal.steam64,
        target,
    )
    if not ok:
        raise HTTPException(403, reason)
    db_path = get_config(request).db_path
    users.init(db_path)
    removed = users.revoke(db_path, target, perm, principal.actor(), time.time(), audit.writer)
    return JSONResponse({"ok": True, "revoked": removed})


@router.post("/api/users/{steam64}/disable")
async def api_disable(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_owner),
):
    """Deshabilita (y cierra sus sesiones) o habilita a otro usuario. Solo el dueño."""
    require_steam_mode(request)
    require_csrf(request)
    target = _checked_steam64(steam64)
    body = await form_or_json(request)
    if "disabled" not in body:
        raise HTTPException(400, "falta disabled")
    disabled = _bool_body(body.get("disabled"))
    if target in owner_ids(request):
        raise HTTPException(403, "el dueño no se puede deshabilitar")
    db_path = get_config(request).db_path
    users.init(db_path)
    now = time.time()
    actor = principal.actor()

    def close_sessions(conn: sqlite3.Connection, steam: str, at: float) -> int:
        """Cierre ligado al motivo y al actor; `users.set_disabled` aporta la conexión."""
        return sessions.close_all_in_tx(conn, steam, at, "disabled", actor, audit.writer)

    try:
        users.set_disabled(db_path, target, disabled, actor, now, audit.writer, close_sessions)
    except KeyError:
        raise HTTPException(404, "usuario desconocido")
    return JSONResponse({"ok": True, "disabled": disabled})
