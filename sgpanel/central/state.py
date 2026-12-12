"""Estado en proceso del modo central (Panel 2.0, F1).

Reúne lo que las rutas necesitan sin un `Panel` de 1.x: autenticación global,
la última foto de cada servidor (`store`), la cola de órdenes (`commands`) y el
único motor de reglas que corre aquí, `panel_while_playing` (el resto de reglas
vienen del agente).

Se cuelga de `app.state.panel` para que las rutas globales que ya existían
(`/api/me`, `/api/state` versión propia, nombres) sigan funcionando sin
cambios: implementa los pocos atributos que usan (`auth`, `fingerprint`,
`dayz_names`), y `maintenance`/`evaluate_incidents`/`sweep_sessions` para el
`lifespan` de `create_app`.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any, Callable

from .. import audit, incidents, sessions, tls, users
from ..auth import AuthService
from ..config import Config
from . import store as store_mod
from .commands import CommandQueue
from .config import CentralSpec
from .store import Store

#: Misma clave que `app.PURGE_STATE_KEY`: la purga de auditoría es diaria.
PURGE_STATE_KEY = "audit_purge_day"


def _fingerprint(cfg: Config) -> str:
    """Huella del certificado, igual que `Panel._fingerprint` (solo para `/login`)."""
    cert = cfg.data_dir / tls.CERT_FILE
    if cert.is_file():
        try:
            return tls.cert_fingerprint(cert)
        except Exception:  # noqa: BLE001 - un certificado ilegible no impide servir
            return "(certificado ilegible)"
    return "(se genera al arrancar el servicio)"


def _count(value: Any) -> int:
    """Entero no negativo de un contador del agente (un dato raro no tumba el lateral)."""
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _fps_avg(value: Any) -> float | None:
    """`fps_avg` de la foto como float; cualquier otra cosa es `None` (BRIEF §4)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _fps_min(value: Any) -> int | None:
    """`fps_min` de la foto como entero; cualquier otra cosa es `None` (BRIEF §4)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _maybe_int(value: Any) -> int | None:
    """Entero de un dato de la foto, o `None` si no lo es."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


class Central:
    """Estado del modo central; no lee ficheros de DayZ ni habla RCon."""

    def __init__(self, cfg: Config, spec: CentralSpec, clock: Callable[[], float] | None = None):
        self.cfg = cfg
        self.spec = spec
        self.clock = clock or time.time
        cfg.ensure_dirs()
        audit.init_db(cfg.db_path)
        self.auth = AuthService(cfg.db_path, cfg.auth)
        self.store = Store(cfg.db_path, spec, clock=self.clock)
        self.commands = CommandQueue(spec, clock=self.clock)
        self.fingerprint = _fingerprint(cfg)

    # -- lateral ----------------------------------------------------------
    def server_status(self, server_id: str, now: float | None = None) -> dict[str, Any]:
        """Estado de un servidor según la tabla del contrato (`unknown`…`online`)."""
        moment = float(self.clock() if now is None else now)
        server = self.spec.server(server_id)
        snap = self.store.latest(server_id)
        base: dict[str, Any] = {
            "id": server_id,
            "name": "" if server is None else server.name,
            "map": "" if server is None else server.map,
            "agent_id": None,
            "agent_version": None,
            "seq": None,
            "sent_at": None,
            "last_snapshot_at": None,
            "age_seconds": None,
            "status": "unknown",
            # BRIEF §4: FPS del último latido y tamaño del mundo de la foto, para
            # que el lateral no tenga que pedirlos por servidor.
            "fps": {"avg": None, "min": None},
            "world_size": None,
        }
        if snap is None:
            return base

        age = max(0.0, moment - float(snap["received_at"]))
        raw_map = snap.get("map")
        base["world_size"] = _maybe_int(
            raw_map.get("world_size") if isinstance(raw_map, dict) else None
        )
        base.update(
            {
                "agent_id": snap.get("agent_id") or None,
                "agent_version": snap.get("agent_version") or None,
                "seq": snap.get("seq"),
                "sent_at": snap.get("sent_at") or None,
                "last_snapshot_at": store_mod._iso(snap["received_at"]),
                "age_seconds": round(age, 1),
            }
        )
        if age > float(self.spec.agent_stale_seconds):
            base["status"] = "agent_down"
            return base

        state = snap.get("state") or {}
        raw_health = state.get("health")
        health: dict[str, Any] = raw_health if isinstance(raw_health, dict) else {}
        raw_server_health = health.get("server")
        server_health: dict[str, Any] = (
            raw_server_health if isinstance(raw_server_health, dict) else {}
        )
        heartbeat = str(server_health.get("status") or "unknown").strip().lower()
        base["status"] = "server_down" if heartbeat in ("stopped", "stale") else "online"
        base["heartbeat"] = heartbeat
        # FPS solo con el servidor en línea: en `stopped`/`stale` el último
        # latido no representa lo que está pasando (BRIEF §4).
        if base["status"] == "online":
            base["fps"] = {
                "avg": _fps_avg(server_health.get("fps_avg")),
                "min": _fps_min(server_health.get("fps_min")),
            }
        raw_counts = state.get("counts")
        counts: dict[str, Any] = raw_counts if isinstance(raw_counts, dict) else {}
        base["counts"] = {
            "players": _count(counts.get("players")),
            "online": _count(counts.get("online")),
            "groups": _count(counts.get("groups")),
        }
        base["incidents"] = self.store.incident_counts(server_id)
        return base

    def servers_json(self, now: float | None = None) -> list[dict[str, Any]]:
        moment = float(self.clock() if now is None else now)
        return [self.server_status(server.id, moment) for server in self.spec.servers]

    # -- nombres (lo que consumen las rutas globales) ---------------------
    def dayz_names(self) -> dict[str, str]:
        """`steam64 -> nombre DayZ` de las últimas fotos de los agentes.

        El central no lee `groups.json` ni el ADM: el nombre lo calculó cada agente
        (`state.players[].dayz_name`, `Panel.build_state`). Si dos servidores dan
        nombres distintos, gana el del primero en el orden de `[[servers]]`.
        """
        out: dict[str, str] = {}
        for server in self.spec.servers:
            snap = self.store.latest(server.id) or {}
            state = snap.get("state") if isinstance(snap, dict) else None
            players = state.get("players") if isinstance(state, dict) else None
            for player in players or []:
                if not isinstance(player, dict):
                    continue
                steam64 = str(player.get("steam64") or "")
                name = str(player.get("dayz_name") or "")
                if steam64 and name and steam64 not in out:
                    out[steam64] = name
        return out

    def steam_profiles(self) -> dict[str, dict[str, str]]:
        """`steam64 -> {"name", "avatar_url"}` de `users` (BRIEF H1/H3)."""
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

    # -- regla de conflicto (§10) ----------------------------------------
    def _perms_of(self, steam64: str) -> frozenset[str]:
        try:
            return users.grants_of(self.cfg.db_path, steam64)
        except sqlite3.OperationalError:  # modo password / BD sin `grants`
            return frozenset()

    def _link_map(self) -> dict[str, frozenset[str]]:
        try:
            return users.link_map(self.cfg.db_path)
        except sqlite3.OperationalError:
            return {}

    def conflict_inputs(self, now: float) -> incidents.ConflictInputs:
        """Fuentes de `panel_while_playing` con el «en línea» agregado de las fotos frescas."""
        online = self.store.online_players(now)
        fresh = self.store.any_fresh(now)
        links = self._link_map()
        return incidents.ConflictInputs(
            sessions=incidents.live_panel_sessions(self.cfg, now),
            online_rcon=set(online) if fresh else None,
            online_adm=None,
            perms_of=self._perms_of,
            owners=frozenset(self.cfg.auth.owner_steam64),
            health={
                "rcon": "ok" if fresh else "unavailable",
                "adm": "unavailable",
            },
            linked=lambda steam64: links.get(str(steam64), frozenset()),
        )

    def evaluate_incidents(self, now: float | None = None) -> dict[str, Any]:
        """Un ciclo de la única regla del central y la retención de eventos."""
        moment = float(self.clock() if now is None else now)
        inputs = self.conflict_inputs(moment)
        summary = incidents.evaluate_conflict(self.cfg, moment, inputs)
        online = self.store.online_players(moment)
        for overlap in summary.get("overlaps") or []:
            steam64 = str(overlap.get("steam64") or "")
            # La incidencia se asocia a la cuenta del panel; si quien está online
            # es una alternativa declarada, el servidor sale de esa cuenta.
            accounts = [steam64, *(str(item) for item in overlap.get("playing") or [])]
            for account in accounts:
                server_id = online.get(account)
                if server_id:
                    self.store.set_incident_server(
                        incidents.entity_key("player", steam64),
                        server_id,
                        accounts=accounts,
                        now=moment,
                    )
                    break
        self.store.purge_events(moment)
        return summary

    # -- mantenimiento (el `lifespan` de create_app lo llama igual) --------
    def sweep_sessions(self, now: float) -> list[tuple[str, str, float]]:
        if self.cfg.auth_mode != "steam":
            return []
        return sessions.sweep(
            self.cfg.db_path,
            float(now),
            float(self.cfg.auth.idle_minutes) * 60.0,
            float(self.cfg.auth.absolute_hours) * 3600.0,
            audit.writer,
        )

    def maintenance(self, now: float) -> dict[str, Any]:
        """Sesiones vencidas y purga diaria de la auditoría (SPEC-V3 §5 y §6)."""
        closed = self.sweep_sessions(now)
        purged = 0
        if self.cfg.auth_mode == "steam":
            day = str(int(float(now) // 86400.0))
            if audit.get_state(self.cfg.db_path, PURGE_STATE_KEY, "") != day:
                purged = audit.purge_older_than(
                    self.cfg.db_path, self.cfg.audit.retention_days, float(now)
                )
                audit.set_state(self.cfg.db_path, PURGE_STATE_KEY, day)
        return {"closed": closed, "purged": purged}
