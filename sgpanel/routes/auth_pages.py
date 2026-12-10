"""Páginas y estáticos: login por contraseña (V2), logout, `/` y su CSS/JS."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import audit
from ..auth import csrf_matches, new_csrf_token
from ..deps import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    actor,
    client_ip,
    form_or_json,
    get_config,
    get_panel,
    render,
    require_csrf,
    require_session,
    static_response,
)

router = APIRouter()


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
async def login_page(request: Request):
    panel = get_panel(request)
    if panel.auth.validate_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/", status_code=303)
    return _login_response(request)


@router.post("/login")
async def login_submit(request: Request):
    panel = get_panel(request)
    cfg = get_config(request)
    form = await form_or_json(request)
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


@router.post("/logout", dependencies=[Depends(require_session)])
async def logout(request: Request):
    panel = get_panel(request)
    cfg = get_config(request)
    session = await require_session(request)
    require_csrf(request)
    panel.auth.delete_session(request.cookies.get(SESSION_COOKIE))
    audit.log(cfg.db_path, "logout", actor=actor(request, session))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/", dependencies=[Depends(require_session)])
async def index():
    return HTMLResponse(render("index.html", {}))


@router.get("/static/login.css")
async def login_css():
    return static_response("login.css", "text/css")


@router.get("/static/app.css", dependencies=[Depends(require_session)])
async def app_css():
    return static_response("app.css", "text/css")


@router.get("/static/app.js", dependencies=[Depends(require_session)])
async def app_js():
    return static_response("app.js", "application/javascript")
