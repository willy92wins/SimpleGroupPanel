"""Aplicación FastAPI: rutas, auth global, estáticos y ensamblado del estado (SPEC §3, §5)."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.routing import APIRoute

from . import actions, audit, identity, inventory, incidents, orders, tls, typesxml
from .auth import AuthService, csrf_matches, new_csrf_token
from .config import Config
from .rcon import RconClient, RconError
from .sources import adminqueue
from .sources import adm as adm_source
from .sources import events as events_source
from .sources import groups as groups_source
from .sources import mapdata, modconfig, playersdb, vehicles

SESSION_COOKIE = "sgp_session"
CSRF_COOKIE = "sgp_csrf"
STATIC_DIR = Path(__file__).resolve().parent / "static"

# Única lista blanca: login (sin sesión posible) y su CSS. Todo lo demás exige sesión.
WHITELIST: set[tuple[str, str]] = {("/login", "GET"), ("/login", "POST")}
WHITELIST_PREFIXES: tuple[str, ...] = ("/static/login",)

RCON_TTL_OK = 10.0
RCON_TTL_ERROR = 5.0


class AuthRequired(Exception):
    """Sin sesión válida en una ruta que devuelve HTML."""


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "desconocida"


def _is_whitelisted(path: str, method: str) -> bool:
    return (path, method.upper()) in WHITELIST or path.startswith(WHITELIST_PREFIXES)


def _dependency_names(route: APIRoute) -> set[str]:
    names: set[str] = set()
    for dependency in route.dependant.dependencies:
        if dependency.call is not None:
            names.add(getattr(dependency.call, "__name__", ""))
    return names


def is_route_protected(route: APIRoute) -> bool:
    return "require_session" in _dependency_names(route)


def unprotected_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Rutas fuera de la lista blanca que no exigen `require_session`."""
    found: list[tuple[str, str]] = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods or ()):
            if _is_whitelisted(route.path, method):
                continue
            if not is_route_protected(route):
                found.append((method, route.path))
    return found


class Panel:
    """Estado en proceso: caché de RCon, tailer del ADM y servicios."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        cfg.ensure_dirs()
        audit.init_db(cfg.db_path)
        self.auth = AuthService(cfg.db_path, cfg.auth)
        self.tailer = adm_source.AdmTailer(cfg.dayz.profile_dir, cfg.dayz.adm_glob, cfg.db_path)
        self._rcon_lock = threading.Lock()
        self._rcon_cache: tuple[float, list[Any], str] | None = None
        # V2c: ingesta del registro de eventos y motor de reglas (§3 y §4).
        self.events = events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path)
        self.incidents = incidents.Engine(
            cfg,
            events=self.events,
            rcon=self.rcon_snapshot,
            groups_reader=lambda: groups_source.read_groups(cfg.dayz.profile_dir),
        )
        self.fingerprint = self._fingerprint()

    def _fingerprint(self) -> str:
        cert = self.cfg.data_dir / tls.CERT_FILE
        if cert.is_file():
            try:
                return tls.cert_fingerprint(cert)
            except Exception:
                return "(certificado ilegible)"
        return "(se genera al arrancar el servicio)"

    def rcon_snapshot(self, force: bool = False) -> tuple[list[Any], str]:
        """Lista `players` de RCon con caché corta. Devuelve (jugadores, error)."""
        with self._rcon_lock:
            now = time.monotonic()
            if self._rcon_cache is not None and not force:
                stamp, players, error = self._rcon_cache
                ttl = RCON_TTL_ERROR if error else RCON_TTL_OK
                if now - stamp < ttl:
                    return players, error
            players: list[Any] = []
            error = ""
            try:
                with RconClient(
                    self.cfg.rcon.host,
                    self.cfg.rcon.port,
                    self.cfg.rcon.password,
                    self.cfg.rcon.timeout,
                ) as client:
                    players = client.players()
            except RconError as exc:
                error = str(exc)
            self._rcon_cache = (now, players, error)
            return players, error

    def evaluate_incidents(self, now: float | None = None) -> dict[str, Any]:
        """Un ciclo de ingesta + reglas (lo llama el lifespan y los tests)."""
        return self.incidents.evaluate(now)

    # -- estado -----------------------------------------------------------
    def build_state(self) -> dict[str, Any]:
        cfg = self.cfg
        gstate = groups_source.read_groups(cfg.dayz.profile_dir)
        vstate = vehicles.read_vehicles(cfg.vehicles_path)
        modcfg = modconfig.read_mod_config(cfg.mod_config_path)
        adm_state = self.tailer.poll()
        rcon_players, rcon_error = self.rcon_snapshot()

        rows: dict[str, playersdb.PlayerRow] = {}
        db_error = ""
        try:
            rows = playersdb.list_players(cfg.dayz.players_db)
        except playersdb.PlayerDbError as exc:
            db_error = str(exc)

        # steam64 -> (grupo, miembro) y guid -> steam64 (hipótesis BE)
        membership: dict[str, tuple[groups_source.Group, groups_source.Member]] = {}
        for group in gstate.groups:
            for member in group.members:
                membership.setdefault(member.uid, (group, member))
        guid_to_steam: dict[str, str] = {}
        for steam in membership:
            try:
                guid_to_steam[identity.steam64_to_guid(steam)] = steam
            except identity.IdentityError:
                continue

        online_guids = {player.guid.lower() for player in rcon_players}
        matched = sum(1 for player in rcon_players if player.guid.lower() in guid_to_steam)
        if rcon_error:
            identity_text = "RCon caído: no se pueden cruzar identidades"
            identity_ok: bool | None = None
        elif rcon_players:
            identity_ok = matched == len(rcon_players)
            identity_text = f"identidades BE: {matched}/{len(rcon_players)} cuadran"
        else:
            identity_ok = None
            identity_text = "identidades BE: sin jugadores online"

        entries: dict[str, dict[str, Any]] = {}
        for steam, (group, member) in membership.items():
            uid = self._uid_for(steam)
            key = uid or f"steam:{steam}"
            entries[key] = {
                "uid": uid,
                "steam64": steam,
                "name": member.name,
                "group_id": group.id,
                "group_name": group.name,
                "role": group.role(steam),
                "join_uptime_ms": member.join_timestamp_ms,
                "alive": None,
                "in_players_db": False,
            }
        for uid, row in rows.items():
            entry = entries.setdefault(
                uid,
                {
                    "uid": uid,
                    "steam64": self._steam_for_uid(uid, membership),
                    "name": "",
                    "group_id": "",
                    "group_name": "",
                    "role": "",
                    "join_uptime_ms": None,
                    "alive": None,
                    "in_players_db": False,
                },
            )
            entry["alive"] = row.alive
            entry["in_players_db"] = True
        for uid, event in adm_state.latest.items():
            entry = entries.setdefault(
                uid,
                {
                    "uid": uid,
                    "steam64": self._steam_for_uid(uid, membership),
                    "name": "",
                    "group_id": "",
                    "group_name": "",
                    "role": "",
                    "join_uptime_ms": None,
                    "alive": None,
                    "in_players_db": False,
                },
            )
            if not entry["name"]:
                entry["name"] = event.name
            entry["adm_name"] = event.name

        players_json: list[dict[str, Any]] = []
        for entry in entries.values():
            steam = entry["steam64"]
            event = adm_state.latest.get(entry["uid"]) if entry["uid"] else None
            online = bool(steam) and identity.steam64_to_guid(steam) in online_guids if steam else False
            entry.update(
                {
                    "online": online,
                    "last_event": self._event_json(event),
                    "dead": entry["alive"] == 0 if entry["alive"] is not None else None,
                }
            )
            players_json.append(entry)
        players_json.sort(key=lambda item: (not item["online"], (item["name"] or item["uid"] or "").lower()))

        tiers_raw = modcfg.get("m_TierDeployLimits")
        tiers: list[Any] = tiers_raw if isinstance(tiers_raw, list) else []
        groups_json: list[dict[str, Any]] = []
        for group in gstate.groups:
            members_json = []
            online_members = 0
            for member in group.members:
                try:
                    is_online = identity.steam64_to_guid(member.uid) in online_guids
                except identity.IdentityError:
                    is_online = False
                online_members += 1 if is_online else 0
                members_json.append(
                    {
                        "steam64": member.uid,
                        "name": member.name,
                        "join_uptime_ms": member.join_timestamp_ms,
                        "online": is_online,
                    }
                )
            leader_name = next(
                (m.name for m in group.members if m.uid == group.leader_uid), ""
            )
            groups_json.append(
                {
                    "id": group.id,
                    "name": group.name,
                    "leader_uid": group.leader_uid,
                    "leader_name": leader_name,
                    "members": members_json,
                    "member_count": len(group.members),
                    "members_online": online_members,
                    "tier": group.tier,
                    "deployed_count": group.deployed_count,
                    "deploy_limit": self._deploy_limit(group.tier, tiers),
                    "garden_plot_count": group.garden_plot_count,
                    "vehicles": vstate.counts.get(group.id, 0),
                    "flag_position": group.flag_position,
                    "flag_expires_at": group.flag_expires_at,
                }
            )

        health = {
            "groups": {
                "status": gstate.status,
                "source": gstate.source,
                "error": gstate.error,
                "corrupt_marker": gstate.corrupt_marker,
                "red": gstate.status in ("unreadable", "missing") or gstate.corrupt_marker,
            },
            "vehicles": {"status": vstate.status, "error": vstate.error},
            "rcon": {"ok": not rcon_error, "error": rcon_error, "players": len(rcon_players)},
            "players_db": {"ok": not db_error, "error": db_error, "rows": len(rows)},
            "adm": {
                "status": adm_state.status,
                "file": adm_state.path.name if adm_state.path else None,
                "last_event": _iso(adm_state.last_event),
                "age_seconds": round(adm_state.age_seconds, 1) if adm_state.age_seconds is not None else None,
                "error": adm_state.error,
            },
            "identities": {"ok": identity_ok, "matched": matched, "checked": len(rcon_players), "text": identity_text},
            "reset_mode": cfg.reset.mode,
            "server_time": dt.datetime.now().isoformat(timespec="seconds"),
        }
        return {
            "now": time.time(),
            "health": health,
            "players": players_json,
            "groups": groups_json,
            "config": modcfg,
            "admin_channel": adminqueue.channel_status(cfg.dayz.profile_dir),
            "incidents": audit.incident_counts(cfg.db_path),
            "counts": {
                "players": len(players_json),
                "groups": len(groups_json),
                "online": len(rcon_players),
            },
        }

    @staticmethod
    def _uid_for(steam64: str) -> str | None:
        try:
            return identity.steam64_to_uid(steam64)
        except identity.IdentityError:
            return None

    @staticmethod
    def _steam_for_uid(uid: str, membership: dict[str, tuple[Any, Any]]) -> str | None:
        for steam in membership:
            try:
                if identity.steam64_to_uid(steam) == uid:
                    return steam
            except identity.IdentityError:
                continue
        return None

    @staticmethod
    def _deploy_limit(tier: int, tiers: list[Any]) -> int | None:
        if not tiers:
            return None
        index = max(0, int(tier) - 1)
        index = min(index, len(tiers) - 1)
        try:
            return int(tiers[index])
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _event_json(event: adm_source.AdmEvent | None) -> dict[str, Any] | None:
        if event is None:
            return None
        return {
            "kind": event.kind,
            "at": _iso(event.at),
            "text": event.text,
            "position": list(event.position) if event.position else None,
        }


def _render(template: str, replacements: dict[str, str]) -> str:
    html = (STATIC_DIR / template).read_text(encoding="utf-8")
    for key, value in replacements.items():
        html = html.replace("{{" + key + "}}", value)
    return html


async def _form_or_json(request: Request) -> dict[str, Any]:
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


def create_app(
    cfg: Config,
    *,
    queued_poll_interval: float | None = inventory.POLL_QUEUED_INTERVAL_SECONDS,
    incidents_interval: float | None = None,
) -> FastAPI:
    panel = Panel(cfg)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        """Sondeo en segundo plano de las órdenes en cola (§1.5) y de las
        incidencias (§4); se para al cerrar.

        `queued_poll_interval` es inyectable para tests; None o <= 0 lo desactiva.
        `incidents_interval` es el intervalo del motor de reglas; None usa
        `[incidents] interval_seconds` y <= 0 desactiva el sondeo (y la
        evaluación del arranque, que así queda en manos del test).
        """
        queued_task: asyncio.Task[None] | None = None
        if queued_poll_interval is not None and queued_poll_interval > 0:
            queued_task = asyncio.create_task(inventory.queued_poller(cfg, queued_poll_interval))
        interval = cfg.incidents.interval_seconds if incidents_interval is None else incidents_interval
        incidents_task: asyncio.Task[None] | None = None
        if interval is not None and interval > 0:
            try:
                await asyncio.to_thread(panel.evaluate_incidents)
            except Exception:  # noqa: BLE001 - una BD rota no impide servir el panel
                pass
            incidents_task = asyncio.create_task(incidents.evaluate_poller(panel.incidents, interval))
        try:
            yield
        finally:
            for task in (queued_task, incidents_task):
                if task is None:
                    continue
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        title="SimpleGroup Panel",
        lifespan=lifespan,
    )
    app.state.panel = panel

    @app.exception_handler(AuthRequired)
    async def _auth_required_handler(_request: Request, _exc: AuthRequired):
        return RedirectResponse("/login", status_code=303)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Content-Security-Policy", "default-src 'self'")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if not request.cookies.get(CSRF_COOKIE) and request.url.path != "/login":
            response.set_cookie(
                CSRF_COOKIE,
                new_csrf_token(),
                max_age=cfg.auth.session_hours * 3600,
                httponly=False,
                secure=True,
                samesite="strict",
                path="/",
            )
        return response

    # -- dependencias -----------------------------------------------------
    async def require_session(request: Request) -> Any:
        token = request.cookies.get(SESSION_COOKIE)
        session = panel.auth.validate_session(token)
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

    protected = [Depends(require_session)]

    # -- login ------------------------------------------------------------
    def login_response(error: str = "", status_code: int = 200, csrf: str | None = None) -> HTMLResponse:
        token = csrf or new_csrf_token()
        html = _render(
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

    @app.get("/login")
    async def login_page(request: Request):
        if panel.auth.validate_session(request.cookies.get(SESSION_COOKIE)):
            return RedirectResponse("/", status_code=303)
        return login_response()

    @app.post("/login")
    async def login_submit(request: Request):
        form = await _form_or_json(request)
        ip = _client_ip(request)
        supplied = form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not csrf_matches(request.cookies.get(CSRF_COOKIE), supplied):
            audit.log(cfg.db_path, "login", actor=f"ip={ip}", result="csrf", detail="token CSRF inválido")
            return login_response("Formulario caducado: recarga la página.", 403)

        remaining = panel.auth.lock_remaining(ip)
        if remaining > 0:
            audit.log(cfg.db_path, "login", actor=f"ip={ip}", result="locked", detail=f"{remaining:.0f}s")
            response = login_response(
                f"Demasiados intentos fallidos. Prueba de nuevo en {int(remaining) + 1} s.", 429
            )
            response.headers["Retry-After"] = str(int(remaining) + 1)
            return response

        token, remaining = panel.auth.login(ip, str(form.get("password", "")))
        if token is None:
            if remaining > 0:
                audit.log(cfg.db_path, "login", actor=f"ip={ip}", result="locked", detail=f"{remaining:.0f}s")
                return login_response("Cuenta bloqueada temporalmente.", 429)
            audit.log(cfg.db_path, "login", actor=f"ip={ip}", result="fail", detail="contraseña incorrecta")
            return login_response("Contraseña incorrecta.", 401)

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

    @app.post("/logout", dependencies=protected)
    async def logout(request: Request):
        session = await require_session(request)
        require_csrf(request)
        panel.auth.delete_session(request.cookies.get(SESSION_COOKIE))
        audit.log(cfg.db_path, "logout", actor=f"ip={_client_ip(request)} session={session.session_id}")
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    # -- páginas ----------------------------------------------------------
    @app.get("/", dependencies=protected)
    async def index():
        return HTMLResponse(_render("index.html", {}))

    @app.get("/static/login.css")
    async def login_css():
        return _static_response("login.css", "text/css")

    @app.get("/static/app.css", dependencies=protected)
    async def app_css():
        return _static_response("app.css", "text/css")

    @app.get("/static/app.js", dependencies=protected)
    async def app_js():
        return _static_response("app.js", "application/javascript")

    # -- API --------------------------------------------------------------
    @app.get("/api/state", dependencies=protected)
    async def api_state():
        return JSONResponse(panel.build_state())

    @app.get("/api/audit", dependencies=protected)
    async def api_audit(limit: int = 200):
        return JSONResponse({"entries": audit.recent(cfg.db_path, limit)})

    def action_failed(exc: actions.ActionError) -> JSONResponse:
        return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)

    @app.post("/api/players/{steam64}/kick", dependencies=protected)
    async def api_kick(steam64: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        body = await _form_or_json(request)
        gstate = groups_source.read_groups(cfg.dayz.profile_dir)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            result = actions.kick_player(cfg, gstate, steam64, body.get("reason"), actor)
        except actions.ActionError as exc:
            return action_failed(exc)
        return JSONResponse({"ok": True, **result})

    @app.post("/api/players/{steam64}/reset", dependencies=protected)
    async def api_reset(steam64: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        body = await _form_or_json(request)
        gstate = groups_source.read_groups(cfg.dayz.profile_dir)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        confirm = body.get("confirm") is True or str(body.get("confirm", "")).lower() in ("true", "1", "on", "yes")
        adm_latest = panel.tailer.poll().latest
        try:
            result = actions.reset_character(cfg, gstate, steam64, actor, confirm, adm_latest=adm_latest)
        except actions.ActionError as exc:
            return action_failed(exc)
        return JSONResponse({"ok": True, **result})

    # -- bans (V1.6, SPEC §1) ---------------------------------------------
    @app.get("/api/bans", dependencies=protected)
    async def api_bans():
        gstate = groups_source.read_groups(cfg.dayz.profile_dir)
        try:
            result = actions.list_bans(cfg, gstate)
        except actions.ActionError as exc:
            return action_failed(exc)
        return JSONResponse({"ok": True, **result})

    @app.post("/api/players/{steam64}/ban", dependencies=protected)
    async def api_ban(steam64: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        body = await _form_or_json(request)
        gstate = groups_source.read_groups(cfg.dayz.profile_dir)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            result = actions.ban_player(
                cfg, gstate, steam64, body.get("minutes"), body.get("reason"), actor
            )
        except actions.ActionError as exc:
            return action_failed(exc)
        return JSONResponse({"ok": True, **result})

    @app.post("/api/bans/guid/{guid}/remove", dependencies=protected)
    async def api_unban(guid: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            result = actions.unban_guid(cfg, guid, actor)
        except actions.ActionError as exc:
            return action_failed(exc)
        return JSONResponse({"ok": True, **result})

    # -- mapa (V1.6, SPEC §2) ---------------------------------------------
    @app.get("/api/map", dependencies=protected)
    async def api_map():
        gstate = groups_source.read_groups(cfg.dayz.profile_dir)
        adm_state = panel.tailer.poll()
        rcon_players, rcon_error = panel.rcon_snapshot()
        online_guids = None if rcon_error else {player.guid.lower() for player in rcon_players}
        return JSONResponse(mapdata.build_map(cfg, gstate, adm_state.latest, online_guids))

    @app.get("/api/map/image", dependencies=protected)
    async def api_map_image():
        target = mapdata.image_target(cfg)
        if target is None:
            raise HTTPException(404, "no hay imagen de mapa configurada")
        path, media_type = target
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise HTTPException(404, f"no se puede leer la imagen del mapa: {exc}") from exc
        return Response(
            content=content,
            media_type=media_type,
            headers={"Cache-Control": "private, max-age=300"},
        )

    # -- órdenes panel -> mod (V1.5, docs/ADMIN-QUEUE.md) ------------------
    def order_error(message: str, status_code: int) -> JSONResponse:
        return JSONResponse({"ok": False, "error": message}, status_code=status_code)

    def enqueue_order(action: str, group: groups_source.Group, player_uid: str, request: Request, session: Any) -> JSONResponse:
        """Encuela (canal vivo), registra `pending` y audita. 202 o error."""
        channel = adminqueue.channel_status(cfg.dayz.profile_dir)
        if not channel["alive"]:
            return order_error(f"Canal de admin inactivo: {channel['reason']}", 503)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            order_id = adminqueue.enqueue(cfg.dayz.profile_dir, action, group.id, player_uid, actor)
        except adminqueue.AdminQueueError as exc:
            return order_error(f"no se puede encolar la orden: {exc}", 400)
        except OSError as exc:
            return order_error(f"no se puede encolar la orden: {exc}", 503)
        created = time.time()
        audit.create_order(cfg.db_path, order_id, action, group.id, player_uid, actor, created)
        orders.remember_poll_seconds(cfg, channel["poll_seconds"])
        target = group.id if not player_uid else f"{group.id}/{player_uid}"
        audit.log(
            cfg.db_path,
            action,
            actor,
            target=target,
            result="pending",
            detail=f"orden={order_id} encolada para el mod (grupo={group.name!r})",
        )
        return JSONResponse({"ok": True, "order_id": order_id}, status_code=202)

    def group_by_id(group_id: str) -> groups_source.Group | None:
        gstate = groups_source.read_groups(cfg.dayz.profile_dir)
        return next((item for item in gstate.groups if item.id == group_id), None)

    @app.post("/api/groups/{group_id}/dissolve", dependencies=protected)
    async def api_group_dissolve(group_id: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        body = await _form_or_json(request)
        group = group_by_id(group_id)
        if group is None:
            return order_error("grupo desconocido en groups.json", 404)
        confirm_name = body.get("confirm_name")
        if not isinstance(confirm_name, str) or confirm_name != group.name:
            return order_error("confirm_name no coincide con el nombre exacto del grupo", 400)
        return enqueue_order("dissolve_group", group, "", request, session)

    @app.post("/api/groups/{group_id}/members/{steam64}/remove", dependencies=protected)
    async def api_group_remove_member(group_id: str, steam64: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        await _form_or_json(request)
        try:
            steam = str(identity.normalize_steam64(steam64))
        except identity.IdentityError:
            return order_error("Steam64 inválido", 400)
        group = group_by_id(group_id)
        if group is None:
            return order_error("grupo desconocido en groups.json", 404)
        # El mod guarda el miembro por identity.GetPlainId() (Steam64) y RemoveMember
        # compara contra ese texto: se manda exactamente el m_PlayerUID de groups.json.
        member = next((item for item in group.members if item.uid == steam), None)
        if member is None:
            return order_error("ese jugador no es miembro de ese grupo", 404)
        return enqueue_order("remove_member", group, member.uid, request, session)

    @app.get("/api/orders/{order_id}", dependencies=protected)
    async def api_order(order_id: str):
        if not adminqueue.valid_id(order_id):
            return order_error("id de orden inválido", 400)
        row = orders.resolve_order(cfg, order_id)
        if row is None:
            return order_error("orden desconocida", 404)
        return JSONResponse({"ok": True, **row})

    # -- inventario (V2a, docs/SPEC-V2.md §1.1 y §2) -----------------------
    @app.post("/api/players/{steam64}/inventory/snapshot", dependencies=protected)
    async def api_inventory_snapshot(steam64: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        await _form_or_json(request)
        try:
            steam = str(identity.normalize_steam64(steam64))
        except identity.IdentityError:
            return order_error("Steam64 inválido", 400)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            order_id, _channel = inventory.start_snapshot(cfg, steam, actor)
        except inventory.InventoryError as exc:
            return order_error(exc.detail, exc.status_code)
        row, doc = await inventory.await_result(cfg, order_id)
        status_code, body = inventory.complete(cfg, order_id, row, doc)
        if not body.get("ok"):
            body.setdefault("error", body.get("detail") or "sin resultado del mod")
        return JSONResponse(body, status_code=status_code)

    # -- inventario: edición (V2b, docs/SPEC-V2.md §1.2-§1.5 y §2) ---------
    def _inventory_steam(steam64: str) -> str | None:
        try:
            return str(identity.normalize_steam64(steam64))
        except identity.IdentityError:
            return None

    def _edit_response(result: tuple[int, dict[str, Any]]) -> JSONResponse:
        status_code, body = result
        if not body.get("ok"):
            body.setdefault("error", body.get("detail") or "sin resultado del mod")
        return JSONResponse(body, status_code=status_code)

    @app.post("/api/players/{steam64}/inventory/remove", dependencies=protected)
    async def api_inventory_remove(steam64: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        body = await _form_or_json(request)
        steam = _inventory_steam(steam64)
        if steam is None:
            return order_error("Steam64 inválido", 400)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            inventory.check_confirm(body)
            item_type = inventory.request_type(body.get("type"))
            has_net = body.get("net") is not None
            has_path = body.get("path") is not None
            if has_net == has_path:
                raise inventory.InventoryError(
                    "se espera 'net' o 'path' (exactamente uno)", 400
                )
            net = inventory.request_net(body.get("net")) if has_net else None
            path = inventory.request_path(body.get("path")) if has_path else None
            args: dict[str, Any] = {"type": item_type}
            if net is not None:
                args["net"] = net
            else:
                args["path"] = path
            order_id, _channel = inventory.start_edit(
                cfg,
                steam,
                actor,
                inventory.REMOVE_ACTION,
                args,
                item_type=item_type,
                net=net,
                item_path=path,
            )
        except inventory.InventoryError as exc:
            return order_error(exc.detail, exc.status_code)
        row, doc = await inventory.await_result(cfg, order_id)
        return _edit_response(inventory.complete_edit(cfg, order_id, row, doc))

    @app.post("/api/players/{steam64}/inventory/add", dependencies=protected)
    async def api_inventory_add(steam64: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        body = await _form_or_json(request)
        steam = _inventory_steam(steam64)
        if steam is None:
            return order_error("Steam64 inválido", 400)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            inventory.check_confirm(body)
            item_type = inventory.request_type(body.get("type"))
            parent_net = (
                inventory.request_net(body["parent_net"])
                if body.get("parent_net") is not None
                else None
            )
            parent_path = (
                inventory.request_path(body["parent_path"])
                if body.get("parent_path") is not None
                else None
            )
            if parent_net is not None and parent_path is not None:
                raise inventory.InventoryError(
                    "'parent_net' y 'parent_path' no pueden ir juntos", 400
                )
            quantity = inventory.request_quantity(body.get("quantity"))
            args: dict[str, Any] = {
                "type": item_type,
                "parent_net": parent_net,
                "parent_path": parent_path,
                "quantity": quantity,
            }
            order_id, _channel = inventory.start_edit(
                cfg,
                steam,
                actor,
                inventory.ADD_ACTION,
                args,
                item_type=item_type,
                net=parent_net,
                item_path=parent_path,
            )
        except inventory.InventoryError as exc:
            return order_error(exc.detail, exc.status_code)
        row, doc = await inventory.await_result(cfg, order_id)
        return _edit_response(inventory.complete_edit(cfg, order_id, row, doc))

    @app.post(
        "/api/players/{steam64}/inventory/pending/{order_id}/cancel", dependencies=protected
    )
    async def api_inventory_cancel(steam64: str, order_id: str, request: Request):
        session = await require_session(request)
        require_csrf(request)
        body = await _form_or_json(request)
        steam = _inventory_steam(steam64)
        if steam is None:
            return order_error("Steam64 inválido", 400)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            inventory.check_confirm(body)
        except inventory.InventoryError as exc:
            return order_error(exc.detail, exc.status_code)
        if not adminqueue.valid_id(order_id):
            return order_error("id de orden inválido", 400)
        pending = audit.get_order(cfg.db_path, order_id)
        if (
            pending is None
            or pending["player_uid"] != steam
            or pending["status"] != orders.QUEUED
            or pending["action"] not in inventory.EDIT_ACTIONS
        ):
            return order_error("orden pendiente desconocida para ese jugador", 404)
        try:
            cancel_id = inventory.start_cancel(cfg, steam, order_id, actor)
        except inventory.InventoryError as exc:
            return order_error(exc.detail, exc.status_code)
        return JSONResponse(
            {
                "ok": True,
                "pending": True,
                "result": orders.QUEUED,
                "id": order_id,
                "cancel_order_id": cancel_id,
            },
            status_code=202,
        )

    @app.get("/api/players/{steam64}/inventory/pending", dependencies=protected)
    async def api_inventory_pending(steam64: str):
        steam = _inventory_steam(steam64)
        if steam is None:
            return order_error("Steam64 inválido", 400)
        items = inventory.pending_orders(cfg, steam)
        return JSONResponse({"ok": True, "pending": items, "count": len(items)})

    @app.get("/api/inventory/classes", dependencies=protected)
    async def api_inventory_classes(q: str = ""):
        return JSONResponse(typesxml.list_classes(cfg, q))

    # -- incidencias (V2c, docs/SPEC-V2.md §3 y §4) ------------------------
    @app.get("/api/incidents", dependencies=protected)
    async def api_incidents(state: str = "open", severity: str | None = None, limit: int = 200):
        state = (state or "open").strip().lower()
        if state not in incidents.STATE_VALUES:
            return order_error(
                f"state inválido: {state!r} (usa {', '.join(incidents.STATE_VALUES)})", 400
            )
        if severity is not None:
            severity = severity.strip().lower() or None
        if severity is not None and severity not in incidents.SEVERITY_VALUES:
            return order_error(
                f"severity inválida: {severity!r} (usa "
                f"{', '.join(incidents.SEVERITY_VALUES)})",
                400,
            )
        body = panel.incidents.snapshot(state=state, severity=severity, limit=limit)
        return JSONResponse(body)

    @app.post("/api/incidents/{incident_id}/seen", dependencies=protected)
    async def api_incident_seen(incident_id: int, request: Request):
        session = await require_session(request)
        require_csrf(request)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            incident = incidents.mark_seen(cfg, incident_id, actor)
        except incidents.IncidentsError as exc:
            return order_error(exc.detail, exc.status_code)
        return JSONResponse({"ok": True, "incident": incident})

    @app.post("/api/incidents/{incident_id}/close", dependencies=protected)
    async def api_incident_close(incident_id: int, request: Request):
        session = await require_session(request)
        require_csrf(request)
        body = await _form_or_json(request)
        actor = f"ip={_client_ip(request)} session={session.session_id}"
        try:
            incident = incidents.close(cfg, incident_id, body, actor)
        except incidents.IncidentsError as exc:
            return order_error(exc.detail, exc.status_code)
        return JSONResponse({"ok": True, "incident": incident})

    def _static_response(name: str, media_type: str) -> Response:
        path = STATIC_DIR / name
        if not path.is_file():
            raise HTTPException(404, "no encontrado")
        return Response(
            content=path.read_bytes(),
            media_type=media_type,
            headers={"Cache-Control": "no-store"},
        )

    bad = unprotected_routes(app)
    if bad:  # fail-closed en el propio arranque del objeto app
        raise RuntimeError(f"rutas sin auth fuera de la lista blanca: {bad}")

    return app
