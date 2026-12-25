"""Páginas y estáticos: login por contraseña (V2), logout, `/` y su CSS/JS."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import __version__, audit, sessions
from ..auth import csrf_matches, new_csrf_token
from ..deps import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    KeptResponse,
    actor,
    auth_mode,
    client_ip,
    current_principal,
    form_or_json,
    get_config,
    get_panel,
    now,
    render,
    require_csrf,
    require_session,
    static_response,
)
from ..turns import ActionRoute

router = APIRouter(route_class=ActionRoute)


def _login_response(
    request: Request, error: str = "", status_code: int = 200, csrf: str | None = None
) -> HTMLResponse:
    panel = get_panel(request)
    cfg = get_config(request)
    token = csrf or new_csrf_token()
    html = render(
        "login.html",
        {
            "FINGERPRINT": panel.fingerprint,
            "CSRF": token,
            # V3: la plantilla elige entre «Entrar con Steam» y el formulario de contraseña.
            "MODE": "steam" if auth_mode(request) == "steam" else "password",
            "ERROR": f'<p class="error">{error}</p>' if error else "",
        },
    )
    response = HTMLResponse(html, status_code=status_code)
    response.set_cookie(
        CSRF_COOKIE,
        token,
        max_age=cfg.auth.session_hours * 3600,
        httponly=False,
        secure=True,
        samesite="strict",
        path="/",
    )
    return response


@router.get("/login")
def login_page(request: Request):
    panel = get_panel(request)
    if auth_mode(request) == "steam":
        # En modo steam no hay formulario de contraseña (§12); la página sigue sirviéndose.
        return _login_response(request)
    if panel.auth.validate_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/", status_code=303)
    return _login_response(request)


@router.post("/login")
def login_submit(request: Request):
    if auth_mode(request) == "steam":
        # §2/§12: con Steam no existe el login por contraseña desde la web.
        raise HTTPException(404, "no encontrado")
    panel = get_panel(request)
    cfg = get_config(request)
    form = form_or_json(request)
    ip = client_ip(request)
    supplied = form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not csrf_matches(request.cookies.get(CSRF_COOKIE), supplied):
        audit.log(cfg.db_path, "login", actor=f"ip={ip}", result="csrf", detail="token CSRF inválido")
        return _login_response(request, "Formulario caducado: recarga la página.", 403)

    remaining = panel.auth.lock_remaining(ip)
    if remaining > 0:
        audit.log(cfg.db_path, "login", actor=f"ip={ip}", result="locked", detail=f"{remaining:.0f}s")
        response = _login_response(
            request,
            f"Demasiados intentos fallidos. Prueba de nuevo en {int(remaining) + 1} s.",
            429,
        )
        response.headers["Retry-After"] = str(int(remaining) + 1)
        return response

    token, remaining = panel.auth.login(ip, str(form.get("password", "")))
    if token is None:
        if remaining > 0:
            audit.log(cfg.db_path, "login", actor=f"ip={ip}", result="locked", detail=f"{remaining:.0f}s")
            return _login_response(request, "Cuenta bloqueada temporalmente.", 429)
        audit.log(cfg.db_path, "login", actor=f"ip={ip}", result="fail", detail="contraseña incorrecta")
        return _login_response(request, "Contraseña incorrecta.", 401)

    session = panel.auth.validate_session(token)
    audit.log(
        cfg.db_path,
        "login",
        actor=f"ip={ip} session={session.session_id if session else '?'}",
        result="ok",
    )
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=cfg.auth.session_hours * 3600,
        httponly=True,
        secure=True,
        samesite="strict",
        path="/",
    )
    return response


def _steam_logout(request: Request) -> RedirectResponse:
    """Cierre de sesión de V3 (§5): `sessions.close` con motivo `logout` y actor del principal.

    `sessions.close` escribe el `session_end` en la misma transacción que el cierre y es
    idempotente (si el barrido ya la cerró, no hay segundo evento). El actor sale del
    `Principal` que dejó `require_session` en `request.state.principal`.
    """
    cfg = get_config(request)
    principal = request.state.principal
    require_csrf(request)
    sessions.close(
        cfg.db_path,
        principal.session_id,
        "logout",
        now(request),
        principal.actor(),
        audit.writer,
    )
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.post("/logout")
def logout(request: Request, session: Any = Depends(require_session)):
    if auth_mode(request) == "steam":
        return _steam_logout(request)
    panel = get_panel(request)
    cfg = get_config(request)
    require_csrf(request)
    panel.auth.delete_session(request.cookies.get(SESSION_COOKIE))
    audit.log(cfg.db_path, "logout", actor=actor(request, session))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/", dependencies=[Depends(require_session)])
def index():
    return KeptResponse(render("index.html", {"panel_version": __version__}).encode("utf-8"), "text/html")


@router.post("/api/session/touch", dependencies=[Depends(current_principal)])
async def session_touch(request: Request):
    """§5: actividad humana del frontend (como mucho una vez por minuto desde la interfaz).

    En modo `steam` la propia dependencia ya renovó `last_activity` (`activity=True` en los
    métodos no GET); en modo `password` la sesión de V2 tiene caducidad fija y no hay nada que
    renovar. La respuesta es la misma en los dos modos.
    """
    require_csrf(request)
    return JSONResponse({"ok": True})


@router.get("/static/favicon.svg")
def favicon_svg():
    return static_response("favicon.svg", "image/svg+xml")


@router.get("/static/login.css")
def login_css():
    return static_response("login.css", "text/css")


@router.get("/static/login.js")
def login_js():
    return static_response("login.js", "application/javascript")


@router.get("/static/app.css", dependencies=[Depends(require_session)])
def app_css():
    return static_response("app.css", "text/css")


@router.get("/static/app.js", dependencies=[Depends(require_session)])
def app_js():
    return static_response("app.js", "application/javascript")


@router.get("/static/chatty.css", dependencies=[Depends(require_session)])
def chatty_css():
    return static_response("chatty.css", "text/css")


@router.get("/static/tasks.css", dependencies=[Depends(require_session)])
def tasks_css():
    return static_response("tasks.css", "text/css")


@router.get("/static/chatty.js", dependencies=[Depends(require_session)])
def chatty_js():
    return static_response("chatty.js", "application/javascript")


@router.get("/static/social.css", dependencies=[Depends(require_session)])
def social_css():
    return static_response("social.css", "text/css")


@router.get("/static/social.js", dependencies=[Depends(require_session)])
def social_js():
    return static_response("social.js", "application/javascript")


@router.get("/static/heat.css", dependencies=[Depends(require_session)])
def heat_css():
    return static_response("heat.css", "text/css")


@router.get("/static/heat.js", dependencies=[Depends(require_session)])
def heat_js():
    return static_response("heat.js", "application/javascript")


# B3 §7 (PLAN §4): los dos ficheros del visor del inventario de `players.db`,
# con sesión, igual que `app.css` y `app.js`. La CSP es `default-src 'self'`:
# sin estas rutas el front no puede cargarlos.
@router.get("/static/inventory-db.css", dependencies=[Depends(require_session)])
def inventory_db_css():
    return static_response("inventory-db.css", "text/css")


@router.get("/static/inventory-db.js", dependencies=[Depends(require_session)])
def inventory_db_js():
    return static_response("inventory-db.js", "application/javascript")
