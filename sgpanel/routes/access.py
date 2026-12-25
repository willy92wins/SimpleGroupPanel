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
- `GET`/`POST /api/users/{steam64}/alts` y `DELETE .../alts/{alt}` (BRIEF H5 §2)
  → `perms.grant` más la regla de «quién puede tocar a quién» de las
  concesiones (`can_touch`): a un dueño solo lo toca un dueño. La regla se
  re-evalúa **dentro** de la transacción que escribe (`in_tx_manage`), igual que
  la de §4. La baja solo quita la alternativa que declaró esa cuenta.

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
from ..turns import ActionRoute

router = APIRouter(route_class=ActionRoute)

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
    """Valida el Steam64 del path; la clave de las tablas es el texto canónico.

    ``ValueError`` y no solo ``IdentityError``: ``str.isdigit()`` es verdadero
    para dígitos Unicode que ``int()`` no acepta (p. ej. ``²``), y
    ``identity.normalize_steam64`` deja escapar ese ``ValueError`` (revisión de
    Sol R1). Es una entrada inválida, no un 500.
    """
    try:
        identity.normalize_steam64(value)
    except ValueError:
        raise HTTPException(400, "Steam64 inválido")
    return value


def _in_tx_actor(
    request: Request, principal: Principal, conn: sqlite3.Connection
) -> tuple[bool, str, str, bool, frozenset[str]]:
    """Re-lee sesión, `disabled` y permisos efectivos del actor dentro de la transacción.

    Devuelve ``(ok, motivo, steam64 efectivo del actor, es_dueño, permisos
    efectivos)``. Sin fila en ``user_sessions`` para ``session_id`` (un principal
    inyectado, como el de los tests) no se inventa un cierre: la sesión real
    siempre tiene fila y, si existe y está cerrada o vencida, la operación no
    pasa. El vencimiento se mide con el reloj actual y el mismo cálculo de
    ``sessions.validate`` (hallazgo 4 de la ronda 2 de Sol: el barrido puede no
    haber escrito ``ended_at`` todavía).
    """
    owners = owner_ids(request)
    auth = get_config(request).auth
    idle_s = float(auth.idle_minutes) * 60.0
    absolute_s = float(auth.absolute_hours) * 3600.0
    row = conn.execute(
        "SELECT steam64, ended_at, created_at, last_activity "
        "FROM user_sessions WHERE session_id = ?",
        (principal.session_id,),
    ).fetchone()
    if row is not None:
        if row[1] is not None:
            return False, REASON_ACTOR_SESSION_CLOSED, "", False, frozenset()
        if sessions.expiry(row[3], row[2], request_now(request), idle_s, absolute_s):
            return False, REASON_ACTOR_SESSION_EXPIRED, "", False, frozenset()
    emergency = principal.kind == "emergency"  # §12: dueño sin Steam64 ni ficha
    acting = str(row[0]) if row is not None else principal.steam64
    is_owner = emergency or acting in owners
    if not emergency:
        user = conn.execute("SELECT disabled FROM users WHERE steam64 = ?", (acting,)).fetchone()
        if user is None:
            return False, REASON_ACTOR_UNKNOWN, acting, is_owner, frozenset()
        if int(user[0]):
            return False, REASON_ACTOR_DISABLED, acting, is_owner, frozenset()
    granted = {
        item[0] for item in conn.execute("SELECT perm FROM grants WHERE steam64 = ?", (acting,))
    }
    return True, perms.REASON_OK, acting, is_owner, perms.effective(granted, is_owner)


def in_tx_rule(
    request: Request, principal: Principal, target: str, *, check_veto: bool
) -> users.Authorizer:
    """La regla de §4 re-evaluada con la transacción de ``users.grant``/``revoke`` abierta.

    Entre que la dependencia construye el ``Principal`` y la escritura, la acción
    espera su turno (`turns`; hallazgo 4 de Sol): los permisos, el ``disabled`` e
    incluso la sesión del concedente pueden haber cambiado. Aquí
    se re-leen los tres **con la conexión del llamador**, dentro de su ``BEGIN
    IMMEDIATE`` (`_in_tx_actor`), y se decide con ``perms.can_grant`` otra vez.
    Devuelve ``(ok, motivo)``; ``users`` lo convierte en ``Denied`` y la ruta, en
    403.
    """
    owners = owner_ids(request)

    def authorize(conn: sqlite3.Connection, perm: str) -> tuple[bool, str]:
        ok, reason, acting, is_owner, effective = _in_tx_actor(request, principal, conn)
        if not ok:
            return False, reason
        return perms.can_grant(
            effective,
            is_owner,
            perm,
            target in owners,
            acting,
            target,
            vetoed=check_veto and users.has_veto_in_tx(conn, target, perm),
        )

    return authorize


# -- cuentas alternativas: quién puede tocar a quién (BRIEF H5 §2) ----------


def can_touch(principal: Principal, target: str, owners: frozenset[str]) -> tuple[bool, str]:
    """¿Puede ``principal`` gestionar las alternativas de ``target``?

    Es la parte de «quién toca a quién» de ``perms.can_grant`` sin el permiso en
    juego: la ruta ya exige ``perms.grant``; a un dueño solo lo toca un dueño
    (nadie salvo el dueño toca a otro dueño), y a sí mismo también se puede (cada
    cuenta declara las suyas por `/api/me/alts`, y por aquí es lo mismo).
    """
    if target in owners and not principal.owner:
        return False, perms.REASON_TARGET_OWNER
    if not principal.has(perms.PERM_GRANT):
        return False, perms.REASON_NEED_GRANT
    return True, perms.REASON_OK


def in_tx_manage(request: Request, principal: Principal, target: str) -> users.Toucher:
    """`can_touch` re-evaluada con la transacción de `users.add_alt`/`remove_alt` abierta.

    Igual que `in_tx_rule` para las concesiones: entre el `Principal` de la
    dependencia y la escritura cabe una lectura de cuerpo, así que la sesión, el
    `disabled` y los permisos del actor se re-leen **con la conexión del
    llamador**, dentro de su `BEGIN IMMEDIATE`, antes de tocar nada.
    """
    owners = owner_ids(request)

    def authorize(conn: sqlite3.Connection) -> tuple[bool, str]:
        ok, reason, _acting, is_owner, effective = _in_tx_actor(request, principal, conn)
        if not ok:
            return False, reason
        if target in owners and not is_owner:
            return False, perms.REASON_TARGET_OWNER
        if not is_owner and perms.PERM_GRANT not in effective:
            return False, perms.REASON_NEED_GRANT
        return True, perms.REASON_OK

    return authorize


def alt_taken_detail(request: Request, principal: Principal, owner: str) -> str:
    """Mensaje del 409: de quién es la alternativa solo con `users.view` (§1).

    El permiso se re-lee de la base en el momento de componer el mensaje, no del
    `Principal` de la dependencia: si a mitad de la petición le revocan
    `users.view` al actor, el 409 no lo cuenta (revisión de Sol R1). Sin fila
    legible, la respuesta segura es la genérica.
    """
    can_view = principal.owner
    if not can_view and principal.steam64:
        try:
            granted = users.grants_of(get_config(request).db_path, principal.steam64)
        except sqlite3.Error:
            granted = frozenset()
        can_view = "users.view" in granted
    if owner and can_view:
        return f"esa cuenta ya está declarada como alternativa por {owner}"
    return "esa cuenta ya está declarada como alternativa por otra cuenta del panel"


#: La sesión del llamador es de otra cuenta que la del `Principal` inicial.
REASON_ACTOR_CHANGED = "la sesión del llamador ya no es la de esa cuenta"


def in_tx_self(request: Request, principal: Principal) -> users.Toucher:
    """Revalidación de la propia sesión con la transacción de las altas abierta.

    Las rutas `self` de alternativas no tienen objetivo ajeno ni regla de «quién
    toca a quién», pero el hueco de §4 es el mismo: entre la dependencia y el
    `BEGIN IMMEDIATE` cabe una lectura de cuerpo y la sesión puede cerrarse,
    vencer o quedar deshabilitada. `_in_tx_actor` re-lee las tres con la conexión
    del llamador; aquí además la sesión tiene que ser la de la cuenta que declara
    (revisión de Sol R1).
    """

    def authorize(conn: sqlite3.Connection) -> tuple[bool, str]:
        ok, reason, acting, _is_owner, _effective = _in_tx_actor(request, principal, conn)
        if not ok:
            return False, reason
        if acting != principal.steam64:
            return False, REASON_ACTOR_CHANGED
        return True, perms.REASON_OK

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
def api_users(request: Request, principal: Principal = Depends(require_perm("users.view"))):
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
    alts_by_steam = users.alt_map(db_path)
    grants_by_steam = users.grants_map(db_path)
    dayz_by_steam = names.dayz_names_of(request.app.state)
    now = request_now(request)
    pending = names.due_records(records, users.name_attempt_states(db_path), now)
    if pending:
        names.refresher_for(request.app.state, db_path).refresh(pending, now)
    out: list[dict[str, Any]] = []
    for row in records:
        is_owner = row["steam64"] in owners
        granted = grants_by_steam.get(row["steam64"], frozenset())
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
                # BRIEF H5 §2: las cuentas de juego que declaró esta cuenta.
                "alts": list(alts_by_steam.get(row["steam64"], ())),
            }
        )
    return JSONResponse({"users": out})


@router.post("/api/users/{steam64}/grants")
def api_grant(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("perms.grant")),
):
    """Concede `{"perm"}` a otro usuario si la regla de §4 lo permite."""
    require_steam_mode(request)
    require_csrf(request)
    target = _checked_steam64(steam64)
    body = form_or_json(request)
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
def api_revoke(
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
def api_disable(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_owner),
):
    """Deshabilita (y cierra sus sesiones) o habilita a otro usuario. Solo el dueño."""
    require_steam_mode(request)
    require_csrf(request)
    target = _checked_steam64(steam64)
    body = form_or_json(request)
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


# -- cuentas alternativas de otra cuenta (BRIEF H5 §2) -----------------------


def _require_can_touch(request: Request, principal: Principal, target: str) -> None:
    """403 barato con el motivo de la regla, antes de leer el cuerpo o escribir."""
    ok, reason = can_touch(principal, target, owner_ids(request))
    if not ok:
        raise HTTPException(403, reason)


def _require_known_user(db_path, target: str) -> None:
    if users.get(db_path, target) is None:
        raise HTTPException(404, "usuario desconocido")


def _checked_alt(value: str) -> str:
    """Steam64 de la alternativa del path o del cuerpo; mal formado es 400."""
    try:
        return users.check_alt_steam64(value)
    except users.AltInvalid as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/users/{steam64}/alts")
async def api_user_alts(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("perms.grant")),
):
    """Las alternativas que declaró `target` (las suyas, no las que lo declaran a él)."""
    require_steam_mode(request)
    target = _checked_steam64(steam64)
    _require_can_touch(request, principal, target)
    db_path = get_config(request).db_path
    users.init(db_path)
    _require_known_user(db_path, target)
    return JSONResponse({"steam64": target, "alts": list(users.alts_of(db_path, target))})


@router.post("/api/users/{steam64}/alts")
def api_add_user_alt(
    steam64: str,
    request: Request,
    principal: Principal = Depends(require_perm("perms.grant")),
):
    """Declara `{"steam64"}` como alternativa de `target` (regla y auditoría de §1)."""
    require_steam_mode(request)
    require_csrf(request)
    target = _checked_steam64(steam64)
    _require_can_touch(request, principal, target)
    body = form_or_json(request)
    value = body.get("steam64")
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip():
        raise HTTPException(400, "falta steam64")
    alt = _checked_alt(str(value))
    db_path = get_config(request).db_path
    users.init(db_path)
    _require_known_user(db_path, target)
    try:
        added = users.add_alt(
            db_path,
            target,
            alt,
            principal.actor(),
            request_now(request),
            audit.writer,
            authorize=in_tx_manage(request, principal, target),
        )
    except users.AltInvalid as exc:
        raise HTTPException(400, str(exc))
    except users.AltTaken as exc:
        raise HTTPException(409, alt_taken_detail(request, principal, exc.owner))
    except users.Denied as exc:
        raise HTTPException(403, exc.reason)
    return JSONResponse({"ok": True, "alt": alt, "added": added})


@router.delete("/api/users/{steam64}/alts/{alt}")
def api_remove_user_alt(
    steam64: str,
    alt: str,
    request: Request,
    principal: Principal = Depends(require_perm("perms.grant")),
):
    """Da de baja una alternativa de `target`; 404 si esa cuenta no la declaró."""
    require_steam_mode(request)
    require_csrf(request)
    target = _checked_steam64(steam64)
    _require_can_touch(request, principal, target)
    checked = _checked_alt(alt)
    db_path = get_config(request).db_path
    users.init(db_path)
    _require_known_user(db_path, target)
    try:
        removed = users.remove_alt(
            db_path,
            target,
            checked,
            principal.actor(),
            request_now(request),
            audit.writer,
            authorize=in_tx_manage(request, principal, target),
        )
    except users.Denied as exc:
        raise HTTPException(403, exc.reason)
    if not removed:
        raise HTTPException(404, "esa cuenta no está declarada como alternativa")
    return JSONResponse({"ok": True, "alt": checked, "removed": True})
