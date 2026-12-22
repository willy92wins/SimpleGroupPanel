"""Historia de un jugador en el central: recorrido, sesiones y eventos.

La posición en vivo de cada foto (el mod, `live_position`) se guarda en
`player_positions` con la retención de `events_retention_days`: un punto cada
30 s si se mueve 5 m o más y uno cada 5 min aunque esté quieto. Las sesiones y
los eventos de `GET /api/servers/{id}/players/{steam64}/history` se deducen de
esas huellas y de los eventos del servidor (`server_events`).
"""

from __future__ import annotations

import bisect
import datetime as dt
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import audit
from ..config import STEAM64_RE
from ..identity import steam64_to_uid
from ..sources import mapdata, serverlog
from ..sources.groups import NAMELESS, visible_name
from .config import CentralSpec

SCHEMA = """
CREATE TABLE IF NOT EXISTS player_positions (
    server_id TEXT NOT NULL,
    steam64   INTEGER NOT NULL,
    at        INTEGER NOT NULL,
    x         INTEGER NOT NULL,
    z         INTEGER NOT NULL,
    PRIMARY KEY (server_id, steam64, at)
) WITHOUT ROWID;
"""

#: Segundos entre puntos si se mueve, distancia mínima y cadencia si está quieto.
STEP_SECONDS = 30.0
MOVE_METERS = 5.0
STILL_SECONDS = 300.0
#: Hueco de recorrido que parte una sesión y margen para colgar una huella.
HOLE_SECONDS = 15.0 * 60.0
TRACE_MARGIN = 60.0
DEATH_PAIR_SECONDS = 10.0
MAX_EVENTS = 2000

#: Cambios de grupo que salen en la historia del jugador.
GROUP_KINDS = ("joined", "left", "created", "dissolved", "leader")


def _num(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    number = float(value)
    return number if math.isfinite(number) else default


def _loads(raw: Any) -> dict[str, Any]:
    try:
        doc = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _parse_iso(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    return moment.timestamp()


class PlayerHistory:
    """Recorrido de los jugadores y consulta de su historia."""

    def __init__(
        self,
        db_path: str | Path,
        spec: CentralSpec,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.spec = spec
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._last: dict[tuple[str, int], tuple[int, int, int]] = {}
        self._last_purge_day = ""
        conn = audit.connect(self.db_path)
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    # -- recorrido --------------------------------------------------------

    @staticmethod
    def _world_size(map_doc: Any) -> float | None:
        if not isinstance(map_doc, dict):
            return None
        value = map_doc.get("world_size")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None

    @staticmethod
    def _needs_point(last: tuple[int, int, int], at: int, x: int, z: int) -> bool:
        elapsed = at - last[0]
        if elapsed < 0:
            return False
        if elapsed >= STILL_SECONDS:
            return True
        if elapsed >= STEP_SECONDS:
            dx = x - last[1]
            dz = z - last[2]
            return dx * dx + dz * dz >= MOVE_METERS * MOVE_METERS
        return False

    def record(self, server_id: str, payload: dict[str, Any], now: float) -> None:
        """Apunta la posición en vivo de cada conectado de la foto."""
        if not isinstance(payload, dict):
            return
        state = payload.get("state")
        if not isinstance(state, dict):
            return
        health = state.get("health")
        if not isinstance(health, dict):
            return
        world_size = self._world_size(payload.get("map"))
        at = int(now)
        candidates: dict[tuple[str, int], tuple[int, int]] = {}
        for player in state.get("players") or []:
            pos = mapdata.live_position(player, health, world_size)
            if pos is None or not isinstance(player, dict):
                continue
            steam = str(player.get("steam64") or "").strip()
            if not STEAM64_RE.fullmatch(steam):
                continue
            candidates[(server_id, int(steam))] = (
                int(round(float(pos[0]))),
                int(round(float(pos[1]))),
            )
        if not candidates:
            return

        pending: dict[tuple[str, int], tuple[int, int, int]] = {}
        with self._lock:
            conn = audit.connect(self.db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                for key, (x, z) in candidates.items():
                    server, steam_int = key
                    last = self._last.get(key)
                    if last is None:
                        row = conn.execute(
                            "SELECT at, x, z FROM player_positions "
                            "WHERE server_id = ? AND steam64 = ? "
                            "ORDER BY at DESC LIMIT 1",
                            (server, steam_int),
                        ).fetchone()
                        if row is not None:
                            last = (int(row["at"]), int(row["x"]), int(row["z"]))
                            self._last[key] = last
                    if last is None or self._needs_point(last, at, x, z):
                        conn.execute(
                            "INSERT OR REPLACE INTO player_positions "
                            "(server_id, steam64, at, x, z) VALUES (?, ?, ?, ?, ?)",
                            (server, steam_int, at, x, z),
                        )
                        pending[key] = (at, x, z)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()
            self._last.update(pending)

    def purge(self, now: float) -> None:
        """Caduca los puntos igual que los eventos: una pasada por día UTC."""
        day = str(int(float(now) // 86400.0))
        with self._lock:
            if day == self._last_purge_day:
                return
            cutoff = float(now) - float(self.spec.events_retention_days) * 86400.0
            conn = audit.connect(self.db_path)
            try:
                conn.execute("DELETE FROM player_positions WHERE at < ?", (cutoff,))
                conn.commit()
            finally:
                conn.close()
            self._last = {key: value for key, value in self._last.items() if value[0] >= cutoff}
            self._last_purge_day = day

    # -- consulta ---------------------------------------------------------

    def history(
        self,
        central: Any,
        server_id: str,
        steam64: str,
        *,
        since: float | None,
        until: float | None,
        include_incidents: bool,
    ) -> dict[str, Any]:
        """Cuerpo JSON de la ruta de historia (ver `player_history_routes`)."""
        now = float(self._clock())
        retention_days = float(self.spec.events_retention_days)
        cutoff = now - retention_days * 86400.0
        uid = steam64_to_uid(steam64)
        steam_int = int(steam64)
        conn = audit.connect(self.db_path)
        try:
            track_since_row = conn.execute(
                "SELECT MIN(at) AS first FROM player_positions "
                "WHERE server_id = ? AND steam64 = ? AND at >= ?",
                (server_id, steam_int, cutoff),
            ).fetchone()
            track_since = (
                None
                if track_since_row is None or track_since_row["first"] is None
                else int(track_since_row["first"])
            )
            point_rows = conn.execute(
                "SELECT at, x, z FROM player_positions "
                "WHERE server_id = ? AND steam64 = ? AND at >= ? ORDER BY at",
                (server_id, steam_int, cutoff),
            ).fetchall()
            own_rows = conn.execute(
                "SELECT id, at, category, payload FROM server_events "
                "WHERE server_id = ? AND json_extract("
                "CASE WHEN json_valid(payload) THEN payload ELSE '{}' END, '$.uid') = ? "
                "AND at >= ? ORDER BY at, id",
                (server_id, uid, cutoff),
            ).fetchall()
            death_rows = conn.execute(
                "SELECT id, at, category, payload FROM server_events "
                "WHERE server_id = ? AND category = 'death' AND at >= ? "
                "AND instr(json_extract("
                "CASE WHEN json_valid(payload) THEN payload ELSE '{}' END, '$.raw'), "
                "' killed by Player \"') > 0 "
                "AND instr(json_extract("
                "CASE WHEN json_valid(payload) THEN payload ELSE '{}' END, '$.raw'), ?) > 0 "
                "ORDER BY at, id",
                (server_id, cutoff, uid),
            ).fetchall()
            own_rows, death_rows = self._without_copies(own_rows), self._without_copies(death_rows)
            state_players = self._state_players(central, server_id)
            accounts = self._accounts_by_uid(conn, server_id, state_players)

            def resolve(who_uid: str) -> str:
                if who_uid in accounts:
                    return accounts[who_uid]
                row = conn.execute(
                    "SELECT json_extract(payload, '$.steam64') AS steam FROM server_events "
                    "WHERE server_id = ? AND json_extract("
                    "CASE WHEN json_valid(payload) THEN payload ELSE '{}' END, '$.uid') = ? "
                    "AND coalesce(json_extract("
                    "CASE WHEN json_valid(payload) THEN payload ELSE '{}' END, '$.steam64'), "
                    "'') != '' LIMIT 1",
                    (server_id, who_uid),
                ).fetchone()
                value = str(row["steam"] or "") if row is not None else ""
                accounts[who_uid] = value
                return value

            own = [self._own_event(row, resolve) for row in own_rows]
            killer_events = []
            for row in death_rows:
                event = self._killer_event(row, uid, resolve)
                if event is not None:
                    killer_events.append(event)
            last_event_name = ""
            for row in reversed(own_rows):
                payload = _loads(row["payload"])
                candidate = str(payload.get("name") or "").strip()
                if candidate:
                    last_event_name = candidate
                    break
            incidents_rows: list[Any] = []
            if include_incidents:
                incidents_rows = conn.execute(
                    "SELECT id, rule, title, opened_at, first_event_at FROM incidents "
                    "WHERE server_id = ? AND entity_kind = 'player' "
                    "AND (entity_key = ? OR entity_key LIKE ?)",
                    (server_id, f"player:{steam64}", f"player:{steam64}@%"),
                ).fetchall()
        finally:
            conn.close()

        groups = self._group_events(central, server_id, steam64, cutoff)
        incidents = self._incident_events(incidents_rows) if include_incidents else []

        death_units, demoted = self._pair_deaths(own)
        for event in own:
            if id(event) in demoted:
                event["important"] = False
        sessions = self._sessions(
            central,
            server_id,
            steam64,
            now,
            own,
            killer_events,
            groups,
            point_rows,
            death_units,
        )
        window_since, window_until = self._window(since, until, sessions, now)
        track = [
            [int(row["at"]), int(row["x"]), int(row["z"])]
            for row in point_rows
            if (window_since is None or int(row["at"]) >= window_since)
            and (window_until is None or int(row["at"]) <= window_until)
        ]
        events, truncated = self._window_events(
            own, killer_events, groups, incidents, window_since, window_until
        )
        name = self._player_name(
            central, server_id, steam64, last_event_name
        )
        return {
            "server_id": server_id,
            "steam64": steam64,
            "name": name,
            "retention_days": retention_days if retention_days % 1 else int(retention_days),
            "since": window_since,
            "until": window_until,
            "track_since": track_since,
            "truncated": truncated,
            "sessions": sessions,
            "track": track,
            "events": events,
        }

    def _state_players(self, central: Any, server_id: str) -> list[dict[str, Any]]:
        try:
            snap = central.store.photo(server_id) or {}
        except Exception:  # noqa: BLE001 - la foto no es imprescindible
            return []
        state = snap.get("state") if isinstance(snap, dict) else None
        players = state.get("players") if isinstance(state, dict) else None
        return [player for player in players or [] if isinstance(player, dict)]

    def _accounts_by_uid(
        self, conn: Any, server_id: str, state_players: list[dict[str, Any]]
    ) -> dict[str, str]:
        accounts: dict[str, str] = {}
        for player in state_players:
            uid, steam = player.get("uid"), player.get("steam64")
            if isinstance(uid, str) and uid and isinstance(steam, str) and steam:
                accounts.setdefault(uid, steam)
        return accounts

    # -- eventos ----------------------------------------------------------

    @staticmethod
    def _pos_list(value: Any) -> list[float] | None:
        if not isinstance(value, list) or len(value) != 2:
            return None
        out: list[float] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                return None
            number = float(item)
            if not math.isfinite(number):
                return None
            out.append(number)
        return out

    @staticmethod
    def _weapon_detail(detail: str) -> tuple[str, str]:
        text = detail.strip().rstrip(".").strip()
        if not text:
            return "", ""
        match = re.match(
            r"^with\s+(?P<weapon>.+?)\s+from\s+(?P<distance>[0-9.]+)\s+meters?\b",
            text,
            re.IGNORECASE,
        )
        if match:
            return match.group("weapon").strip(), match.group("distance").strip()
        match = re.match(r"^with\s+(?P<weapon>.+)$", text, re.IGNORECASE)
        if match:
            return match.group("weapon").strip(), ""
        return text, ""

    @classmethod
    def _parse_attack(cls, raw: Any) -> dict[str, Any] | None:
        """Autor de un `killed by`/`hit by` a partir de la línea original.

        Se analiza la estructura de la línea (sujeto y, tras el verbo, la
        referencia `Player "nombre" (id=UID ...)`): un UID dentro del nombre no
        cuenta (`test_a_nickname_cannot_fake_a_kill`).
        """
        if not isinstance(raw, str) or not raw.strip():
            return None
        match = serverlog.TIME_RE.match(raw.rstrip("\r"))
        rest = match.group("rest").strip() if match else raw.strip()
        subject = serverlog.PLAYER_RE.match(rest)
        if subject is None:
            return None
        tail = subject.group("tail").strip()
        lowered = tail.lower()
        for verb in ("killed by ", "hit by "):
            if not lowered.startswith(verb):
                continue
            after = tail[len(verb) :]
            attacker = serverlog.PLAYER_RE.match(after)
            if attacker is None:
                return None
            pos_raw = attacker.group("pos")
            pos = serverlog._pos(pos_raw) if pos_raw else None
            detail = after[attacker.start("tail") :].strip()
            weapon, distance = cls._weapon_detail(detail)
            return {
                "uid": attacker.group("uid"),
                "name": attacker.group("name"),
                "pos": cls._pos_list(pos),
                "weapon": weapon,
                "distance": distance,
                "verb": verb.strip(),
            }
        return None

    @staticmethod
    def _without_copies(rows: list[Any]) -> list[Any]:
        """Sin las copias que un reinicio del agente dejó en versiones anteriores."""
        seen: set[tuple[float, str]] = set()
        out: list[Any] = []
        for row in rows:
            raw = _loads(row["payload"]).get("raw")
            if isinstance(raw, str) and raw:
                key = (float(row["at"]), raw)
                if key in seen:
                    continue
                seen.add(key)
            out.append(row)
        return out

    def _own_event(self, row: Any, resolve: Callable[[str], str]) -> dict[str, Any]:
        payload = _loads(row["payload"])
        t = _num(payload.get("t"), _num(row["at"]))
        kind = str(payload.get("kind") or "other")
        category = str(payload.get("category") or row["category"] or "other")
        important = (
            kind in ("connected", "disconnected", "unconscious") or category == "death"
        )
        event: dict[str, Any] = {
            "t": t,
            "kind": kind,
            "category": category,
            "role": "self",
            "important": important,
            "text": str(payload.get("text") or ""),
            "pos": self._pos_list(payload.get("pos")),
        }
        if kind in ("killed", "hit"):
            attacker = self._parse_attack(payload.get("raw"))
            victim_uid = str(payload.get("uid") or "")
            if attacker is not None and attacker["uid"] != victim_uid:
                event["other"] = {
                    "steam64": resolve(attacker["uid"]),
                    "name": str(attacker["name"] or ""),
                }
        return event

    def _killer_event(
        self, row: Any, player_uid: str, resolve: Callable[[str], str]
    ) -> dict[str, Any] | None:
        payload = _loads(row["payload"])
        raw = payload.get("raw")
        if not isinstance(raw, str) or player_uid not in raw:
            return None
        attacker = self._parse_attack(raw)
        if attacker is None or attacker["uid"] != player_uid:
            return None
        victim_uid = str(payload.get("uid") or "")
        if victim_uid == player_uid:
            return None  # suicidio: una sola línea, ya es `self`
        victim_name = str(payload.get("name") or "")
        victim_steam = str(payload.get("steam64") or "").strip()
        if not victim_steam and victim_uid:
            victim_steam = resolve(victim_uid)
        text = (
            f'mató al jugador "{victim_name}"' if victim_name else "mató a un jugador"
        )
        weapon, distance = attacker["weapon"], attacker["distance"]
        if weapon:
            text += f" con {weapon}"
        if distance:
            text += f" a {distance} m"
        return {
            "t": _num(payload.get("t"), _num(row["at"])),
            "kind": str(payload.get("kind") or "killed"),
            "category": "death",
            "role": "killer",
            "important": True,
            "text": text,
            "pos": attacker["pos"],
            "other": {"steam64": victim_steam, "name": victim_name},
        }

    def _group_text(
        self, kind: str, name: str, actor: dict[str, str] | None, by: Any = None
    ) -> str:
        """El cambio contado desde el jugador; `actor` es su protagonista si no es él.

        `by` es quien lo hizo, si no fue el protagonista: otro jugador o `admin`.
        """
        name = visible_name(name)
        # «el grupo sin nombre», y no «el grupo "Grupo sin nombre"».
        group = name.lower() if name == NAMELESS else f'grupo "{name}"' if name else "grupo"
        if kind == "left" and actor is not None:
            who = f'a "{actor["name"]}"' if actor["name"] else "a un miembro"
            return f"expulsó {who} del {group}"
        if kind == "left" and by == "admin":
            return f"fue expulsado del {group} por un administrador"
        if kind == "left" and isinstance(by, dict):
            return f"fue expulsado del {group}" + (f' por "{by["name"]}"' if by["name"] else "")
        if actor is not None and kind == "leader":
            now = f'; ahora es "{actor["name"]}"' if actor["name"] else ""
            return f"dejó de ser el líder del {group}{now}"
        if actor is not None and kind == "created":
            return f"se unió al {group}, recién creado"
        return {
            "joined": f"se unió al {group}",
            "left": f"salió del {group}",
            "created": f"creó el {group}",
            "dissolved": f"se disolvió el {group}",
            "destroyed": f"destruyó la bandera del {group}",
            "leader": f"es ahora el líder del {group}",
        }.get(kind, kind)

    def _group_events(
        self, central: Any, server_id: str, steam64: str, cutoff: float
    ) -> list[dict[str, Any]]:
        store = getattr(central, "history", None)
        if store is None:
            return []
        out: list[dict[str, Any]] = []
        before: Any = None
        seen: set[Any] = set()
        for _page in range(1000):
            try:
                page = store.group_events(
                    server_id, steam64=steam64, before=before, limit=200
                )
            except Exception:  # noqa: BLE001 - el historial de grupos es opcional
                break
            if not isinstance(page, dict):
                break
            items = page.get("items") or []
            for item in items:
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("kind") or "")
                if kind not in GROUP_KINDS:
                    continue
                t = _parse_iso(item.get("at"))
                if t is None or t < cutoff:
                    continue
                key = item.get("id")
                if key is None:
                    key = (kind, t, item.get("group_id"), item.get("steam64"))
                if key in seen:
                    continue
                seen.add(key)
                data = item.get("data") if isinstance(item.get("data"), dict) else {}
                group_id = str(item.get("group_id") or data.get("group_id") or "")
                group_name = str(
                    item.get("group_name") or data.get("group_name") or data.get("name") or ""
                )
                actor = {key: str(item.get(key) or "") for key in ("steam64", "name")}
                by = data.get("by")
                if isinstance(by, dict):
                    by = {key: str(by.get(key) or "") for key in ("steam64", "name")}
                    if by["steam64"] == actor["steam64"]:
                        by = None
                told = kind
                if kind == "dissolved" and data.get("reason") in ("leader_destroy", "flag_deleted"):
                    # La bandera la puede tirar alguien de fuera: no es que se disuelva su grupo.
                    if isinstance(by, dict) and by["steam64"] == steam64:
                        told = "destroyed"
                event = {
                    "t": t,
                    "kind": kind,
                    "category": "group",
                    "role": "self",
                    "important": True,
                    "text": self._group_text(
                        told, group_name, None if actor["steam64"] == steam64 else actor, by
                    ),
                    "pos": None,
                    "group": {"id": group_id, "name": group_name},
                }
                if kind in ("leader", "left") and actor["steam64"] not in ("", steam64):
                    event["other"] = actor
                elif kind == "left" and isinstance(by, dict):
                    event["other"] = by
                out.append(event)
            next_before = page.get("next_before")
            if not items or next_before is None or next_before == before:
                break
            before = next_before
        out.reverse()  # vienen del más nuevo al más viejo: así el mismo segundo no se da la vuelta
        out.sort(key=lambda event: event["t"])
        return out

    def _incident_events(self, rows: list[Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for row in rows:
            raw_t = (
                row["first_event_at"]
                if row["first_event_at"] is not None
                else row["opened_at"]
            )
            t = _num(raw_t, math.nan)
            if not math.isfinite(t):
                continue
            out.append(
                {
                    "t": t,
                    "kind": str(row["rule"] or ""),
                    "category": "incident",
                    "role": "self",
                    "important": True,
                    "text": str(row["title"] or ""),
                    "pos": None,
                    "incident_id": int(row["id"]),
                }
            )
        return out

    def _pair_deaths(
        self, own: list[dict[str, Any]]
    ) -> tuple[list[float], set[int]]:
        """Agrupa `suicide`/`bled_out` con su `died` dentro de 10 s."""
        deaths = sorted(
            (event for event in own if event["category"] == "death"),
            key=lambda event: float(event["t"]),
        )
        clusters: list[dict[str, Any]] = []
        for event in deaths:
            t = float(event["t"])
            generic = event["kind"] == "died"
            target = None
            for cluster in reversed(clusters):
                if t - cluster["last"] > DEATH_PAIR_SECONDS:
                    break
                if len(cluster["items"]) >= 2:
                    continue
                if generic and cluster["has_cause"] and not cluster["has_died"]:
                    target = cluster
                    break
                if not generic and cluster["has_died"] and not cluster["has_cause"]:
                    target = cluster
                    break
            if target is not None:
                target["items"].append(event)
                target["has_died"] = target["has_died"] or generic
                target["has_cause"] = target["has_cause"] or (not generic)
                target["last"] = t
            else:
                clusters.append(
                    {
                        "items": [event],
                        "has_died": generic,
                        "has_cause": not generic,
                        "first": t,
                        "last": t,
                    }
                )
        demoted: set[int] = set()
        times: list[float] = []
        for cluster in clusters:
            times.append(float(cluster["first"]))
            if len(cluster["items"]) > 1:
                for event in cluster["items"]:
                    if event["kind"] == "died":
                        demoted.add(id(event))
        return times, demoted

    # -- sesiones ---------------------------------------------------------

    @staticmethod
    def _trace_class(kind: str) -> str:
        if kind == "connected":
            return "connected"
        if kind == "disconnected":
            return "disconnected"
        return "other"

    def _sessions(
        self,
        central: Any,
        server_id: str,
        steam64: str,
        now: float,
        own: list[dict[str, Any]],
        killer_events: list[dict[str, Any]],
        groups: list[dict[str, Any]],
        point_rows: list[Any],
        death_units: list[float],
    ) -> list[dict[str, Any]]:
        state_players = self._state_players(central, server_id)
        online = any(
            str(player.get("steam64") or "") == steam64
            and player.get("online") is True
            for player in state_players
        )
        try:
            fresh = bool(central.store.is_fresh(server_id, now))
        except Exception:  # noqa: BLE001 - sin tienda no se mantiene abierta
            fresh = False

        point_times = [int(row["at"]) for row in point_rows]
        traces: list[tuple[float, int, str]] = []
        for event in own:
            kind = event["kind"]
            if kind == "connecting":
                continue
            cls = self._trace_class(kind)
            traces.append((float(event["t"]), {"connected": 0, "other": 1, "disconnected": 2}[cls], cls))
        for event in killer_events:
            if event["kind"] == "connecting":
                continue
            traces.append((float(event["t"]), 1, "other"))
        for event in groups:
            traces.append((float(event["t"]), 1, "other"))
        for row in point_rows:
            traces.append((float(row["at"]), 1, "other"))
        traces.sort(key=lambda item: (item[0], item[1]))

        def had_recent_point(last: float) -> bool:
            start = last - HOLE_SECONDS
            left = bisect.bisect_left(point_times, start)
            right = bisect.bisect_right(point_times, last)
            return right > left

        sessions: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        last_closed_end: float | None = None

        def close(end: float, end_known: bool) -> None:
            nonlocal current, last_closed_end
            assert current is not None
            current["end"] = end
            current["end_known"] = end_known
            sessions.append(current)
            last_closed_end = end
            current = None

        for t, _priority, cls in traces:
            if cls == "connected":
                if (
                    current is not None
                    and not current["start_known"]
                    and 0 <= t - current["start"] <= TRACE_MARGIN
                ):
                    current["start"] = t
                    current["start_known"] = True
                    if t > current["_last"]:
                        current["_last"] = t
                    continue
                if current is not None:
                    close(float(current["_last"]), False)
                current = {
                    "start": t,
                    "end": None,
                    "start_known": True,
                    "end_known": False,
                    "_last": t,
                }
            elif cls == "disconnected":
                if current is not None:
                    close(t, True)
                else:
                    sessions.append(
                        {
                            "start": t,
                            "end": t,
                            "start_known": False,
                            "end_known": True,
                            "_last": t,
                        }
                    )
                    last_closed_end = t
            else:
                if current is not None:
                    last = float(current["_last"])
                    if t - last > HOLE_SECONDS and had_recent_point(last):
                        close(last, False)
                if current is None:
                    if (
                        last_closed_end is not None
                        and t - last_closed_end <= TRACE_MARGIN
                    ):
                        continue
                    current = {
                        "start": t,
                        "end": None,
                        "start_known": False,
                        "end_known": False,
                        "_last": t,
                    }
                else:
                    if t > current["_last"]:
                        current["_last"] = t
        if current is not None:
            if fresh and online:
                current["end"] = None
                current["end_known"] = False
            else:
                current["end"] = float(current["_last"])
                current["end_known"] = False
            sessions.append(current)
            current = None

        kill_times = sorted(float(event["t"]) for event in killer_events)
        death_times = sorted(float(t) for t in death_units)
        for session in sessions:
            lo = float(session["start"])
            hi = float(session["end"]) if session["end"] is not None else now
            session["kills"] = (
                bisect.bisect_right(kill_times, hi) - bisect.bisect_left(kill_times, lo)
            )
            session["deaths"] = (
                bisect.bisect_right(death_times, hi) - bisect.bisect_left(death_times, lo)
            )
        rows = [
            {
                "start": session["start"],
                "end": session["end"],
                "start_known": session["start_known"],
                "end_known": session["end_known"],
                "kills": int(session["kills"]),
                "deaths": int(session["deaths"]),
            }
            for session in reversed(sessions)
        ]
        return rows

    @staticmethod
    def _window(
        since: float | None,
        until: float | None,
        sessions: list[dict[str, Any]],
        now: float,
    ) -> tuple[float | None, float | None]:
        if since is None and until is None:
            if not sessions:
                return None, None
            last = sessions[0]
            start = last["start"]
            end = last["end"] if last["end"] is not None else now
            return start, end
        if since is not None and until is None:
            return since, now
        if since is None and until is not None:
            return 0, until
        return since, until

    def _window_events(
        self,
        own: list[dict[str, Any]],
        killer_events: list[dict[str, Any]],
        groups: list[dict[str, Any]],
        incidents: list[dict[str, Any]],
        since: float | None,
        until: float | None,
    ) -> tuple[list[dict[str, Any]], bool]:
        combined: list[dict[str, Any]] = []
        for event in (*own, *killer_events, *groups, *incidents):
            t = float(event["t"])
            if since is not None and t < since:
                continue
            if until is not None and t > until:
                continue
            combined.append(event)
        ordered = [
            event
            for _index, event in sorted(
                enumerate(combined), key=lambda pair: (float(pair[1]["t"]), pair[0])
            )
        ]
        if len(ordered) <= MAX_EVENTS:
            return ordered, False
        important = [event for event in ordered if event.get("important")]
        if len(important) > MAX_EVENTS:
            return important[-MAX_EVENTS:], True
        need = MAX_EVENTS - len(important)
        rest = [event for event in ordered if not event.get("important")]
        selected = {id(event) for event in important}
        if need > 0:
            selected.update(id(event) for event in rest[-need:])
        return [event for event in ordered if id(event) in selected], True

    def _player_name(
        self, central: Any, server_id: str, steam64: str, last_event_name: str
    ) -> str:
        try:
            profile = (central.steam_profiles() or {}).get(steam64) or {}
        except Exception:  # noqa: BLE001
            profile = {}
        name = str(profile.get("name") or "").strip()
        if not name:
            try:
                name = str((central.dayz_names() or {}).get(steam64) or "").strip()
            except Exception:  # noqa: BLE001
                name = ""
        if not name:
            try:
                name = str(central.dayz_name(server_id, steam64) or "").strip()
            except Exception:  # noqa: BLE001
                name = ""
        if not name:
            name = str(last_event_name or "").strip()
        return name
