"""Historial de los grupos del mod (regla del central, solo backend).

Los cambios llegan por dos caminos:

- Las fotos: cada foto buena se compara con la anterior. Dice qué cambió, pero no
  quién lo hizo, y no ve lo que pasa entre dos fotos.
- El registro de eventos del mod (`mod_events`): cada cambio con su autor y su
  hora. Solo lo escriben los servidores con una versión del mod que lo tenga y
  `m_EventsEnabled` encendido; en los demás todo sale de las fotos.

El mismo cambio puede llegar por los dos y en cualquier orden, así que cada uno
busca la fila del otro antes de añadir la suya (`_find`). Se guardan:

- `group_events`: un evento por cambio (alta, baja, miembro, líder, nombre,
  nivel y bandera).
- `group_baselines`: la última foto buena de los grupos de cada servidor.

Las tablas y la columna `source` son aditivas: una versión anterior del panel
arranca con ellas en la BD y las ignora. El historial no caduca (ocupa muy poco).
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import audit
from ..config import STEAM64_RE
from ..sources import events as mod_log
from ..sources.groups import TEMP_NAME
from .store import decode_before, encode_before

SCHEMA = """
CREATE TABLE IF NOT EXISTS group_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id   TEXT NOT NULL,
    group_id    TEXT NOT NULL,
    at          REAL NOT NULL,
    not_before  REAL,
    kind        TEXT NOT NULL,
    group_name  TEXT NOT NULL DEFAULT '',
    steam64     TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL DEFAULT '',
    data        TEXT NOT NULL DEFAULT '{}',
    source      TEXT NOT NULL DEFAULT 'photo'
);
CREATE INDEX IF NOT EXISTS idx_group_events_server
    ON group_events(server_id, id);
CREATE INDEX IF NOT EXISTS idx_group_events_group
    ON group_events(server_id, group_id, id);
-- Cada página va por hora, y el historial no caduca: sin este, las ordena todas para enseñar 50.
CREATE INDEX IF NOT EXISTS idx_group_events_at
    ON group_events(server_id, at, id);

CREATE TABLE IF NOT EXISTS group_baselines (
    server_id TEXT PRIMARY KEY,
    at        REAL NOT NULL,
    saved_at  REAL NOT NULL,
    groups    TEXT NOT NULL DEFAULT '[]'
);
"""

#: Un cambio de una foto a la siguiente con más de este hueco lleva `not_before`.
NOT_BEFORE_GAP_SECONDS = 120.0
#: Antigüedad máxima para ampliar un evento de bandera en vez de crear otro.
FLAG_EXTEND_SECONDS = 600.0
#: Margen sobre el tiempo transcurrido para considerar que subieron la bandera.
FLAG_MARGIN_SECONDS = 600.0
#: Si no cambia nada, como mucho se refresca `at` en disco cada este tiempo.
BASELINE_DISK_SECONDS = 60.0

#: Tipo del registro del mod -> `kind` del historial (`docs/SPEC-V2.md` §3).
MOD_KINDS = {
    "group_created": "created",
    "group_renamed": "renamed",
    "group_dissolved": "dissolved",
    "member_added": "joined",
    "member_removed": "left",
    "leader_changed": "leader",
    "flag_upgraded": "tier",
    "flag_raised": "flag_raised",
    "flag_lowered": "flag_lowered",
}
FLAG_KINDS = ("flag_raised", "flag_lowered")
#: Lo que puede separar un evento del mod de la foto que enseña lo mismo: el mod
#: tarda hasta 10 min en guardar los grupos, y entre dos fotos caben otros 2.
MATCH_SECONDS = 720.0
#: Desfase con el reloj del servidor del juego a partir del cual se corrige la hora.
CLOCK_SKEW_SECONDS = 60.0

MAX_LIMIT = 200
DEFAULT_LIMIT = 50
MAX_GROUP_ID_CHARS = 200


def init_db(db_path: str | Path) -> None:
    """Crea las tablas del historial (aditivas e idempotentes)."""
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(group_events)")}
        if "source" not in columns:
            conn.execute("ALTER TABLE group_events ADD COLUMN source TEXT NOT NULL DEFAULT 'photo'")
        conn.commit()
    finally:
        conn.close()


def _iso(stamp: float | None) -> str | None:
    """ISO 8601 UTC con `Z` (el formato del contrato)."""
    if stamp is None:
        return None
    return dt.datetime.fromtimestamp(float(stamp), dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _iso_exact(stamp: float) -> str:
    """Como `_iso`, con milésimas si las hay: ordenar por `at` da el orden de la base."""
    moment = dt.datetime.fromtimestamp(float(stamp), dt.timezone.utc)
    text = moment.isoformat(timespec="milliseconds" if moment.microsecond >= 1000 else "seconds")
    return text.replace("+00:00", "Z")


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(raw: Any, default: Any) -> Any:
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _member_entries(group: dict[str, Any]) -> list[dict[str, str]]:
    """Miembros del grupo como `{"steam64", "name"}`, en el orden de la foto."""
    members = group.get("members")
    if not isinstance(members, list):
        return []
    out: list[dict[str, str]] = []
    for member in members:
        if not isinstance(member, dict):
            continue
        steam64 = str(member.get("steam64") or "")
        if not steam64:
            continue
        out.append({"steam64": steam64, "name": str(member.get("name") or "")})
    return out


def _member_map(group: dict[str, Any]) -> dict[str, str]:
    return {entry["steam64"]: entry["name"] for entry in _member_entries(group)}


def _leader(group: dict[str, Any]) -> dict[str, str]:
    uid = str(group.get("leader_uid") or "")
    name = str(group.get("leader_name") or "")
    if not name:
        name = _member_map(group).get(uid, "")
    return {"steam64": uid, "name": name}


def _flag_epoch(group: dict[str, Any]) -> float | None:
    """`flag_expires_at` como epoch positivo, o `None` si es 0/null/raro."""
    value = group.get("flag_expires_at")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number > 0 else None


def _flag_iso(group: dict[str, Any]) -> str | None:
    value = _flag_epoch(group)
    return _iso(value) if value is not None else None


def _group_snapshot(group: dict[str, Any]) -> dict[str, Any]:
    return {
        "tier": group.get("tier"),
        "leader": _leader(group),
        "members": _member_entries(group),
        "flag_expires_at": _flag_iso(group),
    }


def _group_rows(state: Any) -> list[dict[str, Any]]:
    rows = state.get("groups") if isinstance(state, dict) else None
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict) and str(row.get("id") or "")]


def _player_names(state: Any, groups: list[dict[str, Any]]) -> dict[str, str]:
    """Nombre de cada Steam64: el de su grupo y, si no tiene, el de la foto."""
    names: dict[str, str] = {}
    players = state.get("players") if isinstance(state, dict) else None
    for player in players if isinstance(players, list) else []:
        if isinstance(player, dict) and player.get("steam64"):
            name = str(player.get("dayz_name") or player.get("name") or "")
            names[str(player["steam64"])] = name
    for group in groups:
        names.update({steam64: name for steam64, name in _member_map(group).items() if name})
    return names


def _people(data: dict[str, Any]) -> list[dict[str, str]]:
    """Las personas que salen en los datos de una fila: autor, líder, miembros…"""
    found: list[Any] = []
    for value in data.values():
        found += value if isinstance(value, list) else [value]
    return [person for person in found if isinstance(person, dict) and person.get("steam64")]


def _merge(event: dict[str, Any], photo: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Los dos relatos del mismo cambio en uno: `(name, data)`.

    Cada uno trae `steam64`, `name` y `data`. Manda el evento; lo que no sabe (una
    clave a None o el nombre de alguien) lo pone la foto, siempre a la misma persona.
    """
    told = {key: value for key, value in event["data"].items() if value is not None}
    data = {**event["data"], **photo["data"], **told}
    names = {who["steam64"]: who["name"] for who in (photo, *_people(photo["data"])) if who["name"]}
    for who in _people(data):
        who["name"] = who["name"] or names.get(who["steam64"], "")
    return event["name"] or names.get(event["steam64"], ""), data


def _mod_change(
    event: mod_log.EventRow, group: dict[str, Any], names: dict[str, str]
) -> tuple[str, dict[str, str], dict[str, Any], dict[str, Any]] | None:
    """Evento del mod -> `(kind, a quién le pasa, data, data que falta sin foto)`.

    `group` es lo último que se sabe del grupo. None si al evento le falta algo
    imprescindible: ese cambio se queda con lo que deduzcan las fotos.
    """
    doc = event.payload
    kind = MOD_KINDS.get(event.kind)

    def person(value: Any) -> dict[str, str]:
        steam64 = value if isinstance(value, str) and STEAM64_RE.fullmatch(value) else ""
        return {"steam64": steam64, "name": names.get(steam64, "")}

    def number(key: str) -> int | None:
        value = doc.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    subject = {"steam64": "", "name": ""}
    data: dict[str, Any] = {}
    missing: dict[str, Any] = {}
    # Lo que el evento no traiga se queda como lo dedujo la foto.
    author = person(doc.get("by"))
    if author["steam64"]:
        data["by"] = author
    elif doc.get("by") in ("admin", "system"):
        data["by"] = doc["by"]
    for key in ("reason", "how"):
        if isinstance(doc.get(key), str):
            data[key] = doc[key]

    if kind in ("joined", "left", "leader"):
        subject = person(event.uid)
        if not subject["steam64"]:
            return None
        if kind == "leader":
            data["from"] = person(doc.get("from"))
    elif kind == "created":
        # Solo quien lo fundó: los demás tienen su propio `member_added`.
        if not author["steam64"]:
            return None
        subject = author
        data.update(tier=number("tier"), leader=author, members=[author])
        missing = {"tier": None, "flag_expires_at": _flag_iso(group)}
    elif kind == "renamed":
        if not isinstance(doc.get("name"), str) or not doc["name"]:
            return None
        data.update({"from": "", "to": doc["name"]})
    elif kind == "dissolved":
        missing = {"tier": group.get("tier", number("tier"))}
        if "id" in group:
            missing.update(leader=_leader(group), members=_member_entries(group))
    elif kind == "tier":
        if number("from") is None or number("to") is None:
            return None
        data.update({"from": number("from"), "to": number("to")})
    elif kind in FLAG_KINDS:
        expires = _flag_iso({"flag_expires_at": number("expires_at")})
        data.update(to=expires, percent_from=number("from"), percent_to=number("to"))
        missing = {"from": None, "to": None}
    else:
        return None
    data = {key: value for key, value in data.items() if value is not None}
    return str(kind), subject, data, missing


def _content_signature(groups: list[dict[str, Any]]) -> str:
    """Contenido de `groups` sin lo que cambia sin guardar el fichero.

    Se excluyen `members[].online` y `members_online`; el resto (incluido
    `deployed_count`) es lo que dice si el mod volvió a guardar.
    """
    cleaned: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        row = {key: value for key, value in group.items() if key != "members_online"}
        members = row.get("members")
        if isinstance(members, list):
            member_rows = [
                {key: value for key, value in member.items() if key != "online"}
                if isinstance(member, dict)
                else member
                for member in members
            ]
            row["members"] = sorted(
                member_rows,
                key=lambda item: str(item.get("steam64") or "")
                if isinstance(item, dict)
                else "",
            )
        cleaned.append(row)
    cleaned.sort(key=lambda item: str(item.get("id") or ""))
    return json.dumps(cleaned, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class HistoryStore:
    """Compara fotos de grupos y sirve su historial."""

    def __init__(self, db_path: str | Path, clock: Callable[[], float] = time.time) -> None:
        self.db_path = Path(db_path)
        self._clock = clock
        self._lock = threading.Lock()
        init_db(self.db_path)
        self._baselines: dict[str, dict[str, Any]] = self._load_baselines()
        self._revisions: dict[str, int] = {}

    # -- carga y persistencia de la última foto ---------------------------
    def _load_baselines(self) -> dict[str, dict[str, Any]]:
        conn = audit.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT server_id, at, saved_at, groups FROM group_baselines"
            ).fetchall()
        finally:
            conn.close()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            groups = _loads(row["groups"], [])
            out[str(row["server_id"])] = {
                "at": float(row["at"]),
                "saved_at": float(row["saved_at"]),
                "groups": [group for group in groups if isinstance(group, dict)],
                "last_disk_at": float(row["at"]),
            }
        return out

    def _save_baseline(
        self, conn: Any, server_id: str, at: float, saved_at: float, groups: list[dict[str, Any]]
    ) -> None:
        conn.execute(
            "INSERT INTO group_baselines (server_id, at, saved_at, groups) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(server_id) DO UPDATE SET at = excluded.at, "
            "saved_at = excluded.saved_at, groups = excluded.groups",
            (server_id, float(at), float(saved_at), _dumps(groups)),
        )

    # -- escritura --------------------------------------------------------
    def record(self, server_id: str, state: dict[str, Any], now: float) -> None:
        """Compara la foto con la anterior buena y guarda lo que cambió."""
        moment = float(now)
        if not isinstance(state, dict):
            return
        health = state.get("health")
        if not isinstance(health, dict):
            return
        groups_health = health.get("groups")
        if not isinstance(groups_health, dict) or groups_health.get("status") != "ok":
            return
        current = copy.deepcopy(_group_rows(state))

        server = str(server_id)
        with self._lock:
            previous = self._baselines.get(server)
            conn = audit.connect(self.db_path)
            try:
                if previous is None:
                    for group in current:
                        self._insert_event(
                            conn,
                            server,
                            group_id=str(group.get("id") or ""),
                            at=moment,
                            not_before=None,
                            kind="first_seen",
                            group_name=str(group.get("name") or ""),
                            steam64="",
                            name="",
                            data=_group_snapshot(group),
                        )
                    saved_at = moment
                    content_changed = True
                else:
                    prev_groups = previous["groups"]
                    prev_at = float(previous["at"])
                    prev_saved_at = float(previous["saved_at"])
                    not_before = prev_at if moment - prev_at > NOT_BEFORE_GAP_SECONDS else None
                    content_changed = _content_signature(prev_groups) != _content_signature(
                        current
                    )
                    self._diff_groups(
                        conn,
                        server,
                        prev_groups,
                        current,
                        now=moment,
                        not_before=not_before,
                        prev_saved_at=prev_saved_at,
                    )
                    saved_at = moment if content_changed else prev_saved_at
                conn.commit()
            finally:
                conn.close()

            should_write = (
                previous is None
                or content_changed
                or moment - float(previous["last_disk_at"]) >= BASELINE_DISK_SECONDS
            )
            last_disk_at = (
                float(previous["last_disk_at"]) if previous is not None else moment
            )
            self._baselines[server] = {
                "at": moment,
                "saved_at": saved_at,
                "groups": current,
                "last_disk_at": moment if should_write else last_disk_at,
            }
            if should_write:
                conn = audit.connect(self.db_path)
                try:
                    self._save_baseline(conn, server, moment, saved_at, current)
                    conn.commit()
                finally:
                    conn.close()

    # -- eventos del mod --------------------------------------------------
    def revision(self, server_id: str) -> int:
        """Cambia cuando los eventos del mod tocan el historial, aunque la foto sea igual."""
        return self._revisions.get(str(server_id), 0)

    def record_mod_events(self, server_id: str, payload: dict[str, Any], now: float) -> str:
        """Anota los eventos del mod que trae la foto y devuelve hasta dónde se tienen.

        Solo se acepta el lote que sigue justo donde se quedó el anterior, y el
        cursor se guarda en la misma transacción que las filas: un reenvío no
        repite nada y un fallo a medias no pierde nada. "" = ninguno todavía.
        """
        server = str(server_id)
        moment = float(now)
        cursor_key = f"group_events_cursor:{server}"
        batch = payload.get("mod_events")
        batch = batch if isinstance(batch, dict) else {}
        cursor, items = batch.get("cursor"), batch.get("items")
        sent_at = mod_log.parse_time(payload.get("sent_at"))
        skew = moment - sent_at if sent_at is not None else 0.0
        if abs(skew) <= CLOCK_SKEW_SECONDS:
            skew = 0.0
        state = payload.get("state")
        with self._lock:
            stored = audit.get_state(self.db_path, cursor_key)
            if batch.get("after") != stored or cursor == stored:
                return stored
            if not isinstance(cursor, str) or not isinstance(items, list):
                return stored
            groups = [*self._baselines.get(server, {}).get("groups", []), *_group_rows(state)]
            names = _player_names(state, groups)
            known = {str(group["id"]): group for group in groups}
            conn = audit.connect(self.db_path)
            try:
                second, step = -1.0, 0
                for item in items:
                    event = mod_log.parse_event(item)
                    if event is None or not event.grp:
                        continue
                    name = event.payload.get("name")
                    group = known.get(event.grp, {"name": name if isinstance(name, str) else ""})
                    change = _mod_change(event, group, names)
                    if change is not None:
                        # Dentro del mismo segundo manda el orden del registro.
                        at = min(event.at + skew, moment)
                        step = step + 1 if at == second else 0
                        second = at
                        at += step / 1000
                        self._apply_mod_change(conn, server, event.grp, at, group, *change)
                conn.execute(
                    "INSERT INTO kv (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (cursor_key, cursor),
                )
                conn.commit()
            finally:
                conn.close()
            if items:
                self._revisions[server] = self.revision(server) + 1
            return cursor

    def _apply_mod_change(
        self,
        conn: Any,
        server_id: str,
        group_id: str,
        at: float,
        group: dict[str, Any],
        kind: str,
        subject: dict[str, str],
        data: dict[str, Any],
        missing: dict[str, Any],
    ) -> None:
        """Completa la fila que ya dedujo una foto o, si no la hay, añade la suya."""
        if kind == "renamed":
            group_name = str(data["to"])
            # El nombre definitivo vale para lo que pasó antes de ponerlo.
            conn.execute(
                "UPDATE group_events SET group_name = ? WHERE server_id = ? AND group_id = ? "
                "AND (group_name = '' OR substr(group_name, 1, ?) = ?)",
                (group_name, server_id, group_id, len(TEMP_NAME), TEMP_NAME),
            )
        else:
            group_name = str(group.get("name") or "")
            if not group_name or group_name.startswith(TEMP_NAME):
                group_name = self._last_group_name(conn, server_id, group_id) or group_name
        found = self._find(
            conn,
            server_id,
            group_id,
            (kind,),
            steam64=subject["steam64"],
            sources=("photo",),
            start=at,
            end=at,
        )
        if found is None:
            self._insert_event(
                conn,
                server_id,
                group_id=group_id,
                at=at,
                not_before=None,
                kind=kind,
                group_name=group_name,
                steam64=subject["steam64"],
                name=subject["name"],
                data={**missing, **data},
                source="mod",
            )
            return
        name, data = _merge({**subject, "data": data}, found)
        conn.execute(
            "UPDATE group_events SET at = ?, not_before = NULL, group_name = ?, "
            "steam64 = ?, name = ?, data = ?, source = ? WHERE id = ?",
            (
                float(at),
                group_name or found["group_name"],
                subject["steam64"],
                name,
                _dumps({**missing, **data}),
                # Una subida puede salir en varias fotos: su evento las explica todas.
                "mod" if kind in FLAG_KINDS else "both",
                found["id"],
            ),
        )

    def _last_group_name(self, conn: Any, server_id: str, group_id: str) -> str:
        """El nombre del grupo según su historial, si la última foto no lo tiene."""
        row = conn.execute(
            "SELECT group_name FROM group_events WHERE server_id = ? AND group_id = ? "
            "AND group_name <> '' AND substr(group_name, 1, ?) <> ? "
            "ORDER BY at DESC, id DESC LIMIT 1",
            (server_id, group_id, len(TEMP_NAME), TEMP_NAME),
        ).fetchone()
        return "" if row is None else str(row["group_name"])

    def _find(
        self,
        conn: Any,
        server_id: str,
        group_id: str,
        kinds: tuple[str, ...],
        *,
        steam64: str,
        sources: tuple[str, ...],
        start: float,
        end: float,
    ) -> dict[str, Any] | None:
        """La fila del mismo cambio que llegó por el otro camino, o None.

        `start`-`end` es cuándo pasó; si encajan varias, la más cercana. Un grupo se
        crea una vez, así que ahí no se mira la persona: la foto pone al líder que
        hubiera en ese momento.
        """
        row = conn.execute(
            "SELECT id, group_name, steam64, name, data FROM group_events "
            "WHERE server_id = ? AND group_id = ? "
            f"AND kind IN ({', '.join('?' for _ in kinds)}) "
            f"AND source IN ({', '.join('?' for _ in sources)}) "
            "AND (kind = 'created' OR steam64 = ?) "
            "AND COALESCE(not_before, at) <= ? AND at >= ? "
            "ORDER BY ABS(at - ?), id DESC LIMIT 1",
            (
                server_id,
                group_id,
                *kinds,
                *sources,
                steam64,
                end + MATCH_SECONDS,
                start - MATCH_SECONDS,
                end,
            ),
        ).fetchone()
        return None if row is None else {**dict(row), "data": _loads(row["data"], {})}

    def _insert_event(
        self,
        conn: Any,
        server_id: str,
        *,
        group_id: str,
        at: float,
        not_before: float | None,
        kind: str,
        group_name: str,
        steam64: str,
        name: str,
        data: dict[str, Any],
        source: str = "photo",
    ) -> None:
        conn.execute(
            "INSERT INTO group_events "
            "(server_id, group_id, at, not_before, kind, group_name, steam64, name, data, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                server_id,
                group_id,
                float(at),
                None if not_before is None else float(not_before),
                kind,
                group_name,
                steam64,
                name,
                _dumps(data),
                source,
            ),
        )

    def _diff_groups(
        self,
        conn: Any,
        server_id: str,
        previous: list[dict[str, Any]],
        current: list[dict[str, Any]],
        *,
        now: float,
        not_before: float | None,
        prev_saved_at: float,
    ) -> None:
        prev_by_id = {str(group.get("id") or ""): group for group in previous}
        cur_by_id = {str(group.get("id") or ""): group for group in current}

        def emit(
            group_id: str,
            kind: str,
            *,
            group_name: str,
            steam64: str = "",
            name: str = "",
            data: dict[str, Any] | None = None,
        ) -> None:
            """Añade el cambio, si no lo ha contado ya un evento del mod."""
            told = self._find(
                conn,
                server_id,
                group_id,
                (kind,),
                steam64=steam64,
                sources=("mod",),
                start=now if not_before is None else not_before,
                end=now,
            )
            if told is not None:
                named = told["group_name"]
                if not named or named.startswith(TEMP_NAME):
                    named = group_name or named
                photo = {"steam64": steam64, "name": name, "data": data or {}}
                name, merged = _merge(told, photo)
                conn.execute(
                    "UPDATE group_events SET source = 'both', group_name = ?, name = ?, data = ? "
                    "WHERE id = ?",
                    (named, name, _dumps(merged), told["id"]),
                )
                return
            self._insert_event(
                conn,
                server_id,
                group_id=group_id,
                at=now,
                not_before=not_before,
                kind=kind,
                group_name=group_name,
                steam64=steam64,
                name=name,
                data=data or {},
            )

        for group in current:
            group_id = str(group.get("id") or "")
            name_now = str(group.get("name") or "")
            before = prev_by_id.get(group_id)
            if before is None:
                leader = _leader(group)
                emit(
                    group_id,
                    "created",
                    group_name=name_now,
                    steam64=leader["steam64"],
                    name=leader["name"],
                    data=_group_snapshot(group),
                )
                continue

            prev_members = _member_map(before)
            cur_members = _member_map(group)
            for steam64, member_name in cur_members.items():
                if steam64 not in prev_members:
                    emit(
                        group_id,
                        "joined",
                        group_name=name_now,
                        steam64=steam64,
                        name=member_name,
                    )
            for steam64, member_name in prev_members.items():
                if steam64 not in cur_members:
                    emit(
                        group_id,
                        "left",
                        group_name=name_now,
                        steam64=steam64,
                        name=member_name,
                    )

            old_leader = _leader(before)
            new_leader = _leader(group)
            if new_leader["steam64"] != old_leader["steam64"]:
                emit(
                    group_id,
                    "leader",
                    group_name=name_now,
                    steam64=new_leader["steam64"],
                    name=new_leader["name"],
                    data={"from": old_leader},
                )

            old_name = str(before.get("name") or "")
            if old_name != name_now:
                emit(
                    group_id,
                    "renamed",
                    group_name=name_now,
                    data={"from": old_name, "to": name_now},
                )

            old_tier = before.get("tier")
            new_tier = group.get("tier")
            tier_changed = old_tier != new_tier
            if tier_changed:
                emit(
                    group_id,
                    "tier",
                    group_name=name_now,
                    data={"from": old_tier, "to": new_tier},
                )

            if not tier_changed:
                self._maybe_flag(
                    conn,
                    server_id,
                    group_id,
                    before,
                    group,
                    group_name=name_now,
                    now=now,
                    not_before=not_before,
                    prev_saved_at=prev_saved_at,
                    emit=emit,
                )

        for group in previous:
            group_id = str(group.get("id") or "")
            if group_id in cur_by_id:
                continue
            emit(
                group_id,
                "dissolved",
                group_name=str(group.get("name") or ""),
                data={
                    "tier": group.get("tier"),
                    "leader": _leader(group),
                    "members": _member_entries(group),
                },
            )

    def _maybe_flag(
        self,
        conn: Any,
        server_id: str,
        group_id: str,
        before: dict[str, Any],
        after: dict[str, Any],
        *,
        group_name: str,
        now: float,
        not_before: float | None,
        prev_saved_at: float,
        emit: Callable[..., None],
    ) -> None:
        old_flag = _flag_epoch(before)
        new_flag = _flag_epoch(after)
        if old_flag is None or new_flag is None or new_flag == old_flag:
            return
        delta = new_flag - old_flag
        elapsed = now - prev_saved_at
        if delta > elapsed + FLAG_MARGIN_SECONDS:
            kind = "flag_raised"
        elif delta < -FLAG_MARGIN_SECONDS:
            kind = "flag_lowered"
        else:
            return
        # El mod ya contó lo que le pasó a la bandera. Mejorarla también la sube.
        told = self._find(
            conn,
            server_id,
            group_id,
            (*FLAG_KINDS, "tier"),
            steam64="",
            sources=("mod", "both"),
            start=now if not_before is None else not_before,
            end=now,
        )
        if told is not None:
            return
        new_iso = _iso(new_flag)
        last = conn.execute(
            "SELECT id, kind, at, data FROM group_events "
            "WHERE server_id = ? AND group_id = ? ORDER BY id DESC LIMIT 1",
            (server_id, group_id),
        ).fetchone()
        if (
            last is not None
            and str(last["kind"]) == kind
            and now - float(last["at"]) < FLAG_EXTEND_SECONDS
        ):
            data = _loads(last["data"], {})
            data["to"] = new_iso
            conn.execute(
                "UPDATE group_events SET data = ? WHERE id = ?",
                (_dumps(data), int(last["id"])),
            )
            return
        emit(
            group_id,
            kind,
            group_name=group_name,
            data={"from": _iso(old_flag), "to": new_iso},
        )

    # -- lectura ----------------------------------------------------------
    def group_events(
        self,
        server_id: str,
        *,
        group_id: str | None = None,
        steam64: str | None = None,
        before: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """JSON de `GET /api/servers/{id}/group-history`.

        `before` es el `next_before` de la página anterior: una posición, no una
        fila, porque un evento del mod puede cambiar de sitio la última que se leyó.
        """
        size = max(1, min(int(limit), MAX_LIMIT))
        clauses = ["server_id = ?"]
        params: list[Any] = [str(server_id)]
        if group_id:
            clauses.append("group_id = ?")
            params.append(str(group_id))
        if steam64:
            # `data` también lleva nombres, y un nombre puede imitar un Steam64: solo cuenta el campo.
            clauses.append(
                "(steam64 = ? OR (instr(data, ?) > 0 AND EXISTS (SELECT 1 FROM "
                "json_tree(CASE WHEN json_valid(data) THEN data ELSE '{}' END) "
                "WHERE key = 'steam64' AND atom = ?)))"
            )
            params.extend([str(steam64), f'"{steam64}"', str(steam64)])
        if before is not None:
            clauses.append("(at, id) < (?, ?)")
            params.extend(decode_before(before))
        # Sin `_lock`: lo tiene quien escribe hasta que el disco contesta, y quien lee no tiene por qué esperarlo.
        conn = audit.connect(self.db_path)
        try:
            first = conn.execute(
                "SELECT at FROM group_events WHERE server_id = ? ORDER BY id ASC LIMIT 1",
                (str(server_id),),
            ).fetchone()
            rows = conn.execute(
                "SELECT id, at, not_before, kind, group_id, group_name, steam64, name, data "
                f"FROM group_events WHERE {' AND '.join(clauses)} "
                "ORDER BY at DESC, id DESC LIMIT ?",
                (*params, size + 1),
            ).fetchall()
        finally:
            conn.close()
        next_before: str | None = None
        if len(rows) > size:
            rows = rows[:size]
            next_before = encode_before(rows[-1]["at"], rows[-1]["id"])
        items = [
            {
                "id": int(row["id"]),
                "at": _iso_exact(row["at"]),
                "not_before": _iso(row["not_before"]) if row["not_before"] is not None else None,
                "kind": str(row["kind"]),
                "group_id": str(row["group_id"]),
                "group_name": str(row["group_name"]),
                "steam64": str(row["steam64"]),
                "name": str(row["name"]),
                "data": _loads(row["data"], {}),
            }
            for row in rows
        ]
        return {
            "server_id": str(server_id),
            "started_at": _iso(first["at"]) if first is not None else None,
            "items": items,
            "next_before": next_before,
        }
