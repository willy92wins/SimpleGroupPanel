"""Aplicación FastAPI: estado en proceso, lifespan, middleware y ensamblado de routers.

Las rutas viven en `sgpanel/routes/` (una por área) y las dependencias comunes en
`sgpanel/deps.py`; aquí solo queda el estado (`Panel`), el `lifespan`, el
middleware de cabeceras, la lista blanca y la comprobación de arranque
(SPEC-V3 §7).
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import threading
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.routing import APIRoute

from . import audit, identity, incidents, inventory, routes, tls
from .auth import AuthService, new_csrf_token
from .config import Config
from .deps import CSRF_COOKIE, POLICY_DEPENDENCIES, AuthRequired
from .rcon import RconClient, RconError
from .sources import adm as adm_source
from .sources import events as events_source
from .sources import groups as groups_source
from .sources import adminqueue, modconfig, playersdb, vehicles

# Única lista blanca: login (sin sesión posible) y su CSS. Todo lo demás exige sesión.
WHITELIST: set[tuple[str, str]] = {
    ("/login", "GET"),
    ("/login", "POST"),
    # V3 §7: login con Steam y acceso de emergencia (públicas por diseño).
    ("/auth/steam", "GET"),
    ("/auth/steam/return", "GET"),
    ("/auth/emergency", "GET"),
}
WHITELIST_PREFIXES: tuple[str, ...] = ("/static/login",)

RCON_TTL_OK = 10.0
RCON_TTL_ERROR = 5.0


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def _is_whitelisted(path: str, method: str) -> bool:
    return (path, method.upper()) in WHITELIST or path.startswith(WHITELIST_PREFIXES)


def _dependency_names(route: APIRoute) -> set[str]:
    names: set[str] = set()
    for dependency in route.dependant.dependencies:
        if dependency.call is not None:
            names.add(getattr(dependency.call, "__name__", ""))
    return names


def is_route_protected(route: APIRoute) -> bool:
    return bool(_dependency_names(route) & POLICY_DEPENDENCIES)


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
    # Estado que leen los routers a través de `sgpanel/deps.py`.
    app.state.panel = panel
    app.state.config = cfg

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

    # Rutas: un router por área (`sgpanel/routes/`), en el orden de `ALL_ROUTERS`.
    #
    # Se aplanan las rutas en vez de usar `include_router`: el FastAPI de este
    # proyecto difiere la inclusión en envoltorios (`_IncludedRouter`) que no son
    # `APIRoute`, y entonces `unprotected_routes` —la comprobación fail-closed de
    # abajo— no vería las rutas incluidas y el arranque dejaría de detectar una
    # ruta sin `require_session`. `APIRouter` ya ha aplicado su prefijo y sus
    # dependencias al construir cada `APIRoute`, así que aplanar es equivalente a
    # lo que hacía `include_router` (que también solo copiaba las `APIRoute`).
    for router in routes.ALL_ROUTERS:
        for route in router.routes:
            app.router.routes.append(route)

    bad = unprotected_routes(app)
    if bad:  # fail-closed en el propio arranque del objeto app
        raise RuntimeError(f"rutas sin auth fuera de la lista blanca: {bad}")

    return app
