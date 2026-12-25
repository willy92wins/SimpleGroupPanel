"""Acceso con Steam (OpenID 2.0) y enlace de emergencia (SPEC-V3 §3 y §12).

Las dos rutas de aquí son públicas (lista blanca de `app.py`): la sesión no
existe todavía cuando llegan, así que no usan `current_principal`. Solo actúan
en modo `steam` (en `password` responden 404, §2).

Nada de red ni de reloj implícitos:

- el POST servidor a servidor y el consumo del nonce salen de
  `app.state.steam_post` / `app.state.consume_nonce` si están puestos, y si no
  de `steam_openid.http_post` / `steam_openid.consume_nonce_db`;
- el reloj sale de `app.state.now` (callable) o de `time.time()`.

El nombre de Steam (`sgpanel/names.py`, BRIEF H1) se pide tras un login correcto
con `app.state.steam_get` (el GET inyectable) y `app.state.name_spawn` (ejecutar
el trabajo en línea, solo tests): en segundo plano y sin poder fallar el login.

Así los tests recorren el flujo entero sin tocar la red y sin esperas.

La verificación en sí (pasos 1-9 de §3.2) vive en `sgpanel/steam_openid.py`; el
enlace de un solo uso, en `sgpanel/emergency.py`. Aquí solo se abre la sesión,
se ponen las cookies y se audita.
"""

from __future__ import annotations

import logging

import asyncio
import threading
import time
from typing import Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import audit, emergency, names, netguard, sessions, steam_openid, users
from ..auth import new_csrf_token
from ..deps import CSRF_COOKIE, SESSION_COOKIE, auth_mode, get_config
from ..steam_openid import OpenIdError
from ..turns import in_turn, run_in_turn

router = APIRouter()

#: Cookie con el `state` de OpenID (§3.1). Solo viaja a la vuelta.
OID_COOKIE = "sgp_oid"
OID_COOKIE_PATH = "/auth/steam/return"
OID_COOKIE_MAX_AGE = 600

#: Hallazgo 1 (P0): techo de verificaciones simultáneas con Steam en el proceso.
#: Con el cupo lleno se responde 503 sin encolar: el bucle nunca espera a Steam.
MAX_CONCURRENT_VERIFICATIONS = 4

#: Plazo total de una verificación (el POST suelto ya lleva su propio timeout de
#: 10 s; este es el techo de la verificación entera).
VERIFY_TIMEOUT_S = 12.0

#: Serializa la creación perezosa del semáforo en `app.state`.
_LIMITER_LOCK = threading.Lock()


def _page(title: str, body: str, *, refresh: str | None = None) -> str:
    """Página intermedia con el tema de la entrada (`login.css`, BRIEF H7 §5).

    Sin JavaScript: la CSP prohíbe scripts en línea. `refresh` conserva el
    refresco automático de las páginas que ya lo tenían.
    """
    meta_refresh = (
        f'<meta http-equiv="refresh" content="{refresh}">' if refresh is not None else ""
    )
    return (
        "<!doctype html>\n"
        '<html lang="es"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"{meta_refresh}"
        f"<title>{title} · Nexo</title>"
        '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">'
        '<link rel="stylesheet" href="/static/login.css"></head>\n'
        '<body><main class="login">'
        '<header class="brand"><h1>Panel de control <span>·</span> Nexo</h1></header>'
        f'<section class="card"><div class="form-area">{body}</div></section>'
        "</main></body></html>\n"
    )


#: Página de éxito: sin JavaScript (la CSP prohíbe scripts en línea), solo un
#: refresco inmediato a `/` y un enlace por si el automático no ocurre.
SUCCESS_PAGE = _page(
    "Sesión iniciada",
    '<p class="intro">Sesión iniciada.</p>'
    '<a class="steam-button" href="/">Entrar al panel</a>',
    refresh="0;url=/",
)

#: Página de fallo: sin detalles (ni motivos, ni Steam64, ni trazas).
ERROR_PAGE = _page(
    "Acceso denegado",
    '<p class="intro">No se pudo completar el acceso.</p>'
    '<a class="steam-button" href="/login">Volver a intentarlo</a>',
)


#: Cupo de verificaciones lleno (503): el `state` sigue valiendo, así que la página se
#: recarga sola a los 2 s (misma URL, sin repetirla en el HTML) y ofrece reintentar a mano.
BUSY_PAGE = _page(
    "Acceso ocupado",
    '<p class="intro">Hay muchos accesos a la vez. Se reintentará en unos segundos; '
    "si no ocurre, recarga la página.</p>"
    '<a class="steam-button" href="/login">Volver a empezar</a>',
    refresh="2",
)

#: Steam no respondió a tiempo: es un fallo de red, no de la cuenta; se dice sin más detalle.
TIMEOUT_PAGE = _page(
    "Steam no respondió",
    '<p class="intro">Steam tardó demasiado en confirmar el acceso.</p>'
    '<a class="steam-button" href="/login">Volver a intentarlo</a>',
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


def _verify_limiter(request: Request) -> threading.BoundedSemaphore:
    """Semáforo global (por proceso) de verificaciones simultáneas.

    Es de `threading` y no de `asyncio` a propósito: la verificación corre en un
    hilo del ejecutor y el cupo debe sobrevivir a cualquier bucle de eventos
    (también en los tests, que levantan un portal por petición).
    """
    state = request.app.state
    limiter = getattr(state, "steam_verify_limiter", None)
    if limiter is None:
        with _LIMITER_LOCK:
            limiter = getattr(state, "steam_verify_limiter", None)
            if limiter is None:
                limit = int(
                    getattr(state, "steam_verify_limit", MAX_CONCURRENT_VERIFICATIONS)
                )
                limiter = threading.BoundedSemaphore(max(1, limit))
                state.steam_verify_limiter = limiter
    return limiter


def _verify_timeout(request: Request) -> float:
    """Plazo total de la verificación, inyectable por `app.state.steam_verify_timeout`."""
    return float(getattr(request.app.state, "steam_verify_timeout", VERIFY_TIMEOUT_S))


async def _verify_limited(
    request: Request,
    params: dict[str, str],
    db,
    now: float,
) -> str:
    """Verifica en un hilo (fuera del bucle) con cupo global y plazo total.

    El cupo se toma sin esperar: lleno = `OpenIdError("busy")` para que la ruta
    responda 503 al momento. El semáforo se libera cuando el hilo termina de
    verdad, no cuando la petición deja de esperar, para que un plazo agotado no
    permita abrir más conexiones simultáneas a Steam que el cupo.

    El nonce se consume en el flujo principal, ya con el resultado del hilo
    dentro del plazo (revisión de Sol R2, P2): si la petición abandonó por plazo,
    el hilo puede seguir terminando, pero su resultado no toca la BD y el nonce
    no queda gastado para el mismo login reintentado.
    """
    limiter = _verify_limiter(request)
    if not limiter.acquire(blocking=False):
        raise OpenIdError("busy")

    public_url = get_config(request).server.public_url
    state_cookie = request.cookies.get(OID_COOKIE)
    post = _post(request)
    consume_nonce = _consume_nonce(request, db, now)

    # El hilo solo *propone* el nonce a consumir; el consumo real lo hace esta
    # corrutina después de `wait_for`, de modo que un plazo agotado no lo gasta.
    captured: list[tuple[str, str]] = []

    def capture(op_endpoint: str, nonce: str) -> bool:
        captured.append((op_endpoint, nonce))
        return True

    loop = asyncio.get_running_loop()
    done: asyncio.Future[str] = loop.create_future()

    def run() -> None:
        try:
            value = steam_openid.verify_return(
                params,
                public_url,
                state_cookie,
                now,
                post=post,
                consume_nonce=capture,
            )
        except BaseException as exc:
            _report(loop, done, exc=exc)
        else:
            _report(loop, done, value=value)
        finally:
            limiter.release()

    try:
        loop.run_in_executor(None, run)
    except BaseException:
        limiter.release()
        raise
    try:
        steam64 = await asyncio.wait_for(done, timeout=_verify_timeout(request))
    except asyncio.TimeoutError:
        raise OpenIdError("timeout") from None

    if not captured:  # verify_return solo vuelve tras llamar a `consume_nonce`
        raise OpenIdError("replay")
    op_endpoint, nonce = captured[0]
    if not await run_in_turn(consume_nonce, op_endpoint, nonce):
        raise OpenIdError("replay")
    return steam64


def _report(
    loop: asyncio.AbstractEventLoop,
    done: asyncio.Future[str],
    *,
    value: str | None = None,
    exc: BaseException | None = None,
) -> None:
    """Entrega el resultado del hilo al bucle; si ya se agotó el plazo, lo ignora."""

    def settle() -> None:
        if done.done():
            return
        if exc is not None:
            done.set_exception(exc)
        else:
            assert value is not None
            done.set_result(value)

    try:
        loop.call_soon_threadsafe(settle)
    except RuntimeError:  # el bucle ya se cerró (proceso/tests terminando)
        pass


def _client_ip(request: Request, cfg) -> str:
    """IP real del cliente (SPEC-V3 §11): `X-Forwarded-For` solo de proxies fiables."""
    peer = request.client.host if request.client else ""
    forwarded = request.headers.get("x-forwarded-for")
    trust = getattr(cfg.server, "trusted_proxies", ())
    return netguard.client_ip(peer, forwarded, trust)


# -- respuestas -------------------------------------------------------------


def _error_response(reason: str = "") -> HTMLResponse:
    # Solo el plazo agotado tiene texto propio: los demás motivos no se cuentan al navegador.
    response = HTMLResponse(TIMEOUT_PAGE if reason == "timeout" else ERROR_PAGE, status_code=403)
    response.headers["Cache-Control"] = "no-store"
    return response


def _busy_response() -> HTMLResponse:
    """Cupo de verificaciones lleno: 503 inmediato, sin pasar por Steam.

    Revisión de Sol R2 (P2): este 503 ocurre ANTES de llamar a Steam, así que el
    `state` sigue valiendo. La ruta no borra la cookie de estado para que recargar
    reintente el mismo login en vez de empezar otro.
    """
    response = HTMLResponse(BUSY_PAGE, status_code=503)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Retry-After"] = "1"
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


def _refresh_name(request: Request, steam64: str, now: float) -> None:
    """Pide el nombre de Steam en segundo plano tras un login correcto (BRIEF H1 §3).

    No retrasa la respuesta ni puede hacerla fallar: el lote corre en un hilo y
    ``fetch_steam_name`` / ``SteamNameRefresher`` no propagan errores. Si Steam no
    contesta, la cuenta se queda sin nombre de Steam y el panel muestra el de DayZ
    (o nada).
    """
    try:
        names.refresher_for(request.app.state, get_config(request).db_path).refresh(
            [steam64], now
        )
    except Exception as exc:  # noqa: BLE001 - el nombre es un extra: el login ya está hecho
        logging.getLogger(__name__).warning(
            "No se pudo lanzar la consulta del nombre de Steam: %s", type(exc).__name__
        )


def _require_steam(request: Request) -> None:
    """En modo `password` las rutas de Steam no existen (§2)."""
    if auth_mode(request) != "steam":
        raise HTTPException(404, "no encontrado")


# -- rutas ------------------------------------------------------------------


@router.get("/auth/steam")
def steam_begin(request: Request) -> Response:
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
    now = _now(request)
    try:
        # Paso 0: la query va como lista de pares; un parámetro repetido es fallo.
        params = steam_openid.parse_query(list(request.query_params.multi_items()))
        # Hallazgo 1 (P0): la E/S con Steam sale del bucle, con cupo global y plazo.
        steam64 = await _verify_limited(request, params, get_config(request).db_path, now)
    except OpenIdError as exc:
        return await run_in_turn(_login_failed, request, exc.reason)
    return await run_in_turn(_login_verified, request, steam64, now)


def _login_failed(request: Request, reason: str) -> Response:
    """Lo apunta en la auditoría y da la página que toca."""
    if reason == "busy":
        # Cupo lleno: 503 inmediato y auditado, sin tocar Steam. Se conserva el
        # `state` (no se borra la cookie): no se llamó a Steam, así que sigue
        # sirviendo para reintentar sin repetir el login entero.
        _log_failure(request, "busy", result="denied")
        return _busy_response()
    _log_failure(request, reason)
    return _drop_state_cookie(_error_response(reason))


def _login_verified(request: Request, steam64: str, now: float) -> Response:
    """Steam ya ha dicho quién es: abre su sesión, salvo que la cuenta esté deshabilitada."""
    cfg = get_config(request)
    db = cfg.db_path
    users.init(db)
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
    # BRIEF H1 §3: el nombre de Steam se pide **después** de abrir la sesión (un
    # login correcto) y en segundo plano; no cambia esta respuesta.
    _refresh_name(request, steam64, now)
    return _drop_state_cookie(response)


@router.get("/auth/emergency")
@in_turn  # gasta el enlace y abre la sesión
def emergency_login(request: Request) -> Response:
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
