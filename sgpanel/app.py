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
import logging
import sqlite3
import threading
import time
import types
from typing import Any, Callable, Iterable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from . import (
    audit,
    background,
    identity,
    identitymap,
    incidents,
    inventory,
    names,
    netguard,
    routes,
    sessions,
    steam_openid,
    tls,
    users,
    v3ingest,
)
from .auth import AuthService, new_csrf_token
from .config import Config
from .deps import CSRF_COOKIE, POLICY_DEPENDENCIES, AuthRequired, revoke_emergency_sessions
from .rcon import RconClient, RconError
from .routes.serverlog import router as serverlog_router
from .sources import adm as adm_source
from .sources import admstore
from .sources import events as events_source
from .sources import groups as groups_source
from .sources import heartbeat
from .sources import serverlog as serverlog_source
from .sources import slplayers
from .sources import storagecounts
from .sources import inventorysource, mapdata, modconfig, playersdb, vehicles


# Única lista blanca: login (sin sesión posible) y su CSS. Todo lo demás exige sesión.
WHITELIST: set[tuple[str, str]] = {
    ("/login", "GET"),
    # Icono de la pestaña: también en la página de entrada.
    ("/static/favicon.svg", "GET"),
    ("/login", "POST"),
    # V3 §7: login con Steam y acceso de emergencia (públicas por diseño).
    ("/auth/steam", "GET"),
    ("/auth/steam/return", "GET"),
    ("/auth/emergency", "GET"),
}
WHITELIST_PREFIXES: tuple[str, ...] = ("/static/login",)

RCON_TTL_OK = 10.0
RCON_TTL_ERROR = 5.0

#: Clave de `kv` con el último día (UTC, entero) en que se purgó la auditoría (§6).
PURGE_STATE_KEY = "audit_purge_day"

#: Rutas con su propio límite de peticiones (§11): `POST /login`, `/auth/steam*`, `/auth/emergency`.
LOGIN_PATHS: tuple[str, ...] = ("/login", "/auth/emergency")
LOGIN_PREFIXES: tuple[str, ...] = ("/auth/steam",)

#: Vida de la caché de nombres DayZ (`Panel.dayz_names`). Son `groups.json` y el
#: ADM ya leídos: el panel los sondea igual; esto solo evita releerlos en cada
#: petición que necesita el nombre de una persona (BRIEF H1 §1).
DAYZ_NAMES_TTL = 5.0


def _is_login_path(path: str) -> bool:
    return path in LOGIN_PATHS or path.startswith(LOGIN_PREFIXES)


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def _iso_utc(stamp: float | None) -> str | None:
    """Epoch -> `2026-12-10T12:03:26Z`; None si no hay hora."""
    if stamp is None:
        return None
    return dt.datetime.fromtimestamp(float(stamp), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_whitelisted(
    path: str,
    method: str,
    whitelist: set[tuple[str, str]] | frozenset[tuple[str, str]] | None = None,
    prefixes: tuple[str, ...] | None = None,
) -> bool:
    entries = WHITELIST if whitelist is None else whitelist
    allowed_prefixes = WHITELIST_PREFIXES if prefixes is None else prefixes
    return (path, method.upper()) in entries or path.startswith(allowed_prefixes)


def _dependency_names(route: APIRoute) -> set[str]:
    names: set[str] = set()
    for dependency in route.dependant.dependencies:
        if dependency.call is not None:
            names.add(getattr(dependency.call, "__name__", ""))
    return names


def is_route_protected(route: APIRoute) -> bool:
    return bool(_dependency_names(route) & POLICY_DEPENDENCIES)


def unprotected_routes(
    app: FastAPI,
    *,
    whitelist: set[tuple[str, str]] | frozenset[tuple[str, str]] | None = None,
    prefixes: tuple[str, ...] | None = None,
) -> list[tuple[str, str]]:
    """Rutas fuera de la lista blanca que no exigen `require_session`.

    En modo central se le pasa la lista blanca ampliada con `/agent/v1/*` (esas
    rutas se protegen con el Bearer, no con sesión).
    """
    found: list[tuple[str, str]] = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods or ()):
            if _is_whitelisted(route.path, method, whitelist, prefixes):
                continue
            if not is_route_protected(route):
                found.append((method, route.path))
    return found


async def _reject(send, scope, receive, status: int, detail: str) -> None:
    """Respuesta mínima del middleware de red (no pasa por los routers)."""
    response = JSONResponse({"detail": detail}, status_code=status)
    await response(scope, receive, send)


# Hallazgo 14 de Sol: un cuerpo de pocos bytes enviado muy despacio no retiene la petición.
BODY_READ_TIMEOUT_SECONDS = 30.0


async def _read_body(receive, limit: int) -> tuple[bytes, bool, bool]:
    """Lee el cuerpo por trozos y corta en cuanto pasa de `limit` (SPEC-V3 §11).

    Devuelve `(cuerpo, pasado_de_tamaño, desconectado)`. Se lee en streaming: un cuerpo de 1 GB no se
    carga para responder 413, se abandona en el trozo que cruza el límite.

    Revisión de Sol R2 (P2): si el cliente se desconecta a mitad, el cuerpo que quedó es un prefijo
    y NO vale como petición completa; se señala con `desconectado` para que `NetGate` no llame al
    router. Antes se entregaba el fragmento acumulado como si estuviera entero.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return b"", False, True
        if message["type"] != "http.request":
            # Único otro evento del protocolo mínimo: sin cuerpo fiable no hay petición.
            return b"", False, True
        chunk = message.get("body", b"") or b""
        total += len(chunk)
        if total > limit:
            return b"", True, False
        chunks.append(chunk)
        if not message.get("more_body", False):
            break
    return b"".join(chunks), False, False


class NetGate:
    """Middleware de red de SPEC-V3 §11 y §13: IP real, límites por IP y tamaño del cuerpo.

    ASGI puro (no `BaseHTTPMiddleware`): así controla el `receive` y puede cortar un cuerpo
    grande sin leerlo entero. Es el middleware **más externo** (se añade el último), de modo que
    el límite y el 429 se aplican antes de tocar la base de datos o los ficheros del mod.

    - IP: `netguard.client_ip(peer, X-Forwarded-For, trusted_proxies)`; queda en
      `request.state.client_ip` para que `deps.client_ip` la use.
    - Límite por IP (`ratelimit.per_ip_per_minute`) y otro para `/login`, `/auth/steam*` y
      `/auth/emergency` (`ratelimit.login_per_ip_per_minute`) → 429 `{"detail": ...}`.
      El límite por Steam64 (§11) lo aplica `deps._steam_principal`, que es donde ya se conoce
      el Steam64 autenticado; aquí no se validaría la cookie dos veces por petición.
    - Cuerpo mayor que `netguard.MAX_BODY_BYTES` → 413.
    - En modo `steam`, subidas con el cuerpo pendiente por IP
      (`netguard.MAX_PENDING_BODIES_PER_IP`, 4) → 429 la que sobra. Revisión de Sol R2 (P0):
      sustituye al cupo global de Uvicorn, que dejaba al panel en 503 a merced de una sola IP.
      El cupo se libera al terminar la lectura, no al responder.
    - Con la respuesta ya enviada, guarda a qué hora se vio cada sesión (`_store_seen`).

    En modo `password` (compatibilidad V2) solo se resuelve la IP y se aplica el tope de cuerpo:
    la V2 no tenía límite de peticiones y su comportamiento no cambia (el cupo de subidas
    pendientes es de la exposición nueva detrás de Caddy).
    """

    def __init__(
        self,
        app,
        cfg: Config,
        clock: Callable[[], float],
        limiter_ip: netguard.RateLimiter,
        limiter_login: netguard.RateLimiter,
        max_body_bytes: int = netguard.MAX_BODY_BYTES,
        body_limit_overrides: dict[str, int] | None = None,
    ) -> None:
        self.app = app
        self.cfg = cfg
        self.clock = clock
        self.limiter_ip = limiter_ip
        self.limiter_login = limiter_login
        # Panel 2.0 (F1): el central acepta cuerpos de agente de hasta 4 MiB; el
        # panel 1.x mantiene su tope (64 KiB). Algunas rutas concretas (la foto de
        # un agente, publicar en la red social) tienen un tope mayor por ruta.
        self.max_body_bytes = int(max_body_bytes)
        self.body_limit_overrides = {
            str(path): int(limit) for path, limit in (body_limit_overrides or {}).items()
        }
        self.enforce_rate = cfg.auth_mode == "steam"
        # Subidas con el cuerpo pendiente, por IP. Vive en el bucle de eventos (mismo hilo).
        self._pending_bodies: dict[str, int] = {}
        # Sesiones vistas con la hora por guardar, y si ya se están guardando. También en el bucle.
        self._seen: dict[str, float] = {}
        self._storing_seen = False

    @staticmethod
    def _carries_body(method: str, headers: Headers) -> bool:
        """¿La petición puede tener un cuerpo pendiente? (para el cupo por IP)."""
        if method.upper() in ("POST", "PUT", "PATCH"):
            return True
        declared = headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > 0:
            return True
        return "chunked" in (headers.get("transfer-encoding") or "").lower()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        peer = (scope.get("client") or ("", 0))[0]
        ip = netguard.client_ip(peer, headers.get("x-forwarded-for"), self.cfg.server.trusted_proxies)
        scope.setdefault("state", {}).update(client_ip=ip, body=b"")

        if self.enforce_rate:
            stamp = self.clock()
            if not self.limiter_ip.allow(ip, stamp):
                await _reject(send, scope, receive, 429, "demasiadas peticiones")
                return
            if _is_login_path(scope.get("path", "")) and not self.limiter_login.allow(ip, stamp):
                await _reject(send, scope, receive, 429, "demasiadas peticiones")
                return

        declared = headers.get("content-length")
        body_limit = self.body_limit_overrides.get(
            scope.get("path", ""), self.max_body_bytes
        )
        if declared and declared.isdigit() and int(declared) > body_limit:
            await _reject(send, scope, receive, 413, "cuerpo demasiado grande")
            return

        # Sin cuerpo no hay nada que medir: el `receive` original se deja en pie.
        # Con un `replay` de una sola lectura, Starlette tomaba la segunda
        # llamada como `http.disconnect` y cortaba cualquier
        # `StreamingResponse` (la descarga de Chatty) tras el primer trozo.
        if not self._carries_body(scope.get("method", ""), headers):
            await self._serve(scope, receive, send)
            return

        # Revisión de Sol R2 (P0): cupo POR IP de lecturas de cuerpo pendientes. Una IP sin
        # cuenta no puede retener más de `MAX_PENDING_BODIES_PER_IP` subidas lentas ni agotar
        # un cupo común: la que sobra recibe 429 al momento y el resto del panel sigue vivo.
        pending = self.enforce_rate and self._carries_body(scope.get("method", ""), headers)
        if pending:
            active = self._pending_bodies.get(ip, 0)
            if active >= netguard.MAX_PENDING_BODIES_PER_IP:
                await _reject(send, scope, receive, 429, "demasiadas subidas en curso")
                return
            self._pending_bodies[ip] = active + 1

        try:
            body, too_big, disconnected = await asyncio.wait_for(
                _read_body(receive, body_limit), BODY_READ_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError:
            await _reject(send, scope, receive, 408, "el cuerpo de la petición tardó demasiado")
            return
        finally:
            if pending:
                left = self._pending_bodies.get(ip, 1) - 1
                if left > 0:
                    self._pending_bodies[ip] = left
                else:
                    self._pending_bodies.pop(ip, None)

        if disconnected:
            # El cliente se fue a mitad del cuerpo: no se entrega un prefijo al router.
            return
        if too_big:
            await _reject(send, scope, receive, 413, "cuerpo demasiado grande")
            return

        scope["state"]["body"] = body  # para `deps.form_or_json`, que no puede esperar a leerlo
        delivered = False

        async def replay():
            nonlocal delivered
            if delivered:
                return {"type": "http.disconnect"}
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self._serve(scope, replay, send)

    async def _serve(self, scope, receive, send) -> None:
        """La petición y, cuando el cliente ya tiene su respuesta, la hora a la que se vio su sesión.

        `deps._steam_principal` apunta la sesión en `request.state.seen_sessions`. Guardar su hora
        escribe en la base y puede esperar al disco; aquí ya no hace esperar a nadie. La petición no
        se da por acabada hasta entonces, así que el apagado también espera a que quede guardada.
        """
        seen: set[str] = set()
        scope["state"]["seen_sessions"] = seen
        try:
            await self.app(scope, receive, send)
        finally:
            # La hora de acabar: con la de empezar, una descarga lenta dejaría `last_seen` más viejo
            # de lo que ya lo guardaron otras peticiones.
            self._seen.update(dict.fromkeys(seen, self.clock()))
            if self._seen and not self._storing_seen:
                await self._store_seen()

    async def _store_seen(self) -> None:
        """Guarda lo apuntado por turnos: con el disco parado espera un hilo, no uno por petición."""
        self._storing_seen = True
        try:
            while self._seen:
                seen, self._seen = self._seen, {}
                await run_in_threadpool(sessions.store_seen, self.cfg.db_path, seen)
        finally:
            self._storing_seen = False


class Panel:
    """Estado en proceso: caché de RCon, tailer del ADM y servicios."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        cfg.ensure_dirs()
        audit.init_db(cfg.db_path)
        self.auth = AuthService(cfg.db_path, cfg.auth)
        # Registro de eventos del servidor (BRIEF h2-events): anillo en memoria que se
        # alimenta del mismo sondeo del `.ADM` (nada de una segunda lectura del fichero).
        # La zona la fija `[dayz] adm_timezone`: DayZ escribe el ADM en hora local.
        self.adm_zone = adm_source.zone_for(cfg)
        self.serverlog = serverlog_source.ServerLog(zone=self.adm_zone)
        self.tailer = adm_source.AdmTailer(
            cfg.dayz.profile_dir,
            cfg.dayz.adm_glob,
            raw_sink=self._feed_serverlog,
            zone=self.adm_zone,
        )
        # Al arrancar se rellena con el ADM actual: el primer sondeo lee el fichero
        # entero (el anillo se queda con los últimos `ServerLog.capacity`).
        self.tailer.poll()
        self._rcon_lock = threading.Lock()
        self._rcon_cache: tuple[float, list[Any], str] | None = None
        # V2c: ingesta del registro de eventos y motor de reglas (§3 y §4).
        self.events = events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path)
        # V3 §9 y §10 (solo modo steam): un tailer propio para el ADM persistido, sin offset en la BD,
        # para no repartirse los eventos nuevos con el tailer de V2 (la ingesta es idempotente por clave).
        self.v3_tailer = (
            adm_source.AdmTailer(
                cfg.dayz.profile_dir, cfg.dayz.adm_glob, zone=self.adm_zone
            )
            if cfg.auth_mode == "steam"
            else None
        )
        self.adm_health: dict[str, Any] = {}
        self.incidents = incidents.Engine(
            cfg,
            events=self.events,
            rcon=self.rcon_snapshot,
            groups_reader=lambda: groups_source.read_server_groups(cfg),
            conflict_source=self.conflict_inputs if self.v3_tailer is not None else None,
        )
        # Caché de `dayz_names()` (steam64 -> nombre DayZ): (instante monotónico, mapa).
        self._dayz_cache: tuple[float, dict[str, str]] | None = None
        self.fingerprint = self._fingerprint()

    def conflict_inputs(self, now: float) -> incidents.ConflictInputs:
        """Un ciclo V3: persiste el ADM, alimenta `uid_map` y arma las fuentes de §10."""
        cfg = self.cfg
        db = cfg.db_path
        health = v3ingest.ingest_cycle(cfg, db, self.v3_tailer, now)
        self.adm_health = health
        try:
            v3ingest.feed_identity(cfg, db, now)
        except Exception:
            pass  # la identidad es un extra: no tumba la regla
        live = incidents.live_panel_sessions(cfg, now)
        steam64s = {s.steam64 for s in live if getattr(s, "steam64", "")}
        # BRIEF H5 §3: las alternativas declaradas cuentan como la cuenta del
        # panel. Sus GUID/UID también hay que traducirlos, o la fuente no las
        # vería jugando; `link_map` va en una sola lectura para todo el ciclo.
        # Si esa lectura falla, la excepción sube y el ciclo no se evalúa (una
        # lectura rota no es «sin alternativas»: no se cierran episodios a ciegas).
        links = users.link_map(db)

        def linked(steam64: str) -> frozenset[str]:
            return links.get(str(steam64), frozenset())

        steam64s |= {alt for account in steam64s for alt in linked(account)}
        players, rcon_error = self.rcon_snapshot()
        online_rcon = incidents.rcon_online_steam64(
            steam64s, None if rcon_error else [player.guid for player in players]
        )
        generation = health.get("generation") or ""
        adm_ok = health.get("status") in ("ok", "stale") and bool(generation)
        online_adm = incidents.adm_online_steam64(
            steam64s, admstore.online_uids(db, generation) if adm_ok else None
        )
        return incidents.ConflictInputs(
            sessions=live,
            online_rcon=online_rcon,
            online_adm=online_adm,
            perms_of=lambda steam64: users.grants_of(db, steam64),
            owners=frozenset(cfg.auth.owner_steam64),
            health={"rcon": "error" if rcon_error else "ok", "adm": str(health.get("status") or "error")},
            linked=linked,
        )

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

    def online_guids(self) -> set[str] | None:
        """GUIDs BattlEye de los conectados; `None` si no se puede saber.

        RCon manda; si falla y el mod escribe `players.json` fresco, se calculan
        los GUID desde su Steam64 (misma hipótesis Steam64→GUID que el resto del
        panel). Sin ninguna de las dos fuentes, `None` («sin confirmar»).
        """
        players, error = self.rcon_snapshot()
        if not error:
            return {player.guid.lower() for player in players}
        hstate = heartbeat.read_heartbeat(self.cfg.dayz.profile_dir)
        slstate = slplayers.read_slplayers(self.cfg.dayz.profile_dir, interval_s=hstate.interval_s)
        if not slstate.ok:
            return None
        guids: set[str] = set()
        for steam in slstate.connected_steam64():
            try:
                guids.add(identity.steam64_to_guid(steam))
            except identity.IdentityError:
                continue
        return guids

    def evaluate_incidents(self, now: float | None = None) -> dict[str, Any]:
        """Un ciclo de ingesta + reglas (lo llama el lifespan y los tests)."""
        return self.incidents.evaluate(now)

    # -- mantenimiento de V3 (§5 y §6) -------------------------------------
    def sweep_sessions(self, now: float) -> list[tuple[str, str, float]]:
        """Barrido de sesiones vencidas. En modo `password` no hay tabla de V3: no hace nada."""
        cfg = self.cfg
        if cfg.auth_mode != "steam":
            return []
        return sessions.sweep(
            cfg.db_path,
            float(now),
            float(cfg.auth.idle_minutes) * 60.0,
            float(cfg.auth.absolute_hours) * 3600.0,
            audit.writer,
        )

    def maintenance(self, now: float) -> dict[str, Any]:
        """Un ciclo del barrido: sesiones vencidas y purga diaria de la auditoría (§5 y §6).

        La purga se hace una vez por día UTC; el día queda en `kv` para que un reinicio no la
        repita. `now` es inyectable (lifespan, tests) y nunca se usa `time.time()` aquí.
        """
        cfg = self.cfg
        closed = self.sweep_sessions(now)
        purged = 0
        if cfg.auth_mode == "steam":
            day = str(int(float(now) // 86400.0))
            if audit.get_state(cfg.db_path, PURGE_STATE_KEY, "") != day:
                purged = audit.purge_older_than(cfg.db_path, cfg.audit.retention_days, float(now))
                audit.set_state(cfg.db_path, PURGE_STATE_KEY, day)
        return {"closed": closed, "purged": purged}

    # -- nombres de las personas (BRIEF H1, H3) ----------------------------
    def steam_profiles(self) -> dict[str, dict]:
        """`steam64 -> {"name", "avatar_url"}` de lo que guardó el login/refresco.

        `users.name` es el nombre de Steam y `users.avatar_url` su foto (BRIEF
        H3). En modo `password` la tabla `users` no existe: se devuelve vacío en
        vez de romper el estado (que también sirve ahí).
        """
        try:
            records = users.list_users(self.cfg.db_path)
        except sqlite3.OperationalError:
            return {}
        return {
            str(record["steam64"]): {
                "name": str(record["name"] or ""),
                "avatar_url": str(record["avatar_url"] or ""),
            }
            for record in records
        }

    def steam_names(self) -> dict[str, str]:
        """`steam64 -> nombre de Steam` que guardó el login (`users.name`)."""
        return {steam: item["name"] for steam, item in self.steam_profiles().items()}

    @staticmethod
    def dayz_by_steam(
        gstate: groups_source.GroupsState,
        adm_state: adm_source.AdmState,
        steam64s: Iterable[str],
    ) -> dict[str, str]:
        """`steam64 -> nombre DayZ` con lo **ya leído**: grupo primero, si no el último ADM.

        Puro a propósito: no toca ficheros ni BD, para que `build_state` (que ya
        tiene grupos, ADM y miembros) y `dayz_names()` (que los lee) compartan la
        misma regla sin duplicar lecturas. El uid del ADM se cruza con el Steam64
        por `identity.steam64_to_uid`, igual que `build_state`.
        """
        names_by_steam: dict[str, str] = {}
        for group in gstate.groups:
            for member in group.members:
                if member.uid and member.name:
                    names_by_steam.setdefault(member.uid, member.name)
        by_uid: dict[str, str] = {}
        for steam in steam64s:
            try:
                by_uid.setdefault(identity.steam64_to_uid(steam), str(steam))
            except identity.IdentityError:
                continue
        for uid, event in adm_state.latest.items():
            steam = by_uid.get(uid)
            if steam and not names_by_steam.get(steam) and event.name:
                names_by_steam[steam] = event.name
        return names_by_steam

    def dayz_names(self) -> dict[str, str]:
        """`steam64 -> nombre DayZ`: el de `groups.json` y, si no hay, el del ADM.

        Es lo que consumen las rutas (`names.dayz_names_of`) para poner el
        nombre de DayZ por delante del de Steam. Lee las mismas fuentes que
        `build_state` (`groups_source.read_groups` y `self.tailer.poll`) y guarda
        el resultado `DAYZ_NAMES_TTL` segundos: un sondeo del frontend no
        relée `groups.json` una vez por jugador. Los Steam64 candidatos son los
        de los grupos y los de las cuentas del panel (una cuenta sin grupo
        también tiene nombre en el ADM).
        """
        cached = self._dayz_cache
        if cached is not None and time.monotonic() - cached[0] < DAYZ_NAMES_TTL:
            return dict(cached[1])
        gstate = groups_source.read_server_groups(self.cfg)
        adm_state = self.tailer.poll()
        candidates = {
            member.uid for group in gstate.groups for member in group.members if member.uid
        }
        candidates.update(self.steam_names())
        computed = self.dayz_by_steam(gstate, adm_state, candidates)
        self._dayz_cache = (time.monotonic(), dict(computed))
        return computed

    # -- estado -----------------------------------------------------------
    def build_state(self) -> dict[str, Any]:
        cfg = self.cfg
        gstate = groups_source.read_server_groups(cfg)
        vstate = vehicles.read_vehicles(cfg.vehicles_path)
        modcfg = modconfig.read_mod_config(cfg.mod_config_path)
        hstate = heartbeat.read_heartbeat(cfg.dayz.profile_dir)
        # Jugadores e identidades del mod (BRIEF §2): sin los ficheros (mod viejo)
        # el estado queda `missing` y todo sigue por RCon/latido.
        slstate = slplayers.read_slplayers(cfg.dayz.profile_dir, interval_s=hstate.interval_s)
        world_size, world_warning = mapdata.resolve_world_size(cfg, hstate.world)
        sstate = storagecounts.read_storage_counts(
            cfg.dayz.profile_dir,
            known_groups={group.id: group.name for group in gstate.groups},
        )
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
        # Fuentes de «conectados» (contrato del mod): `players.json` fresco manda
        # sobre RCon; sin él, RCon; y si RCon tampoco da datos, el latido
        # (`identities`) solo para el total.
        connected = slstate.ok
        connected_steam = slstate.connected_steam64() if connected else set()
        connected_uids = slstate.connected_uids() if connected else set()
        identity_steam = slstate.steam_by_uid()
        identity_names = slstate.name_by_uid()
        if connected:
            online_count = len(slstate.players)
            online_source = "slplayers"
        elif not rcon_error and rcon_players:
            online_count = len(rcon_players)
            online_source = "rcon"
        elif hstate.identities:
            # RCon caído **o** diciendo «0 jugadores» con gente en el latido: el
            # total sale del latido y la lista queda «sin confirmar» (BRIEF §2).
            online_count = hstate.identities
            online_source = "heartbeat"
        elif not rcon_error:
            online_count = 0
            online_source = "rcon"
        else:
            online_count = 0
            online_source = ""

        matched = sum(1 for player in rcon_players if player.guid.lower() in guid_to_steam)
        if rcon_error and not connected:
            identity_text = (
                "sin confirmar: RCon caído y sin players.json fresco "
                f"(en línea según el latido: {online_count})"
                if online_source == "heartbeat"
                else "RCon caído: no se pueden cruzar identidades"
            )
            identity_ok: bool | None = None
        elif rcon_error:
            identity_ok = None
            identity_text = f"conectados de players.json: {online_count} (RCon caído)"
        elif rcon_players:
            identity_ok = matched == len(rcon_players)
            identity_text = f"identidades BE: {matched}/{len(rcon_players)} cuadran"
        elif online_source == "heartbeat":
            identity_ok = None
            identity_text = (
                "sin confirmar: RCon no da jugadores "
                f"(en línea según el latido: {online_count})"
            )
        else:
            identity_ok = None
            identity_text = "identidades BE: sin jugadores online"
            if connected:
                identity_text += f" (players.json: {online_count})"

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
                    # Los miembros de un grupo ya están en `entries`. El Steam64 de los demás
                    # sale de `identities.json` (mod): así un servidor sin SimpleGroup deja de
                    # tener personajes sin identificar (BRIEF §2).
                    "steam64": identity_steam.get(uid, ""),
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
                    "steam64": identity_steam.get(uid, ""),
                    "name": "",
                    "group_id": "",
                    "group_name": "",
                    "role": "",
                    "join_uptime_ms": None,
                    "alive": None,
                    "in_players_db": False,
                },
            )
            # Prioridad del contrato: grupo, después `identities.json`, después ADM.
            if not entry["name"] and entry["uid"]:
                entry["name"] = identity_names.get(entry["uid"], "")
            if not entry["name"]:
                entry["name"] = event.name
            entry["adm_name"] = event.name
        # Un personaje que solo aparece en `identities.json` (todavía sin fila en
        # `players.db` ni evento ADM) también tiene nombre.
        if identity_names:
            for uid, entry in entries.items():
                if not entry["name"] and uid:
                    entry["name"] = identity_names.get(uid, "")

        # BRIEF H1: `name` = nombre DayZ (grupo, si no ADM), si no el de Steam
        # (`users.name`); `dayz_name` y `steam_name` van siempre. Se reutiliza lo
        # que `build_state` ya leyó: grupos, ADM y miembros. La foto (BRIEF H3)
        # sale de `users.avatar_url`, la misma ficha que el nombre de Steam.
        steam_profiles = self.steam_profiles()
        steam_by_steam = {steam: item["name"] for steam, item in steam_profiles.items()}
        candidates = set(membership)
        candidates.update(steam_by_steam)
        dayz_by_steam = self.dayz_by_steam(gstate, adm_state, candidates)

        # Un conectado que aún no tiene fila en `players.db` ni evento ADM (por
        # ejemplo, mientras carga) también es una persona del estado.
        if connected:
            for sp in slstate.players:
                if not (sp.uid or sp.steam64):
                    continue
                key = sp.uid or f"steam:{sp.steam64}"
                entry = entries.setdefault(
                    key,
                    {
                        "uid": sp.uid,
                        "steam64": sp.steam64 or identity_steam.get(sp.uid, ""),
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
                    entry["name"] = sp.name or identity_names.get(sp.uid, "")
                if entry["alive"] is None and sp.alive is not None:
                    entry["alive"] = 1 if sp.alive else 0

        players_json: list[dict[str, Any]] = []
        sl_by_steam = {sp.steam64: sp for sp in slstate.players if sp.steam64} if connected else {}
        sl_by_uid = {sp.uid: sp for sp in slstate.players if sp.uid} if connected else {}
        # Hora de conexión de la sesión en curso: `connected_utc` de
        # `players.json` (el mod la fija en cada login) y, sin él (vamos por
        # RCon), el `connected` abierto del ADM persistido en esta generación.
        adm_since: dict[str, float] = {}
        if not connected and adm_state.file:
            try:
                adm_since = admstore.online_since(
                    cfg.db_path, admstore.generation_of(adm_state.file, adm_state.header)
                )
            except sqlite3.Error:
                adm_since = {}
        for entry in entries.values():
            steam = entry["steam64"]
            uid = entry["uid"]
            event = adm_state.latest.get(uid) if uid else None
            if connected:
                # `players.json` fresco manda para «conectado» (contrato del mod).
                online = bool(
                    (steam and steam in connected_steam) or (uid and uid in connected_uids)
                )
            else:
                online = False
                if steam:
                    try:
                        online = identity.steam64_to_guid(steam) in online_guids
                    except identity.IdentityError:
                        online = False
            sl_player = sl_by_steam.get(steam) or sl_by_uid.get(uid)
            # Posición: la del mod si está conectado; si no, la del último ADM.
            if sl_player is not None and sl_player.pos is not None:
                position: list[float] | None = list(sl_player.pos)
            elif event is not None and event.position:
                position = list(event.position)
            else:
                position = None
            # `alive` del mod manda para un conectado (`players.db` puede ir por
            # detrás): es el mismo dato del contrato que `dead`.
            if sl_player is not None and sl_player.alive is not None:
                entry["alive"] = 1 if sl_player.alive else 0
            since: float | None = None
            if online:
                since = sl_player.connected_epoch if sl_player is not None else adm_since.get(uid)
            entry.update(
                {
                    "online": online,
                    "online_since": _iso_utc(since),
                    "position": position,
                    "last_event": self._event_json(event),
                    "dead": entry["alive"] == 0 if entry["alive"] is not None else None,
                }
            )
            # El nombre que ya traía la fila (ADM de un jugador sin Steam64
            # conocido) cuenta como DayZ: `resolve` solo decide la prioridad.
            profile = steam_profiles.get(steam) or {}
            entry.update(
                names.resolve(
                    dayz_by_steam.get(steam) or entry["name"],
                    steam_by_steam.get(steam),
                    profile.get("avatar_url", ""),
                )
            )
            players_json.append(entry)
        # Conectados primero, de más a menos tiempo en el servidor (sin hora
        # conocida, al final de los conectados); después, por nombre.
        players_json.sort(
            key=lambda item: (
                not item["online"],
                item["online_since"] is None,
                item["online_since"] or "",
                (item["name"] or item["uid"] or "").lower(),
            )
        )

        tiers_raw = modcfg.get("m_TierDeployLimits")
        tiers: list[Any] = tiers_raw if isinstance(tiers_raw, list) else []
        groups_json: list[dict[str, Any]] = []
        for group in gstate.groups:
            members_json = []
            online_members = 0
            for member in group.members:
                if connected:
                    # Con `players.json` fresco, el Steam64 del miembro basta.
                    is_online = member.uid in connected_steam
                else:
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
                    "storage": storagecounts.group_json(
                        sstate.groups.get(group.id), cfg.storage.categories
                    ),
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
                # `absent` (SimpleGroup no instalado) nunca es rojo: la
                # interfaz esconde la pestaña y no hay incidencia (BRIEF §B).
                "red": gstate.red,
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
            # De dónde salen los conectados: `players.json` (mod), RCon o el latido.
            "online_source": online_source,
            "slplayers": slstate.to_health(),
            "map": {"world_size": world_size, "world": hstate.world, "warning": world_warning},
            "server": hstate.to_json(),
            "reset_mode": cfg.reset.mode,
            "server_time": dt.datetime.now().isoformat(timespec="seconds"),
        }
        return {
            "now": time.time(),
            "health": health,
            "players": players_json,
            "groups": groups_json,
            "config": modcfg,
            "storage_meta": storagecounts.meta_json(sstate),
            # V2.1: el panel local usa dos canales de admin (inventario en
            # StorageLogger si está vivo, grupos siempre en SimpleGroup).
            # `admin_channel` es la vista de conjunto que ya consume la interfaz
            # (unión de acciones de los canales vivos) y `admin_channels` el
            # estado de cada mod por separado, que es lo que enseña la salud.
            "admin_channel": inventorysource.channel_summary(cfg.dayz.profile_dir),
            "admin_channels": inventorysource.channel_statuses(cfg.dayz.profile_dir),
            "incidents": audit.incident_counts(cfg.db_path),
            "counts": {
                "players": len(players_json),
                "groups": len(groups_json),
                "online": online_count,
            },
        }

    @staticmethod
    def _uid_for(steam64: str) -> str | None:
        try:
            return identity.steam64_to_uid(steam64)
        except identity.IdentityError:
            return None

    # -- eventos del servidor (BRIEF h2-events) ----------------------------
    def _membership_snapshot(self) -> dict[str, tuple[Any, Any]]:
        """UID -> (grupo, miembro) de `groups.json`, igual que `build_state` (app.py:411-414)."""
        gstate = groups_source.read_server_groups(self.cfg)
        membership: dict[str, tuple[Any, Any]] = {}
        for group in gstate.groups:
            for member in group.members:
                membership.setdefault(member.uid, (group, member))
        return membership

    def _feed_serverlog(self, lines: list[adm_source.RawLine]) -> None:
        """Consumidor del sondeo del `.ADM`: llena el anillo de `ServerLog`.

        El Steam64 se resuelve como en `build_state`: el UID del motor se cruza con
        los Steam64 de `groups.json`. Los UID de los miembros se calculan una vez por
        tanda, no una vez por línea.
        """
        try:
            membership = self._membership_snapshot()
        except Exception:  # noqa: BLE001 - un groups.json roto no pierde los eventos
            membership = {}
        by_uid = {self._uid_for(steam): steam for steam in membership}
        self.serverlog.feed(lines, resolve=by_uid.get)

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

    def _event_json(self, event: adm_source.AdmEvent | None) -> dict[str, Any] | None:
        if event is None:
            return None
        return {
            "kind": event.kind,
            # `event.at` es la hora de pared del servidor, sin zona: sale como instante UTC.
            "at": _iso_utc(adm_source.to_epoch(event.at, self.adm_zone)),
            "text": event.text,
            "position": list(event.position) if event.position else None,
        }


def create_app(
    cfg: Config,
    *,
    queued_poll_interval: float | None = inventory.POLL_QUEUED_INTERVAL_SECONDS,
    incidents_interval: float | None = None,
    clock: Callable[[], float] | None = None,
    sweep_interval: float | None = 30.0,
) -> FastAPI:
    # Panel 2.0 (SPEC-F1): el agente no tiene interfaz ni login; su app mínima
    # (`GET /healthz` en loopback, bucles de publicación y órdenes) vive en
    # `sgpanel/agent/app.py`. El modo standalone no cambia.
    if cfg.role == "agent":
        from .agent.app import create_agent_app

        return create_agent_app(cfg)
    clock = clock if clock is not None else time.time
    # Panel 2.0 (F1): en modo central no hay tailers, ni RCon, ni ficheros de
    # DayZ. `Central` implementa lo que el `lifespan` y las rutas globales usan
    # (`auth`, `fingerprint`, `maintenance`, `evaluate_incidents`).
    central = None
    if cfg.role == "central":
        from .central import Central
        from .central import config as central_config

        central = Central(cfg, central_config.load(cfg), clock=clock)
        panel: Any = central
        queued_poll_interval = None  # la cola del mod no existe aquí
    else:
        panel = Panel(cfg)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        """Sondeo en segundo plano de las órdenes en cola (§1.5) y de las
        incidencias (§4); se para al cerrar.

        `queued_poll_interval` es inyectable para tests; None o <= 0 lo desactiva.
        `incidents_interval` es el intervalo del motor de reglas; None usa
        `[incidents] interval_seconds` y <= 0 desactiva el sondeo (y la
        evaluación del arranque, que así queda en manos del test).

        En modo `steam` (SPEC-V3 §1 del encargo, §5 y §6) se crean las tablas de V3
        (`users`, `user_sessions`, `openid_nonces`, `uid_map`, `adm_events`) y corre el
        mantenimiento: un barrido al arrancar y cada `sweep_interval` segundos (30 por
        defecto), que cierra las sesiones vencidas y purga la auditoría una vez al día.
        En modo `password` no se toca nada de esto (V2 exacto).
        """
        tasks: list[asyncio.Task[None]] = []
        queued_task: asyncio.Task[None] | None = None
        if queued_poll_interval is not None and queued_poll_interval > 0:
            queued_task = asyncio.create_task(inventory.queued_poller(cfg, queued_poll_interval))
            tasks.append(queued_task)
        # El ciclo de la regla de §10 lee `user_alts` (BRIEF H5): su tabla y las de
        # V3 tienen que existir **antes** del primer sondeo; si no, ese ciclo se
        # saltaría y un solape corto del arranque no quedaría registrado (revisión
        # de Sol R2). `users.init` es idempotente y el bucle de abajo lo repite.
        if cfg.auth_mode == "steam":
            users.init(cfg.db_path)
        interval = cfg.incidents.interval_seconds if incidents_interval is None else incidents_interval
        incidents_task: asyncio.Task[None] | None = None
        if interval is not None and interval > 0:
            try:
                await asyncio.to_thread(panel.evaluate_incidents)
            except Exception:  # noqa: BLE001 - una BD rota no impide servir el panel
                pass
            # El central no tiene motor de reglas propio: su ciclo es `evaluate_incidents`
            # (regla panel_while_playing entre servidores + retención de eventos).
            engine = panel.incidents if central is None else types.SimpleNamespace(evaluate=central.evaluate_incidents)
            incidents_task = asyncio.create_task(incidents.evaluate_poller(engine, interval))
            tasks.append(incidents_task)

        sweeper: asyncio.Task[None] | None = None
        if cfg.auth_mode == "steam":
            users.init(cfg.db_path)
            sessions.init(cfg.db_path)
            # Sol R2 (hallazgo 11): con el canal apagado, ninguna sesión de emergencia sobrevive al arranque.
            revoke_emergency_sessions(cfg, clock())
            steam_openid.nonce_store_init(cfg.db_path)
            identitymap.init(cfg.db_path)
            admstore.init(cfg.db_path)
            try:
                await asyncio.to_thread(panel.maintenance, clock())
            except Exception:  # noqa: BLE001 - el mantenimiento no impide servir el panel
                pass
            if sweep_interval is not None and sweep_interval > 0:

                async def _maintenance_loop() -> None:
                    while True:
                        await asyncio.sleep(sweep_interval)
                        try:
                            await background.to_thread_waiting(panel.maintenance, clock())
                        except Exception:  # noqa: BLE001
                            pass

                sweeper = asyncio.create_task(_maintenance_loop())
                tasks.append(sweeper)
        # Chatty (PLAN-FINAL §4): los hilos de captura solo arrancan con
        # `[central.chatty] enabled = true`; el `bind` deja que los tests
        # inyecten el IRC y el transporte HTTP falsos en `app.state`.
        if central is not None:
            try:
                central.chatty.bind(_app.state)
                central.chatty.start()
            except Exception:  # noqa: BLE001 - Chatty no impide servir el panel
                logging.getLogger("sgpanel.chatty").exception(
                    "Chatty no pudo arrancar la captura"
                )
            central.heat.start()
        try:
            yield
        finally:
            if central is not None:
                central.chatty.stop()
                central.heat.stop()
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if central is not None:
                central.chatty_store.close()
            # El pool de `audit.connect` guarda conexiones abiertas por fichero:
            # se cierran de verdad al apagar (los tests también lo hacen).
            audit.close_pool()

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
    # Panel 2.0 (F1): None en standalone; en central, el estado del modo central.
    app.state.central = central
    # Reloj del proceso (inyectable en tests) y límites en memoria de §11.
    app.state.clock = clock
    app.state.ratelimit_ip = netguard.RateLimiter(cfg.ratelimit.per_ip_per_minute)
    app.state.ratelimit_login = netguard.RateLimiter(cfg.ratelimit.login_per_ip_per_minute)
    app.state.ratelimit_steam64 = netguard.RateLimiter(cfg.ratelimit.per_ip_per_minute)

    @app.exception_handler(AuthRequired)
    async def _auth_required_handler(_request: Request, _exc: AuthRequired):
        return RedirectResponse("/login", status_code=303)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
        response.headers.setdefault("X-Frame-Options", "DENY")
        # BRIEF H3 §3: `img-src` permite las fotos de Steam (`*.steamstatic.com`)
        # y las miniaturas de YouTube (`i.ytimg.com`); `frame-src` permite los
        # reproductores de YouTube sin cookies (`www.youtube-nocookie.com`) y de
        # Twitch (`player.twitch.tv`, `clips.twitch.tv`) de los vídeos
        # incrustados de Nexo y del chat. El resto sigue en `default-src 'self'`
        # (nada de scripts, estilos o conexiones de terceros).
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' https://*.steamstatic.com https://i.ytimg.com; frame-src https://www.youtube-nocookie.com https://player.twitch.tv https://clips.twitch.tv",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if (
            not request.cookies.get(CSRF_COOKIE)
            and request.url.path != "/login"
            # Las rutas del agente no usan cookies ni CSRF (solo Bearer).
            and not request.url.path.startswith("/agent/")
            # La subida/borrado de iconos tampoco: autentican con Bearer.
            and not (
                request.url.path.startswith("/api/icons/")
                and request.method.upper() in ("PUT", "DELETE")
            )
        ):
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
    # En modo central solo se montan las globales (auth, usuarios, sesiones,
    # auditoría) y las del central; las de 1.x que dependen de un servidor se
    # sustituyen por respuestas 404 con la pista.
    #
    # Se aplanan las rutas en vez de usar `include_router`: el FastAPI de este
    # proyecto difiere la inclusión en envoltorios (`_IncludedRouter`) que no son
    # `APIRoute`, y entonces `unprotected_routes` —la comprobación fail-closed de
    # abajo— no vería las rutas incluidas y el arranque dejaría de detectar una
    # ruta sin `require_session`. `APIRouter` ya ha aplicado su prefijo y sus
    # dependencias al construir cada `APIRoute`, así que aplanar es equivalente a
    # lo que hacía `include_router` (que también solo copiaba las `APIRoute`).
    whitelist: set[tuple[str, str]] | frozenset[tuple[str, str]] = WHITELIST
    whitelist_prefixes: tuple[str, ...] = WHITELIST_PREFIXES
    max_body_bytes = netguard.MAX_BODY_BYTES
    max_body_overrides: dict[str, int] = {}
    if central is not None:
        from .central import api_agent
        from .central import chat_routes
        from .central import chatty_routes
        from .central import heat_routes, player_history_routes
        from .central import history_routes
        from .central import routes as central_routes
        from .central import social as social_mod
        from .central import social_routes
        from .central import tasks_routes

        application_routers = (
            routes.auth_pages_router,
            routes.steam_auth.router,
            routes.me.router,
            routes.access.router,
            routes.sessions.router,
            routes.audit.router,
            central_routes.router,
            chat_routes.router,
            chatty_routes.router,
            tasks_routes.router,
            history_routes.router,
            player_history_routes.router,
            heat_routes.router,
            social_routes.router,
            api_agent.router,
        )
        # Solo con `role == "central"`: las rutas del agente y la subida de
        # iconos no usan cookie ni CSRF; se protegen con el Bearer.
        whitelist = (
            WHITELIST
            | frozenset(api_agent.UNPROTECTED)
            | frozenset(central_routes.UNPROTECTED)
        )
        whitelist_prefixes = WHITELIST_PREFIXES + ("/agent/v1/",)
        max_body_bytes = api_agent.MAX_BODY_BYTES
        max_body_overrides = {
            "/agent/v1/snapshot": api_agent.MAX_SNAPSHOT_BYTES,
            # Hasta 6 fotos de 4 MiB en base64.
            "/api/social/posts": social_mod.MAX_POST_BODY_BYTES,
        }
    else:
        application_routers = (*routes.ALL_ROUTERS, serverlog_router)

    for router in application_routers:
        for route in router.routes:
            app.router.routes.append(route)

    bad = unprotected_routes(app, whitelist=whitelist, prefixes=whitelist_prefixes)
    if bad:  # fail-closed en el propio arranque del objeto app
        raise RuntimeError(f"rutas sin auth fuera de la lista blanca: {bad}")

    # Middleware de red de §11, añadido el último = el más externo: el límite y el tope de
    # cuerpo se aplican antes de que `security_headers` o los routers toquen nada.
    app.add_middleware(
        NetGate,
        cfg=cfg,
        clock=clock,
        limiter_ip=app.state.ratelimit_ip,
        limiter_login=app.state.ratelimit_login,
        max_body_bytes=max_body_bytes,
        body_limit_overrides=max_body_overrides,
    )

    return app
