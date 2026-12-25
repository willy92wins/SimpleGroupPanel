"""Dependencias y helpers compartidos por los routers (`sgpanel/routes/`, SPEC-V3 §7).

Aquí vive lo que necesita más de un router: las cookies de sesión/CSRF, el acceso
al estado del panel (`app.state.panel`) y a la configuración (`app.state.config`),
`require_session` / `require_csrf`, la IP del cliente, el actor de auditoría y los
helpers de respuesta comunes.

No importa `sgpanel/app.py` (crearía un ciclo): el estado se lee de
`request.app.state`, que rellena `create_app`.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from dataclasses import dataclass
from typing import Callable

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import Receive, Scope, Send

from . import actions, audit, perms, sessions, users
from .auditmodel import Actor
from .auth import csrf_matches
from .config import Config
from .turns import run_in_turn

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


def now(request: Request) -> float:
    """Reloj del proceso en segundos unix (SPEC-V3 §13: el tiempo se inyecta).

    `create_app(clock=...)` deja el reloj en `app.state.clock`; los tests lo fijan para
    provocar vencimientos sin dormir. Sin reloj inyectado, `time.time()`.
    """
    clock = getattr(getattr(request.app, "state", None), "clock", None)
    if callable(clock):
        return float(clock())
    return time.time()


def client_ip(request: Request) -> str:
    """IP del cliente: la del middleware de red (§11) si ya la resolvió; si no, el peer."""
    resolved = getattr(request.state, "client_ip", None)
    if isinstance(resolved, str) and resolved:
        return resolved
    return request.client.host if request.client else "desconocida"


def revoke_emergency_sessions(cfg: Config, now_at: float) -> int:
    """Arranque con ``auth.emergency_link = false``: revoca las sesiones de emergencia vivas.

    Hallazgo 11 de la ronda 2 de Sol: el cierre al presentar la cookie solo actúa
    si alguien la usa con el canal apagado. Una sesión de emergencia que nadie
    usa durante el apagado seguía abierta y volvía a valer si el canal se
    reactivaba antes de su vencimiento. Se llama **antes de servir peticiones**,
    desde el ``lifespan`` de ``sgpanel/app.py`` (ver ``ENTREGA.md``); con el
    canal encendido no hace nada. Devuelve cuántas sesiones cerró.
    """
    if getattr(cfg.auth, "emergency_link", False):
        return 0
    return len(sessions.revoke_emergency_sessions(cfg.db_path, now_at, audit.writer))


async def require_session(request: Request) -> Any:
    """Sesión válida. En modo `steam` es el `Principal` de `_steam_principal` (§5).

    Las rutas de la V2 siguen dependiendo de esto; en modo `password` no cambia nada. En modo
    `steam` resuelve la cookie de la tabla `user_sessions` y devuelve el principal (tiene
    `session_id` y `steam64`, que es lo que usaba el código de la V2).
    """
    if auth_mode(request) == "steam":
        principal = await _steam_principal(request)
        if principal is None:
            if request.url.path.startswith("/api/"):
                raise HTTPException(401, "sesión requerida")
            raise AuthRequired()
        request.state.principal = principal
        return principal
    return await run_in_threadpool(password_session, request)


def password_session(request: Request) -> Any:
    """La sesión del modo `password`, que está en la base."""
    session = get_panel(request).auth.validate_session(request.cookies.get(SESSION_COOKIE))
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


def csrf_ok(request: Request) -> bool:
    """¿Trae la petición el token CSRF de su sesión? (cabecera `X-CSRF-Token`, V2 §3).

    Es la misma comprobación que `require_csrf`, sin lanzar: `_steam_principal` la
    necesita **antes** de decidir si la petición cuenta como actividad humana
    (revisión de Sol, hallazgo 10).
    """
    return csrf_matches(request.cookies.get(CSRF_COOKIE), request.headers.get("X-CSRF-Token"))


def actor(request: Request, session: Any) -> str:
    """Actor de auditoría V2: `ip=... session=...` (mismo texto que antes).

    En modo `steam` se añade `steam64=<...>` al final (§6: auditoría por persona); el prefijo de
    la V2 no cambia para que las consultas y los tests existentes sigan valiendo.
    """
    text = f"ip={client_ip(request)} session={session.session_id}"
    principal = getattr(request.state, "principal", None)
    if isinstance(principal, Principal) and principal.kind == "steam":
        text += f" steam64={principal.steam64}"
    return text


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


def _read_principal(
    cfg: Config, token: str | None, at: float, activity: bool, seen: set[str] | None
) -> tuple[sessions.SessionInfo | None, dict | None, frozenset[str]]:
    """Lo que `_steam_principal` pide a la base: sesión, ficha y permisos concedidos.

    Va entera en un hilo: así ninguna espera a la base para el bucle de eventos. Sin sesión
    válida, la sesión es `None`; sin ficha o con la cuenta deshabilitada, lo es la ficha.
    """
    auth = cfg.auth
    session = sessions.validate(
        cfg.db_path,
        token,
        at,
        float(auth.idle_minutes) * 60.0,
        float(auth.absolute_hours) * 3600.0,
        activity,
        audit.writer,
        seen,
    )
    if session is None:
        return None, None, frozenset()
    if session.kind == "emergency":
        # Revisión de Sol, hallazgo 11: el flag se comprobaba solo al canjear el enlace, así
        # que apagarlo (`emergency_link = false` + reinicio) dejaba vivas las sesiones de
        # dueño ya emitidas. Se comprueba al resolver y la sesión queda cerrada con su
        # auditoría; `sessions.close` es idempotente, así que no se duplica el evento.
        if getattr(auth, "emergency_link", False):
            return session, None, frozenset()
        sessions.close(
            cfg.db_path,
            session.session_id,
            "revoked",
            at,
            Actor(
                steam64=session.steam64,
                session_id=session.session_id,
                ip=session.ip,
                label="system",
            ),
            audit.writer,
        )
        return None, None, frozenset()
    user = users.get(cfg.db_path, session.steam64)
    if user is None or user["disabled"]:
        return session, None, frozenset()
    return session, user, users.grants_of(cfg.db_path, session.steam64)


async def _steam_principal(request: Request) -> Principal | None:
    """Modo steam: valida la cookie contra `user_sessions` (SPEC-V3 §1 del encargo, §5).

    Lo que toca la base va en un hilo (`_read_principal`), y una petición que solo pregunta no
    escribe: el disco no la hace esperar ni para a las demás. La actividad humana
    (`activity=True`) solo se marca en métodos que mutan **con el token CSRF de la sesión**
    (revisión de Sol, hallazgo 10: un POST rechazado por CSRF no es actividad). Los GET de
    sondeo solo mueven `last_seen`: la sesión queda apuntada en `request.state.seen_sessions` y
    `NetGate` guarda la hora después de contestar. Una sesión vencida se cierra ahí mismo (evento
    `session_end` con la hora del vencimiento) y devuelve `None`.

    `kind == "emergency"` (§12) es el dueño sin Steam64, y solo vale mientras
    `auth.emergency_link` siga encendido: apagar el canal cierra la sesión con motivo
    `revoked` (revisión de Sol, hallazgo 11). El resto exige ficha en `users` y no estar
    deshabilitado: revocar permisos no cierra sesiones, deshabilitar sí (se comprueba en
    cada petición porque los permisos también se leen de la base en cada petición, §4).
    """
    cfg = get_config(request)
    # §5: actividad humana = los POST de acción y `POST /api/session/touch`; todos exigen
    # CSRF, así que la actividad se cuenta solo si el token de la petición es válido.
    activity = request.method.upper() != "GET" and csrf_ok(request)
    # La actividad se escribe, así que va por turnos: con el disco parado, 40 acciones a la vez
    # ocuparían todos los hilos con los que se contesta a los demás. Lo que solo lee va en esos, y no
    # en los de `asyncio.to_thread`, que ocupan los agentes que esperan órdenes.
    run = run_in_turn if activity else run_in_threadpool
    session, user, granted = await run(
        _read_principal,
        cfg,
        request.cookies.get(SESSION_COOKIE),
        now(request),
        activity,
        getattr(request.state, "seen_sessions", None),
    )
    if session is None:
        return None

    # §11: token bucket también por Steam64 autenticado (el de la IP lo aplica el middleware).
    limiter = getattr(request.app.state, "ratelimit_steam64", None)
    if limiter is not None and session.kind != "emergency" and not limiter.allow(session.steam64, now(request)):
        raise HTTPException(429, "demasiadas peticiones")

    if session.kind == "emergency":
        return Principal(
            steam64="",
            session_id=session.session_id,
            kind="emergency",
            owner=True,
            perms=frozenset(perms.PERMISSIONS),
            ip=client_ip(request),
        )
    if user is None:
        return None
    owner = session.steam64 in tuple(cfg.auth.owner_steam64)
    return Principal(
        steam64=session.steam64,
        session_id=session.session_id,
        kind="steam",
        owner=owner,
        perms=perms.effective(granted, owner),
        ip=client_ip(request),
        name=str(user["name"] or ""),
    )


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


def form_or_json(request: Request) -> dict[str, Any]:
    raw = request.state.body  # lo ha leído `NetGate`: aquí no se espera a nadie
    if not raw:
        return {}
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            # `ValueError` cubre `JSONDecodeError` y el límite de dígitos de
            # `int()` (`9`*4301 en un número): es un 400 del cliente, no un 500.
            raise HTTPException(400, "JSON inválido")
        return doc if isinstance(doc, dict) else {}
    parsed = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
    return {key: values[0] if values else "" for key, values in parsed.items()}


def render(template: str, replacements: dict[str, str]) -> str:
    html = (STATIC_DIR / template).read_text(encoding="utf-8")
    for key, value in replacements.items():
        html = html.replace("{{" + key + "}}", value)
    return html


class KeptResponse(Response):
    """Lo que el navegador guarda: si lo vuelve a pedir y no ha cambiado, se le contesta que vale el suyo (304).

    Sin `max_age` pregunta cada vez, así que nunca enseña algo viejo. La etiqueta es débil (`W/`) porque
    el servidor web de delante comprime la respuesta por el camino.
    """

    def __init__(self, content: bytes, media_type: str, max_age: int = 0) -> None:
        tag = hashlib.sha256(content).hexdigest()[:32]
        cache = f"max-age={max_age}" if max_age else "no-cache"
        super().__init__(content, media_type=media_type, headers={"Cache-Control": f"private, {cache}", "ETag": f'W/"{tag}"'})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.headers["etag"] in Headers(scope=scope).get("if-none-match", ""):
            same = {name: self.headers[name] for name in ("etag", "cache-control")}
            await Response(status_code=304, headers=same)(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)


def static_response(name: str, media_type: str) -> Response:
    path = STATIC_DIR / name
    if not path.is_file():
        raise HTTPException(404, "no encontrado")
    return KeptResponse(path.read_bytes(), media_type)


def order_error(message: str, status_code: int) -> JSONResponse:
    return JSONResponse({"ok": False, "error": message}, status_code=status_code)


def action_failed(exc: actions.ActionError) -> JSONResponse:
    return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)
