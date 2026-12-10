"""Acceso con Steam (OpenID 2.0) y enlace de emergencia (SPEC-V3 §3 y §12).

Las dos rutas de aquí son públicas (lista blanca de `app.py`): la sesión no
existe todavía cuando llegan, así que no usan `current_principal`. Solo actúan
en modo `steam` (en `password` responden 404, §2).

Nada de red ni de reloj implícitos:

- el POST servidor a servidor y el consumo del nonce salen de
  `app.state.steam_post` / `app.state.consume_nonce` si están puestos, y si no
  de `steam_openid.http_post` / `steam_openid.consume_nonce_db`;
- el reloj sale de `app.state.now` (callable) o de `time.time()`.

Así los tests recorren el flujo entero sin tocar la red y sin esperas.

La verificación en sí (pasos 1-9 de §3.2) vive en `sgpanel/steam_openid.py`; el
enlace de un solo uso, en `sgpanel/emergency.py`. Aquí solo se abre la sesión,
se ponen las cookies y se audita.
"""

from __future__ import annotations

import time
from typing import Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import audit, emergency, netguard, sessions, steam_openid, users
from ..auth import new_csrf_token
from ..deps import CSRF_COOKIE, SESSION_COOKIE, auth_mode, get_config
from ..steam_openid import OpenIdError

router = APIRouter()

#: Cookie con el `state` de OpenID (§3.1). Solo viaja a la vuelta.
OID_COOKIE = "sgp_oid"
OID_COOKIE_PATH = "/auth/steam/return"
OID_COOKIE_MAX_AGE = 600

#: Página de éxito: sin JavaScript (la CSP prohíbe scripts en línea), solo un
#: refresco inmediato a `/` y un enlace por si el automático no ocurre.
SUCCESS_PAGE = (
    "<!doctype html>\n"
    '<html lang="es"><head><meta charset="utf-8">'
    '<meta http-equiv="refresh" content="0;url=/">'
    "<title>Sesión iniciada</title></head>\n"
    '<body><p>Sesión iniciada. <a href="/">Entrar al panel</a>.</p></body></html>\n'
)

#: Página de fallo: sin detalles (ni motivos, ni Steam64, ni trazas).
ERROR_PAGE = (
    "<!doctype html>\n"
    '<html lang="es"><head><meta charset="utf-8">'
    "<title>Acceso denegado</title></head>\n"
    '<body><p>No se pudo completar el acceso. '
    '<a href="/login">Volver a intentarlo</a>.</p></body></html>\n'
)


# -- inyecciones (tests) ----------------------------------------------------


def _now(request: Request) -> float:
    """Reloj de la petición: `app.state.now` si es callable; si no, `time.time()`."""
    clock = getattr(request.app.state, "now", None)
    return float(clock()) if callable(clock) else time.time()


def _post(request: Request) -> Callable[[str, dict[str, str]], str]:
    """POST servidor a servidor a Steam: inyectable por `app.state.steam_post`."""
    injected = getattr(request.app.state, "steam_post", None)
    return injected if callable(injected) else steam_openid.http_post


def _consume_nonce(
    request: Request, db, now: float
) -> Callable[[str, str], bool]:
    """Consumo del nonce: inyectable por `app.state.consume_nonce`; si no, la BD."""
    injected = getattr(request.app.state, "consume_nonce", None)
    if callable(injected):
        return lambda op_endpoint, nonce: bool(injected(op_endpoint, nonce))
    return lambda op_endpoint, nonce: steam_openid.consume_nonce_db(
        db, op_endpoint, nonce, now
    )


def _client_ip(request: Request, cfg) -> str:
    """IP real del cliente (SPEC-V3 §11): `X-Forwarded-For` solo de proxies fiables."""
    peer = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for")
    trust = getattr(cfg.server, "trusted_proxies", ())
    return netguard.client_ip(peer, forwarded, trust)


# -- respuestas -------------------------------------------------------------


def _error_response() -> HTMLResponse:
    response = HTMLResponse(ERROR_PAGE, status_code=403)
    response.headers["Cache-Control"] = "no-store"
    return response


def _success_response() -> HTMLResponse:
    response = HTMLResponse(SUCCESS_PAGE, status_code=200)
    response.headers["Cache-Control"] = "no-store"
    return response


def _drop_state_cookie(response: Response) -> Response:
    """Borra `sgp_oid` siempre, con el mismo `Path` con el que se puso."""
    response.delete_cookie(
        OID_COOKIE,
        path=OID_COOKIE_PATH,
        httponly=True,
        secure=True,
        samesite="lax",
    )
    return response


def _log_failure(request: Request, reason: str, *, steam64: str = "", result: str = "error") -> None:
    """`login_failed` con el motivo corto y la IP (§3.2 y §6)."""
    cfg = get_config(request)
    audit.log_v3(
        cfg.db_path,
        "login_failed",
        steam64=steam64,
        ip=_client_ip(request, cfg),
        result=result,
        detail=reason,
        at=_now(request),
    )


def _open_web_session(request: Request, steam64: str, kind: str) -> HTMLResponse:
    """Abre la sesión, pone las cookies y audita `login_ok`.

    La cookie de sesión va `SameSite=Lax`: la vuelta desde Steam es una
    navegación de otro sitio y con `Strict` el navegador la retendría (§3.3).
    La de CSRF conserva los atributos del login por contraseña.
    """
    cfg = get_config(request)
    db = cfg.db_path
    now = _now(request)
    ip = _client_ip(request, cfg)
    user_agent = request.headers.get("user-agent", "")
    token, info = sessions.open_session(db, steam64, kind, ip, user_agent, now, audit.writer)
    audit.log_v3(
        db,
        "login_ok",
        steam64=steam64,
        session_id=info.session_id,
        ip=ip,
        actor="emergency" if kind == "emergency" else "",
        detail=kind,
        at=now,
    )
    max_age = max(1, int(cfg.auth.absolute_hours) * 3600)
    response = _success_response()
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        new_csrf_token(),
        max_age=max_age,
        httponly=False,
        secure=True,
        samesite="strict",
        path="/",
    )
    return response


def _require_steam(request: Request) -> None:
    """En modo `password` las rutas de Steam no existen (§2)."""
    if auth_mode(request) != "steam":
        raise HTTPException(404, "no encontrado")


# -- rutas ------------------------------------------------------------------


@router.get("/auth/steam")
async def steam_begin(request: Request) -> Response:
    """Paso 1 de §3: `state` en cookie y redirección a `checkid_setup`."""
    _require_steam(request)
    cfg = get_config(request)
    public_url = (cfg.server.public_url or "").strip()
    if not public_url:  # fail-closed: sin `public_url` no hay `return_to` fiable
        raise HTTPException(404, "no encontrado")
    state = steam_openid.new_state()
    response = RedirectResponse(steam_openid.redirect_url(public_url, state), status_code=302)
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        OID_COOKIE,
        state,
        max_age=OID_COOKIE_MAX_AGE,
        httponly=True,
        secure=True,
        samesite="lax",
        path=OID_COOKIE_PATH,
    )
    return response


@router.get("/auth/steam/return")
async def steam_return(request: Request) -> Response:
    """Pasos 0-9 de §3.2 y apertura de sesión. Cualquier fallo: 403 sin sesión."""
    _require_steam(request)
    cfg = get_config(request)
    db = cfg.db_path
    # `users` la crea este carril al vuelo: hoy nadie más la inicializa en
    # `app.py` (el integrador la llamará al arrancar; `init` es idempotente).
    users.init(db)
    now = _now(request)
    state_cookie = request.cookies.get(OID_COOKIE)
    try:
        # Paso 0: la query va como lista de pares; un parámetro repetido es fallo.
        params = steam_openid.parse_query(list(request.query_params.multi_items()))
        steam64 = steam_openid.verify_return(
            params,
            cfg.server.public_url,
            state_cookie,
            now,
            post=_post(request),
            consume_nonce=_consume_nonce(request, db, now),
        )
    except OpenIdError as exc:
        _log_failure(request, exc.reason)
        return _drop_state_cookie(_error_response())

    user = users.get(db, steam64)
    if user is not None and user["disabled"]:
        # §3.4: una cuenta deshabilitada no abre sesión.
        audit.log_v3(
            db,
            "login_denied",
            steam64=steam64,
            ip=_client_ip(request, cfg),
            result="denied",
            detail="disabled",
            at=now,
        )
        return _drop_state_cookie(_error_response())

    users.record_login(db, steam64, user["name"] if user else "", now)
    try:
        response = _open_web_session(request, steam64, "steam")
    except PermissionError:
        # Carrera con un `disable` entre `users.get` y la apertura: la
        # comprobación transaccional de `sessions.open_session` gana.
        audit.log_v3(
            db,
            "login_denied",
            steam64=steam64,
            ip=_client_ip(request, cfg),
            result="denied",
            detail="disabled",
            at=now,
        )
        return _drop_state_cookie(_error_response())
    return _drop_state_cookie(response)


@router.get("/auth/emergency")
async def emergency_login(request: Request) -> Response:
    """§12: consumo atómico del enlace de un solo uso y sesión de dueño."""
    cfg = get_config(request)
    if not cfg.auth.emergency_link:
        raise HTTPException(404, "no encontrado")
    now = _now(request)
    token = request.query_params.get("t") or ""
    if not token or not emergency.consume(cfg.db_path, token, now):
        _log_failure(request, "emergency", result="denied")
        return _error_response()
    return _open_web_session(request, "", "emergency")


__all__ = [
    "ERROR_PAGE",
    "OID_COOKIE",
    "OID_COOKIE_MAX_AGE",
    "OID_COOKIE_PATH",
    "SUCCESS_PAGE",
    "router",
]
