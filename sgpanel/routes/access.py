"""Usuarios, concesiones y deshabilitación (SPEC-V3 §4 y §7).

Políticas:

- `GET /api/users` → `users.view`.
- `POST /api/users/{steam64}/grants` y `DELETE .../grants/{perm}` → `perms.grant`
  más la regla de §4 (`perms.can_grant` con los permisos efectivos del actor: no
  se modifica uno a sí mismo, no se toca a un dueño, no se da lo que no se tiene
  y `perms.grant` solo lo concede un dueño). Si `can_grant` dice no, 403 con su
  motivo. Un permiso que el dueño revocó (veto) solo lo devuelve un dueño.
- La regla se comprueba dos veces: antes de escribir, con el `Principal` de la
  petición (403 barato, con el motivo de siempre), y otra vez **dentro** de la
  transacción `BEGIN IMMEDIATE` que escribe (`in_tx_rule`), releyendo sesión,
  `disabled` y permisos efectivos del concedente (hallazgo 4 de Sol: entre la
  dependencia y la escritura cabe una lectura de cuerpo).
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

from .. import audit, identity, names, perms, sessions, users
from ..deps import (
    Principal,
    auth_mode,
    form_or_json,
    get_config,
    now as request_now,
    require_csrf,
    require_owner,
    require_perm,
)

router = APIRouter()

STEAM_ONLY = "solo en modo steam"

# Motivos de la regla de §4 re-evaluada dentro de la transacción (hallazgo 4).
REASON_ACTOR_SESSION_CLOSED = "la sesión del concedente ya no está abierta"
REASON_ACTOR_SESSION_EXPIRED = "la sesión del concedente ha vencido"
REASON_ACTOR_DISABLED = "el concedente está deshabilitado"
REASON_ACTOR_UNKNOWN = "el concedente no tiene ficha de usuario"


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


def in_tx_rule(
    request: Request, principal: Principal, target: str, *, check_veto: bool
) -> users.Authorizer:
    """La regla de §4 re-evaluada con la transacción de ``users.grant``/``revoke`` abierta.

    Entre que la dependencia construye el ``Principal`` y la escritura hay una
    lectura de cuerpo que cede el bucle (hallazgo 4 de Sol): los permisos, el
    ``disabled`` e incluso la sesión del concedente pueden haber cambiado. Aquí
    se re-leen los tres **con la conexión del llamador**, dentro de su ``BEGIN
    IMMEDIATE``, y se decide con ``perms.can_grant`` otra vez. Devuelve
    ``(ok, motivo)``; ``users`` lo convierte en ``Denied`` y la ruta, en 403.

    Sin fila en ``user_sessions`` para ``session_id`` (un principal inyectado,
    como el de los tests) no se inventa un cierre: la sesión real siempre tiene
    fila y, si existe y está cerrada o vencida, la operación no pasa. El
    vencimiento se mide con el reloj actual y el mismo cálculo de
    ``sessions.validate`` (hallazgo 4 de la ronda 2 de Sol: el barrido puede no
    haber escrito ``ended_at`` todavía).
    """
    owners = owner_ids(request)
    auth = get_config(request).auth
    idle_s = float(auth.idle_minutes) * 60.0
    absolute_s = float(auth.absolute_hours) * 3600.0

    def authorize(conn: sqlite3.Connection, perm: str) -> tuple[bool, str]:
        row = conn.execute(
            "SELECT steam64, ended_at, created_at, last_activity "
            "FROM user_sessions WHERE session_id = ?",
            (principal.session_id,),
        ).fetchone()
        if row is not None:
            if row[1] is not None:
                return False, REASON_ACTOR_SESSION_CLOSED
            if sessions.expiry(row[3], row[2], request_now(request), idle_s, absolute_s):
                return False, REASON_ACTOR_SESSION_EXPIRED
        emergency = principal.kind == "emergency"  # §12: dueño sin Steam64 ni ficha
        acting = str(row[0]) if row is not None else principal.steam64
        is_owner = emergency or acting in owners
        if not emergency:
            user = conn.execute(
                "SELECT disabled FROM users WHERE steam64 = ?", (acting,)
            ).fetchone()
            if user is None:
                return False, REASON_ACTOR_UNKNOWN
            if int(user[0]):
                return False, REASON_ACTOR_DISABLED
        granted = {
            item[0]
            for item in conn.execute("SELECT perm FROM grants WHERE steam64 = ?", (acting,))
        }
        return perms.can_grant(
            perms.effective(granted, is_owner),
            is_owner,
            perm,
            target in owners,
            acting,
            target,
            vetoed=check_veto and users.has_veto_in_tx(conn, target, perm),
        )

    return authorize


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
    """Todos los usuarios con sus permisos efectivos, `owner`, `disabled` y último login.

    `name` es el de DayZ y, si no hay, el de Steam; además van `dayz_name`,
    `steam_name` y `avatar_url` (BRIEF H1 §4, H3 §1). Antes de responder se piden
    en segundo plano los perfiles de Steam que tocan (24 h desde el último éxito,
    1 h desde el último fallo), como mucho un lote a la vez y sin bloquear esta
    respuesta (§3).
    """
    require_steam_mode(request)
    db_path = get_config(request).db_path
    users.init(db_path)
    owners = owner_ids(request)
    records = users.list_users(db_path)
    dayz_by_steam = names.dayz_names_of(request.app.state)
    now = request_now(request)
    pending = names.due_records(records, users.name_attempt_states(db_path), now)
    if pending:
        names.refresher_for(request.app.state, db_path).refresh(pending, now)
    out: list[dict[str, Any]] = []
    for row in records:
        is_owner = row["steam64"] in owners
        granted = users.grants_of(db_path, row["steam64"])
        out.append(
            {
                "steam64": row["steam64"],
                **names.resolve(
                    dayz_by_steam.get(row["steam64"]), row["name"], row["avatar_url"]
                ),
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
    users.init(db_path)
    ok, reason = perms.can_grant(
        principal.perms,
        principal.owner,
        perm,
        target in owner_ids(request),
        principal.steam64,
        target,
        vetoed=users.has_veto(db_path, target, perm),
    )
    if not ok:
        raise HTTPException(403, reason)
    if users.get(db_path, target) is None:
        raise HTTPException(404, "usuario desconocido")
    try:
        users.grant(
            db_path,
            target,
            perm,
            principal.actor(),
            time.time(),
            audit.writer,
            by_owner=principal.owner,
            authorize=in_tx_rule(request, principal, target, check_veto=True),
        )
    except users.Denied as exc:
        raise HTTPException(403, exc.reason)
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
    try:
        removed = users.revoke(
            db_path,
            target,
            perm,
            principal.actor(),
            time.time(),
            audit.writer,
            by_owner=principal.owner,
            authorize=in_tx_rule(request, principal, target, check_veto=False),
        )
    except users.Denied as exc:
        raise HTTPException(403, exc.reason)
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
