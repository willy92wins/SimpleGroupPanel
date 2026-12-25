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

import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

from .. import audit, incidents, names, sessions, tls, users
from ..auth import AuthService
from ..config import Config
from . import group_limit, store as store_mod
from .chat import BOT_ID, BOT_NAME, ChatStore
from .chatty import ChattyStore
from .chatty_capture import ChattyService
from .chatty_twitch import ChattyAccounts
from .cftools import CftoolsClient
from .commands import CommandQueue
from .config import CentralSpec
from .heat import HeatMaps
from .history import HistoryStore
from .identities import CftoolsIdentities
from .icons import IconStore
from .inventory import RefreshOrders
from .nexobot import NexoBot
from .notes import PlayerNotes
from .player_history import PlayerHistory
from .social import SocialStore
from .store import Store
from .tasks import TaskStore

#: Misma clave que `app.PURGE_STATE_KEY`: la purga de auditoría es diaria.
PURGE_STATE_KEY = "audit_purge_day"

logger = logging.getLogger("sgpanel.central")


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
        # Historial de los grupos: la foto anterior y los cambios en tablas propias.
        self.history = HistoryStore(cfg.db_path, clock=self.clock)
        # Recorrido de los jugadores (posiciones en vivo) y su historia.
        self.player_history = PlayerHistory(cfg.db_path, spec, clock=self.clock)
        # Mapa de calor: su hilo tampoco arranca hasta el `lifespan`.
        self.heat = HeatMaps(cfg.db_path, spec, self.store, clock=self.clock)
        self.commands = CommandQueue(spec, clock=self.clock)
        # BRIEF v2.1 §2: última orden de foto por jugador y límite de 30 s.
        self.inventory = RefreshOrders(clock=self.clock)
        # Iconos de objetos: PNG por clase en `data_dir/icons/`, nunca en el repo.
        self.icons = IconStore(Path(cfg.data_dir) / "icons")
        self.chat = ChatStore(cfg.db_path, clock=self.clock)
        # Kanban de tareas por servidor (BRIEF 2.0): tablas propias en la BD del central.
        self.tasks = TaskStore(cfg.db_path, clock=self.clock)
        # Red social «Nexo» (fase 1): perfiles, posts, fotos, likes, follows y
        # moderación; tablas propias en la BD del central.
        self.social = SocialStore(cfg.db_path, clock=self.clock)
        self.nexobot = NexoBot(cfg, spec, self)
        # BRIEF v2.2: pareja `cftools_id` <-> Steam64 y nombres de CFTools, en la
        # BD del central para que sobrevivan al reinicio.
        self.identities = CftoolsIdentities(cfg.db_path)
        self.cftools = CftoolsClient(spec.cftools, identities=self.identities)
        # BRIEF player-notes: notas, Twitch y usuario de un jugador, ligados al
        # Steam64 (compartidos por todos los servidores del central).
        self.notes = PlayerNotes(cfg.db_path)
        # Chatty (PLAN-FINAL §4.E): esquema y datos, cuentas de Twitch y el
        # servicio de captura. El servicio no arranca hilos hasta que el
        # `lifespan` llama a `start()` y `[central.chatty] enabled = true`.
        self.chatty_store = ChattyStore(cfg.db_path, spec.chatty, clock=self.clock)
        # Siembra idempotente del histórico de nicks desde lo que ya hay en la BD
        # (`steam_profiles` y `cftools_identities`); el pasado no se recupera.
        self.chatty_store.seed_names(now=self.clock())
        self.chatty_accounts = ChattyAccounts(
            cfg.db_path, spec.chatty, self.chatty_store, clock=self.clock
        )
        self.chatty = ChattyService(
            cfg,
            spec,
            self.chatty_store,
            self.chatty_accounts,
            clock=self.clock,
            central=self,
        )
        self.fingerprint = _fingerprint(cfg)

    # -- ingesta de fotos del agente --------------------------------------
    def ingest_snapshot(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Guarda la foto, anota sus historiales (grupos y recorridos) y devuelve los cursores.

        Un fallo de un historial se registra pero nunca rechaza la foto.
        """
        cursor = self.store.apply_snapshot(payload)
        server_id = str(payload.get("server_id") or "").strip()
        raw_state = payload.get("state")
        state: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
        # None = ahora no se pueden guardar: el agente no los manda hasta que se le pidan.
        mod_cursor: str | None = None
        try:
            mod_cursor = self.history.record_mod_events(server_id, payload, self.clock())
        except Exception:  # noqa: BLE001 - los eventos del mod no pueden rechazar una foto
            logger.exception("Grupos: falló el registro de los eventos del mod")
        try:
            self.history.record(server_id, state, self.clock())
        except Exception:  # noqa: BLE001 - el historial no puede rechazar una foto
            logger.exception("Grupos: falló el registro del historial")
        try:
            self.player_history.record(server_id, payload, self.clock())
        except Exception:  # noqa: BLE001 - el recorrido no puede rechazar una foto
            logger.exception("Jugadores: falló el registro del recorrido")
        return {"events_cursor": cursor, "mod_events_cursor": mod_cursor}

    # -- lateral ----------------------------------------------------------
    def server_status(self, server_id: str, now: float | None = None) -> dict[str, Any]:
        """Estado de un servidor según la tabla del contrato (`unknown`…`online`)."""
        moment = float(self.clock() if now is None else now)
        server = self.spec.server(server_id)
        snap = self.store.photo(server_id)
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
            snap = self.store.photo(server.id) or {}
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
        """`steam64 -> {"name", "avatar_url"}` de `users` y de `steam_profiles`.

        BRIEF v2.2 §1: `steam_profiles` guarda lo que Steam dijo de **cualquier**
        Steam64, tenga o no cuenta en el panel (jugadores de las fotos). Las
        cuentas del panel mandan cuando tienen nombre o foto: es el mismo dato,
        pero en una BD de antes puede haber nombre de login y aún no perfil.
        """
        merged: dict[str, dict[str, str]] = {}
        for steam64, profile in users.steam_profile_map(self.cfg.db_path).items():
            if not steam64:
                continue
            merged[steam64] = {
                "name": str(profile.get("name") or ""),
                "avatar_url": str(profile.get("avatar_url") or ""),
            }
        try:
            records = users.list_users(self.cfg.db_path)
        except sqlite3.OperationalError:
            records = []
        for record in records:
            steam64 = str(record.get("steam64") or "")
            if not steam64:
                continue
            current = merged.setdefault(steam64, {"name": "", "avatar_url": ""})
            name = str(record.get("name") or "")
            avatar = str(record.get("avatar_url") or "")
            if name:
                current["name"] = name
            if avatar:
                current["avatar_url"] = avatar
        return merged

    def dayz_name(self, server_id: str, steam64: str) -> str:
        """`nombre DayZ` de un jugador según la foto de **ese** servidor (sin red).

        BRIEF v2.2 §4: `state.players[].dayz_name` ya trae lo que el agente sacó
        de `groups.json` y del ADM; si el jugador no está en la lista de
        conectados, se mira a los miembros de `state.groups`. Un servidor sin
        foto o un Steam64 ausente dan `""` (nunca se inventa).
        """
        snap = self.store.photo(server_id) or {}
        state = snap.get("state") if isinstance(snap, dict) else None
        if not isinstance(state, dict):
            return ""
        for player in state.get("players") or []:
            if not isinstance(player, dict) or str(player.get("steam64") or "") != steam64:
                continue
            name = str(player.get("dayz_name") or player.get("name") or "").strip()
            if name:
                return name
        for group in state.get("groups") or []:
            if not isinstance(group, dict):
                continue
            for member in group.get("members") or []:
                if isinstance(member, dict) and str(member.get("steam64") or "") == steam64:
                    name = str(member.get("name") or "").strip()
                    if name:
                        return name
        return ""

    # -- participantes del chat (BRIEF v2.1 §2) ---------------------------
    def _chat_participant(
        self, steam64: str, dayz: dict[str, str], profiles: dict[str, dict[str, str]]
    ) -> dict[str, Any]:
        profile = profiles.get(steam64) or {}
        resolved = names.resolve(dayz.get(steam64), profile.get("name", ""))
        return {"id": steam64, "name": resolved["name"] or steam64, "bot": False}

    def _accounts_with(self, perm: str) -> set[str]:
        """Cuentas activas con ese permiso, más los dueños."""
        allowed = {
            str(item).strip() for item in self.cfg.auth.owner_steam64 if str(item).strip()
        }
        try:
            granted = users.grants_map(self.cfg.db_path)
            for record in users.list_users(self.cfg.db_path):
                steam64 = str(record.get("steam64") or "")
                if not record.get("disabled") and perm in granted.get(steam64, ()):
                    allowed.add(steam64)
        except sqlite3.OperationalError:  # modo password / BD sin `grants`
            pass
        return allowed

    def chat_participants(self) -> list[dict[str, Any]]:
        """Cuentas con `chat.use`, más los dueños, más NexoBot si está activado.

        El nombre sigue la regla única `names.resolve` (DayZ y, si no, Steam);
        sin ninguno de los dos, el Steam64.
        """
        dayz = self.dayz_names()
        profiles = self.steam_profiles()
        entries = [
            self._chat_participant(steam64, dayz, profiles)
            for steam64 in self._accounts_with("chat.use")
        ]
        if self.nexobot.enabled:
            entries.append({"id": BOT_ID, "name": BOT_NAME, "bot": True})
        return sorted(
            entries,
            # NexoBot va **primero**: `mention_ids` resuelve por nombre y, a
            # igualdad de longitud, respeta este orden (sort estable), así que
            # `@NexoBot` es siempre del bot y un humano con ese nombre no puede
            # secuestrarlo (BRIEF §A11).
            key=lambda item: (not bool(item["bot"]), str(item["name"]).lower(), str(item["id"])),
        )

    # -- asignables del kanban ---------------------------------------------
    def _task_assignee(
        self, steam64: str, dayz: dict[str, str], profiles: dict[str, dict[str, str]]
    ) -> dict[str, Any]:
        profile = profiles.get(steam64) or {}
        resolved = names.resolve(
            dayz.get(steam64),
            profile.get("name", ""),
            profile.get("avatar_url", ""),
        )
        return {
            "steam64": steam64,
            "name": resolved["name"] or steam64,
            "avatar_url": resolved["avatar_url"],
        }

    def _task_assignees(
        self, dayz: dict[str, str], profiles: dict[str, dict[str, str]]
    ) -> list[dict[str, Any]]:
        """Cuentas activas con `tasks.view`, más los dueños (sin NexoBot).

        Misma regla que `chat_participants`; el nombre sale de `names.resolve`
        y la foto del perfil guardado. Ordenadas por nombre sin distinguir
        mayúsculas y luego por Steam64.
        """
        return sorted(
            (
                self._task_assignee(steam64, dayz, profiles)
                for steam64 in self._accounts_with("tasks.view")
            ),
            key=lambda item: (str(item["name"]).lower(), str(item["steam64"])),
        )

    def task_directory(
        self,
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], set[str]]:
        """Lista de asignables, directorio de nombres/fotos y conjunto de Steam64.

        Es el mismo contenido que `_people` de `tasks_routes.py`, aquí para que
        lo usen tanto las rutas como NexoBot sin importar FastAPI. El
        directorio incluye perfiles no asignables (p. ej. quien perdió el
        acceso) para que su nombre y foto se sigan resolviendo al leer.
        """
        dayz = self.dayz_names()
        profiles = self.steam_profiles()
        assignees = self._task_assignees(dayz, profiles)
        directory: dict[str, dict[str, Any]] = {}
        for steam64, profile in profiles.items():
            resolved = names.resolve(
                dayz.get(steam64),
                profile.get("name", ""),
                profile.get("avatar_url", ""),
            )
            directory[steam64] = {
                "steam64": steam64,
                "name": resolved["name"] or steam64,
                "avatar_url": resolved["avatar_url"],
            }
        for steam64 in dayz:
            if steam64 in directory:
                continue
            resolved = names.resolve(dayz.get(steam64), "")
            directory[steam64] = {
                "steam64": steam64,
                "name": resolved["name"] or steam64,
                "avatar_url": resolved["avatar_url"],
            }
        for item in assignees:
            directory[item["steam64"]] = dict(item)
        assignables = {str(item["steam64"]) for item in assignees}
        return assignees, directory, assignables

    # -- regla de conflicto (§10) ----------------------------------------
    def _perms_of(self, steam64: str) -> frozenset[str]:
        try:
            return users.grants_of(self.cfg.db_path, steam64)
        except sqlite3.OperationalError:  # modo password / BD sin `grants`
            return frozenset()

    def perms_of(self, steam64: str) -> frozenset[str]:
        """Permisos concedidos a una cuenta (público: lo usa el gate de NexoBot).

        El dueño no está aquí: sus permisos son implícitos y el gate lo
        comprueba aparte con `cfg.auth.owner_steam64`.
        """
        return self._perms_of(steam64)

    def is_owner(self, steam64: str) -> bool:
        """¿Ese Steam64 es dueño del panel (`[auth] owner_steam64`)?"""
        return str(steam64 or "") in {str(item) for item in self.cfg.auth.owner_steam64}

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
        try:
            self.player_history.purge(moment)
        except Exception:  # noqa: BLE001 - la retención del recorrido no tumba las reglas
            logger.exception("Jugadores: falló la caducidad del recorrido")
        # Chatty (PLAN-FINAL §4.B): alerta de sniping, nicks DayZ, refresco de
        # perfiles de Steam de los conectados y retención de 30 días.
        try:
            summary["chatty"] = self.chatty.evaluate(moment)
        except Exception:  # noqa: BLE001 - Chatty no puede tumbar la bandeja
            logger.exception("Chatty: falló el ciclo de reglas")
        # Máximo de jugadores por grupo conectados a la vez.
        try:
            summary["group_limit"] = group_limit.evaluate(self.cfg, self.store, moment)
        except Exception:  # noqa: BLE001 - una regla no puede tumbar las demás
            logger.exception("Grupos: falló el ciclo de la alerta de máximo")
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
