"""Última foto de cada servidor y datos que la acompañan (Panel 2.0, F1).

El central es un espejo: el agente publica cada `publish_seconds` y aquí se
guarda

- la **última foto** por servidor (`server_snapshots`), en memoria para servirla
  sin leer la BD y persistida para sobrevivir a un reinicio;
- los **eventos del servidor** que llegan en `events.items`, deduplicados por
  `(server_id, cursor)` y con retención de `events_retention_days`;
- las **incidencias del agente** (solo lectura desde el central): en cada foto
  se sustituye el conjunto abierto de ese servidor por el que trae el agente.

Los registros del `.ADM`, RCon y `players.db` no pasan por aquí: el central no
los lee nunca (contrato, «Roles»).
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .. import audit
from ..sources.serverlog import CATEGORIES
from .config import CentralSpec

SCHEMA = """
CREATE TABLE IF NOT EXISTS server_snapshots (
    server_id     TEXT PRIMARY KEY,
    agent_id      TEXT NOT NULL DEFAULT '',
    agent_version TEXT NOT NULL DEFAULT '',
    seq           INTEGER NOT NULL DEFAULT 0,
    sent_at       TEXT NOT NULL DEFAULT '',
    received_at   REAL NOT NULL,
    state         TEXT NOT NULL DEFAULT '{}',
    map           TEXT NOT NULL DEFAULT '{}',
    events_cursor TEXT
);

CREATE TABLE IF NOT EXISTS server_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id   TEXT NOT NULL,
    cursor      TEXT NOT NULL,
    at          REAL NOT NULL,
    category    TEXT NOT NULL DEFAULT '',
    payload     TEXT NOT NULL DEFAULT '{}',
    received_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_server_events_cursor
    ON server_events(server_id, cursor);
CREATE INDEX IF NOT EXISTS idx_server_events_at ON server_events(server_id, at);

CREATE TABLE IF NOT EXISTS agent_incidents (
    server_id   TEXT NOT NULL,
    incident_id TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT '',
    severity    TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    opened_at   TEXT NOT NULL DEFAULT '',
    details     TEXT NOT NULL DEFAULT '{}',
    received_at REAL NOT NULL,
    PRIMARY KEY (server_id, incident_id)
);
CREATE INDEX IF NOT EXISTS idx_agent_incidents_server ON agent_incidents(server_id);
"""

#: Columnas de la foto que se leen al arrancar.
SNAPSHOT_COLUMNS = (
    "server_id, agent_id, agent_version, seq, sent_at, received_at, state, map, events_cursor"
)


def init_db(db_path: str | Path) -> None:
    """Crea las tablas del central. Idempotente; `audit.init_db` va antes."""
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _iso(ts: float | None) -> str | None:
    """ISO 8601 UTC con `Z` (el formato del contrato)."""
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _loads(raw: Any, default: Any) -> Any:
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _event_cursor(item: dict[str, Any]) -> str:
    """Clave de deduplicación de un evento: su cursor, su id o su contenido.

    El contrato dice que se deduplica por `(server_id, cursor)`; el cursor de
    cada entrada del `.ADM` no está fijado en el contrato (ver `ENTREGA.md`), así
    que se acepta `cursor` o `id` en la entrada y, si no hay ninguno, el sha256
    del JSON canónico: reenviar la misma foto nunca duplica filas.
    """
    for key in ("cursor", "id"):
        value = item.get(key)
        if isinstance(value, (str, int)) and str(value):
            return str(value)
    canonical = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _entity_accounts(entity_key: str) -> list[str]:
    """Cuentas de una entidad de incidencia: `player:<steam64>[@<día>]` -> [steam64]."""
    kind, _, value = str(entity_key).partition(":")
    if kind != "player" or not value:
        return []
    return [value.split("@", 1)[0].strip()]


class Store:
    """Fotos, eventos e incidencias del agente, por servidor."""

    def __init__(self, db_path: str | Path, spec: CentralSpec, clock=time.time) -> None:
        self.db_path = Path(db_path)
        self.spec = spec
        self._clock = clock
        self._lock = threading.RLock()
        init_db(self.db_path)
        self._snapshots: dict[str, dict[str, Any]] = self._load_snapshots()
        self._last_purge_day = ""

    # -- carga inicial ----------------------------------------------------
    def _load_snapshots(self) -> dict[str, dict[str, Any]]:
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(f"SELECT {SNAPSHOT_COLUMNS} FROM server_snapshots").fetchall()
        finally:
            conn.close()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            item = dict(row)
            item["state"] = _loads(item.get("state"), {})
            item["map"] = _loads(item.get("map"), {})
            out[str(item["server_id"])] = item
        return out

    # -- escritura --------------------------------------------------------
    def apply_snapshot(self, payload: dict[str, Any]) -> str | None:
        """Guarda una foto y devuelve el último cursor de eventos almacenado.

        La respuesta del contrato (`events_cursor`) es lo que el agente manda
        como `events.after` en la siguiente foto; se devuelve el cursor que hay
        guardado, aunque esta foto no traiga eventos (así un reintento sin
        novedades no hace retroceder al agente).
        """
        server_id = str(payload["server_id"]).strip()
        now = float(self._clock())
        raw_state = payload.get("state")
        state: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
        raw_map = payload.get("map")
        map_doc: dict[str, Any] = raw_map if isinstance(raw_map, dict) else {}
        raw_events = payload.get("events")
        events: dict[str, Any] = raw_events if isinstance(raw_events, dict) else {}
        raw_incidents = payload.get("incidents")
        incidents: list[Any] = raw_incidents if isinstance(raw_incidents, list) else []
        raw_items = events.get("items")
        items: list[Any] = raw_items if isinstance(raw_items, list) else []
        batch_cursor = events.get("cursor")
        sent_at = str(payload.get("sent_at") or "")
        agent_id = str(payload.get("agent_id") or "").strip()
        agent_version = str(payload.get("agent_version") or "")
        seq = payload.get("seq")
        seq = int(seq) if isinstance(seq, int) and not isinstance(seq, bool) else 0

        with self._lock:
            conn = audit.connect(self.db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                previous = conn.execute(
                    "SELECT events_cursor FROM server_snapshots WHERE server_id = ?", (server_id,)
                ).fetchone()
                previous_cursor = None if previous is None else previous["events_cursor"]

                stored: str | None = None
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    cursor = _event_cursor(item)
                    stored = cursor
                    at = item.get("t")
                    at = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else now
                    category = str(item.get("category") or "")
                    conn.execute(
                        "INSERT OR IGNORE INTO server_events "
                        "(server_id, cursor, at, category, payload, received_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            server_id,
                            cursor,
                            at,
                            category,
                            json.dumps(item, ensure_ascii=False, separators=(",", ":")),
                            now,
                        ),
                    )
                if batch_cursor is not None and str(batch_cursor):
                    stored = str(batch_cursor)
                stored = stored if stored is not None else previous_cursor

                conn.execute(
                    "INSERT INTO server_snapshots "
                    "(server_id, agent_id, agent_version, seq, sent_at, received_at, state, map, "
                    " events_cursor) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(server_id) DO UPDATE SET "
                    "agent_id = excluded.agent_id, agent_version = excluded.agent_version, "
                    "seq = excluded.seq, sent_at = excluded.sent_at, "
                    "received_at = excluded.received_at, state = excluded.state, "
                    "map = excluded.map, events_cursor = excluded.events_cursor",
                    (
                        server_id,
                        agent_id,
                        agent_version,
                        seq,
                        sent_at,
                        now,
                        json.dumps(state, ensure_ascii=False, separators=(",", ":")),
                        json.dumps(map_doc, ensure_ascii=False, separators=(",", ":")),
                        stored,
                    ),
                )

                conn.execute("DELETE FROM agent_incidents WHERE server_id = ?", (server_id,))
                for item in incidents:
                    if not isinstance(item, dict):
                        continue
                    incident_id = str(item.get("id") or "")
                    if not incident_id:
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO agent_incidents "
                        "(server_id, incident_id, kind, severity, title, opened_at, details, "
                        " received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            server_id,
                            incident_id,
                            str(item.get("kind") or ""),
                            str(item.get("severity") or ""),
                            str(item.get("title") or ""),
                            str(item.get("opened_at") or ""),
                            json.dumps(
                                item.get("details") if isinstance(item.get("details"), dict) else {},
                                ensure_ascii=False,
                                separators=(",", ":"),
                            ),
                            now,
                        ),
                    )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()

            self._snapshots[server_id] = {
                "server_id": server_id,
                "agent_id": agent_id,
                "agent_version": agent_version,
                "seq": seq,
                "sent_at": sent_at,
                "received_at": now,
                "state": copy.deepcopy(state),
                "map": copy.deepcopy(map_doc),
                "events_cursor": stored,
            }
            self._purge_events_locked(now)
            return stored

    # -- lectura ----------------------------------------------------------
    def latest(self, server_id: str) -> dict[str, Any] | None:
        """Última foto del servidor (copia), o None si no hay ninguna."""
        with self._lock:
            item = self._snapshots.get(server_id)
            return copy.deepcopy(item) if item is not None else None

    def snapshots(self) -> list[dict[str, Any]]:
        """Fotos de todos los servidores configurados, en el orden de `[[servers]]`."""
        out: list[dict[str, Any]] = []
        for server in self.spec.servers:
            item = self.latest(server.id)
            if item is not None:
                out.append(item)
        return out

    def age_seconds(self, server_id: str, now: float) -> float | None:
        snap = self.latest(server_id)
        if snap is None:
            return None
        return max(0.0, float(now) - float(snap["received_at"]))

    def is_fresh(self, server_id: str, now: float) -> bool:
        age = self.age_seconds(server_id, now)
        return age is not None and age <= float(self.spec.agent_stale_seconds)

    def online_players(self, now: float) -> dict[str, str]:
        """`steam64 -> server_id` de los jugadores online en fotos frescas.

        Se usa `state.players[].online`, que el agente calcula con su RCon (el
        central no habla RCon). Si un Steam64 aparece online en más de un
        servidor, gana el primero en el orden de `[[servers]]`.
        """
        found: dict[str, str] = {}
        for server in self.spec.servers:
            if not self.is_fresh(server.id, now):
                continue
            snap = self.latest(server.id)
            if snap is None:
                continue
            state = snap.get("state") or {}
            for player in state.get("players") or []:
                if not isinstance(player, dict) or player.get("online") is not True:
                    continue
                steam64 = str(player.get("steam64") or "")
                if steam64 and steam64 not in found:
                    found[steam64] = server.id
        return found

    def any_fresh(self, now: float) -> bool:
        return any(self.is_fresh(server.id, now) for server in self.spec.servers)

    # -- eventos ----------------------------------------------------------
    def events(
        self,
        server_id: str,
        *,
        since: float | None = None,
        limit: int = 200,
        category: str | None = None,
    ) -> dict[str, Any]:
        """JSON de `GET /api/servers/{id}/server-events` (misma forma que en 1.x)."""
        size = max(0, int(limit))
        clauses = ["server_id = ?"]
        params: list[Any] = [server_id]
        if since is not None:
            clauses.append("at >= ?")
            params.append(float(since))
        if category:
            clauses.append("category = ?")
            params.append(str(category))
        conn = audit.connect(self.db_path)
        try:
            counts = {
                str(row["category"]): int(row["total"])
                for row in conn.execute(
                    "SELECT category, COUNT(*) AS total FROM server_events "
                    "WHERE server_id = ? GROUP BY category",
                    (server_id,),
                ).fetchall()
            }
            rows = conn.execute(
                "SELECT payload FROM server_events "
                f"WHERE {' AND '.join(clauses)} ORDER BY at DESC, id DESC LIMIT ?",
                (*params, size),
            ).fetchall()
        finally:
            conn.close()
        events = [_loads(row["payload"], {}) for row in rows]
        categories = {name: counts.get(name, 0) for name in CATEGORIES}
        for name, total in counts.items():
            categories.setdefault(name, total)
        return {"events": events, "categories": categories}

    def server_events_count(self, server_id: str) -> int:
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS total FROM server_events WHERE server_id = ?", (server_id,)
            ).fetchone()
        finally:
            conn.close()
        return int(row["total"] or 0)

    def _purge_events_locked(self, now: float) -> None:
        """Retención de eventos: una pasada por día UTC (como la auditoría)."""
        day = str(int(float(now) // 86400.0))
        if day == self._last_purge_day:
            return
        cutoff = float(now) - float(self.spec.events_retention_days) * 86400.0
        conn = audit.connect(self.db_path)
        try:
            conn.execute("DELETE FROM server_events WHERE received_at < ?", (cutoff,))
            conn.commit()
        finally:
            conn.close()
        self._last_purge_day = day

    def purge_events(self, now: float) -> None:
        """Aplica la retención de eventos (el central lo hace en cada ciclo de reglas)."""
        with self._lock:
            self._purge_events_locked(float(now))

    # -- incidencias ------------------------------------------------------
    def agent_incidents(self, server_id: str) -> list[dict[str, Any]]:
        """Incidencias abiertas que publicó el agente de ese servidor."""
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT incident_id, kind, severity, title, opened_at, details, received_at "
                "FROM agent_incidents WHERE server_id = ? ORDER BY incident_id",
                (server_id,),
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "id": str(row["incident_id"]),
                "kind": str(row["kind"]),
                "severity": str(row["severity"]),
                "title": str(row["title"]),
                "opened_at": str(row["opened_at"]),
                "details": _loads(row["details"], {}),
                "server_id": server_id,
                "source": "agent",
            }
            for row in rows
        ]

    def _players_online_on(self, server_id: str, now: float) -> set[str]:
        """Steam64 con `online: true` en la foto **fresca** de ese servidor."""
        if not self.is_fresh(server_id, now):
            return set()
        snap = self.latest(server_id)
        state = (snap or {}).get("state") or {}
        online: set[str] = set()
        for player in state.get("players") or []:
            if not isinstance(player, dict) or player.get("online") is not True:
                continue
            steam64 = str(player.get("steam64") or "").strip()
            if steam64:
                online.add(steam64)
        return online

    def set_incident_server(
        self,
        entity_key: str,
        server_id: str,
        *,
        accounts: Iterable[str] | None = None,
        now: float | None = None,
    ) -> None:
        """Marca con `server_id` las incidencias activas de esa entidad (regla de conflicto).

        P1-3: una incidencia que ya tiene `server_id` **no** cambia de servidor
        mientras ese servidor siga viendo online a alguna de las cuentas
        implicadas. Así un agente con token válido para `srv-a` no puede
        reclamar (ni ocultar) una incidencia abierta en `srv-b` publicando un
        snapshot falso. Solo se reasigna si ese servidor sigue publicando y ya no
        ve online a ninguna de las cuentas; si está caído (sin foto fresca) no
        se mueve: la duda no da derechos al agente ajeno.
        """
        target = str(server_id).strip()
        moment = float(self._clock() if now is None else now)
        keys = {
            str(item).strip()
            for item in (accounts if accounts is not None else _entity_accounts(entity_key))
            if str(item).strip()
        }
        audit.init_db(self.db_path)
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT id, server_id FROM incidents WHERE entity_key = ? "
                "AND state IN ('open', 'seen')",
                (entity_key,),
            ).fetchall()
            for row in rows:
                current = str(row["server_id"] or "").strip()
                if current and current != target:
                    if not keys or not self.is_fresh(current, moment):
                        continue
                    if self._players_online_on(current, moment).intersection(keys):
                        continue
                conn.execute(
                    "UPDATE incidents SET server_id = ? WHERE id = ?", (target, row["id"])
                )
            conn.commit()
        finally:
            conn.close()

    def incident_counts(self, server_id: str) -> dict[str, int]:
        """`open_critical`/`open_warning` del servidor: agentes + reglas del central."""
        conn = audit.connect(self.db_path)
        try:
            counts: dict[str, int] = {}
            for row in conn.execute(
                "SELECT severity, COUNT(*) AS total FROM agent_incidents "
                "WHERE server_id = ? GROUP BY severity",
                (server_id,),
            ).fetchall():
                counts[str(row["severity"])] = counts.get(str(row["severity"]), 0) + int(
                    row["total"]
                )
            for row in conn.execute(
                "SELECT severity, COUNT(*) AS total FROM incidents "
                "WHERE server_id = ? AND state IN ('open', 'seen') GROUP BY severity",
                (server_id,),
            ).fetchall():
                counts[str(row["severity"])] = counts.get(str(row["severity"]), 0) + int(
                    row["total"]
                )
        finally:
            conn.close()
        return {
            "open_critical": counts.get("critical", 0),
            "open_warning": counts.get("warning", 0),
        }

    def central_incidents(self, server_id: str) -> list[dict[str, Any]]:
        """Filas de `incidents` propias del central asociadas a ese servidor."""
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                f"SELECT {audit.INCIDENT_COLUMNS} FROM incidents "
                "WHERE server_id = ? ORDER BY updated_at DESC, id DESC",
                (server_id,),
            ).fetchall()
        finally:
            conn.close()
        return [dict(row) for row in rows]
