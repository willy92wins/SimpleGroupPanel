"""Dependencias y helpers compartidos por los routers (`sgpanel/routes/`, SPEC-V3 §7).

Aquí vive lo que necesita más de un router: las cookies de sesión/CSRF, el acceso
al estado del panel (`app.state.panel`) y a la configuración (`app.state.config`),
`require_session` / `require_csrf`, la IP del cliente, el actor de auditoría y los
helpers de respuesta comunes.

No importa `sgpanel/app.py` (crearía un ciclo): el estado se lee de
`request.app.state`, que rellena `create_app`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from dataclasses import dataclass
from typing import Callable

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

from . import actions, perms
from .auditmodel import Actor
from .auth import csrf_matches
from .config import Config

SESSION_COOKIE = "sgp_session"
CSRF_COOKIE = "sgp_csrf"
STATIC_DIR = Path(__file__).resolve().parent / "static"


class AuthRequired(Exception):
    """Sin sesión válida en una ruta que devuelve HTML."""


# -- estado del proceso ---------------------------------------------------


def get_panel(request: Request) -> Any:
    """Estado del panel (`create_app` lo cuelga de `app.state.panel`)."""
    return request.app.state.panel


def get_config(request: Request) -> Config:
    """Configuración del proceso (`create_app` la cuelga de `app.state.config`)."""
    return request.app.state.config


# -- sesión, CSRF, IP y actor --------------------------------------------


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "desconocida"


async def require_session(request: Request) -> Any:
    token = request.cookies.get(SESSION_COOKIE)
    session = get_panel(request).auth.validate_session(token)
    if session is None:
        if request.url.path.startswith("/api/"):
            raise HTTPException(401, "sesión requerida")
        raise AuthRequired()
    return session


def require_csrf(request: Request, supplied: str | None = None) -> None:
    cookie = request.cookies.get(CSRF_COOKIE)
    token = supplied or request.headers.get("X-CSRF-Token")
    if not csrf_matches(cookie, token):
        raise HTTPException(403, "token CSRF inválido o ausente")


def actor(request: Request, session: Any) -> str:
    """Actor de auditoría V2: `ip=... session=...` (mismo texto que antes)."""
    return f"ip={client_ip(request)} session={session.session_id}"


# -- autorización V3 (SPEC-V3 §7) [contrato fijo de la oleada 2] ---------
#
# Toda ruta no pública depende de `current_principal`, `require_perm(<permiso>)` o
# `require_owner`. `is_route_protected` (app.py) reconoce esos tres nombres y el
# `require_session` de la V2. En modo `password` el principal es el de la V2: una
# sesión con todos los permisos (comportamiento exacto de V2). En modo `steam` lo
# resuelve `_steam_principal` (carril x01).


@dataclass(frozen=True)
class Principal:
    """Quién hace la petición. `steam64` vacío en modo password y en emergencia."""

    steam64: str
    session_id: str
    kind: str  # password | steam | emergency
    owner: bool
    perms: frozenset[str]  # efectivos (perms.effective)
    ip: str
    name: str = ""

    def has(self, perm: str) -> bool:
        return self.owner or perm in self.perms

    def actor(self) -> Actor:
        label = "emergency" if self.kind == "emergency" else ("password" if self.kind == "password" else "")
        return Actor(steam64=self.steam64, session_id=self.session_id, ip=self.ip, label=label)


def auth_mode(request: Request) -> str:
    auth = getattr(get_config(request), "auth", None)
    return getattr(auth, "mode", "password") or "password"


async def _steam_principal(request: Request) -> Principal | None:
    """Modo steam: valida la cookie contra `user_sessions` (carril x01). None = sin sesión."""
    raise HTTPException(503, "modo steam todavía no cableado")


async def current_principal(request: Request) -> Principal:
    """Política `self`: cualquier sesión válida. 401 en /api/, `AuthRequired` en HTML."""
    cached = getattr(request.state, "principal", None)
    if isinstance(cached, Principal):
        return cached
    if auth_mode(request) == "steam":
        principal = await _steam_principal(request)
        if principal is None:
            if request.url.path.startswith("/api/"):
                raise HTTPException(401, "sesión requerida")
            raise AuthRequired()
    else:
        session = await require_session(request)
        principal = Principal(
            steam64="",
            session_id=session.session_id,
            kind="password",
            owner=True,
            perms=frozenset(perms.PERMISSIONS),
            ip=client_ip(request),
        )
    request.state.principal = principal
    return principal


def forbidden(perm: str) -> HTTPException:
    return HTTPException(403, f"permiso requerido: {perm}")


def require_perm(perm: str) -> Callable[[Request], Any]:
    """Dependencia de la política `perm:<permiso>`. Devuelve el `Principal`."""
    if perm not in perms.PERMISSIONS:
        raise ValueError(f"permiso desconocido: {perm}")

    async def require_perm_dep(request: Request) -> Principal:
        principal = await current_principal(request)
        if not principal.has(perm):
            raise forbidden(perm)
        return principal

    require_perm_dep.__name__ = "require_perm"
    require_perm_dep.perm = perm  # type: ignore[attr-defined]
    return require_perm_dep


async def require_owner(request: Request) -> Principal:
    principal = await current_principal(request)
    if not principal.owner:
        raise HTTPException(403, "solo el dueño")
    return principal


POLICY_DEPENDENCIES: frozenset[str] = frozenset(
    {"require_session", "current_principal", "require_perm", "require_owner"}
)


# -- helpers de petición/respuesta ---------------------------------------


async def form_or_json(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(400, "JSON inválido")
        return doc if isinstance(doc, dict) else {}
    parsed = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
    return {key: values[0] if values else "" for key, values in parsed.items()}


def render(template: str, replacements: dict[str, str]) -> str:
    html = (STATIC_DIR / template).read_text(encoding="utf-8")
    for key, value in replacements.items():
        html = html.replace("{{" + key + "}}", value)
    return html


def static_response(name: str, media_type: str) -> Response:
    path = STATIC_DIR / name
    if not path.is_file():
        raise HTTPException(404, "no encontrado")
    return Response(
        content=path.read_bytes(),
        media_type=media_type,
        headers={"Cache-Control": "no-store"},
    )


def order_error(message: str, status_code: int) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status_code)


def action_failed(exc: actions.ActionError) -> JSONResponse:
    return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)
