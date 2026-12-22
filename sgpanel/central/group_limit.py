"""Alerta «máximo de jugadores por grupo» (regla del central).

Más de `[incidents] group_online_max` miembros de un mismo grupo conectados
durante `group_online_minutes` minutos seguidos abre una incidencia crítica del
central. Una incidencia por episodio: la clave lleva el servidor y el inicio del
episodio, así una reconexión corta no la parte en dos y un cierre a mano no la
resucita hasta el episodio siguiente.

El estado de cada episodio en curso vive en una tabla propia de la BD del
central (`group_limit_state`) para sobrevivir a un reinicio.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import audit, incidents
from ..sources.groups import NAMELESS, visible_name

RULE = "group_online_limit"

#: Segundos por debajo del máximo que hacen falta para cerrar una incidencia abierta.
CLOSE_TOLERANCE_SECONDS = 120.0
#: Tiempo sin datos que reinicia la cuenta de un episodio aún no abierto.
GAP_FLOOR_SECONDS = 120.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS group_limit_state (
    server_id   TEXT NOT NULL,
    group_id    TEXT NOT NULL,
    since       REAL NOT NULL,
    last_at     REAL NOT NULL,
    below_since REAL,
    peak        INTEGER NOT NULL DEFAULT 0,
    opened      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (server_id, group_id)
);
"""


def init_db(db_path: str | Path) -> None:
    """Crea la tabla de estado de la regla (aditiva e idempotente)."""
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _load_rows(db_path: str | Path, server_id: str) -> dict[str, dict[str, Any]]:
    conn = audit.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT server_id, group_id, since, last_at, below_since, peak, opened "
            "FROM group_limit_state WHERE server_id = ?",
            (server_id,),
        ).fetchall()
    finally:
        conn.close()
    return {str(row["group_id"]): dict(row) for row in rows}


def _upsert(
    db_path: str | Path,
    server_id: str,
    group_id: str,
    *,
    since: float,
    last_at: float,
    below_since: float | None,
    peak: int,
    opened: int,
) -> None:
    conn = audit.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO group_limit_state "
            "(server_id, group_id, since, last_at, below_since, peak, opened) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(server_id, group_id) DO UPDATE SET "
            "since = excluded.since, last_at = excluded.last_at, "
            "below_since = excluded.below_since, peak = excluded.peak, "
            "opened = excluded.opened",
            (server_id, group_id, float(since), float(last_at), below_since, int(peak), int(opened)),
        )
        conn.commit()
    finally:
        conn.close()


def _delete(db_path: str | Path, server_id: str, group_id: str) -> None:
    conn = audit.connect(db_path)
    try:
        conn.execute(
            "DELETE FROM group_limit_state WHERE server_id = ? AND group_id = ?",
            (server_id, group_id),
        )
        conn.commit()
    finally:
        conn.close()


def _clear_states(db_path: str | Path) -> None:
    conn = audit.connect(db_path)
    try:
        conn.execute("DELETE FROM group_limit_state")
        conn.commit()
    finally:
        conn.close()


def _members_online(row: dict[str, Any]) -> list[dict[str, str]]:
    """Miembros conectados de la fila de la foto, en su orden."""
    members = row.get("members")
    if not isinstance(members, list):
        return []
    out: list[dict[str, str]] = []
    for member in members:
        if not isinstance(member, dict) or member.get("online") is not True:
            continue
        out.append(
            {
                "steam64": str(member.get("steam64") or ""),
                "name": str(member.get("name") or ""),
            }
        )
    return out


def _reliable_list(health: dict[str, Any]) -> bool:
    """¿La foto trae una lista fiable de conectados?"""
    groups_health = health.get("groups")
    if not isinstance(groups_health, dict) or groups_health.get("status") != "ok":
        return False
    if "online_source" in health:
        return health.get("online_source") in ("slplayers", "rcon")
    # Agente viejo sin `online_source`: vale si RCon respondió.
    rcon = health.get("rcon")
    return isinstance(rcon, dict) and rcon.get("ok") is True


def _close_all(db_path: str | Path, now: float) -> int:
    closed = 0
    for incident in audit.active_incidents(db_path, RULE):
        incidents._close_incident(  # noqa: SLF001 - misma pieza que las demás reglas
            db_path, incident, now, note="el grupo ya no pasa del máximo"
        )
        closed += 1
    return closed


def evaluate(cfg: Any, store: Any, now: float) -> dict[str, Any]:
    """Un ciclo de la regla. Resumen con `opened`, `updated` y `closed`."""
    moment = float(now)
    db_path = Path(cfg.db_path)
    init_db(db_path)
    limit = int(cfg.incidents.group_online_max)
    summary: dict[str, Any] = {"opened": 0, "updated": 0, "closed": 0}
    if limit <= 0:
        summary["closed"] = _close_all(db_path, moment)
        _clear_states(db_path)
        return summary

    window = float(cfg.incidents.group_online_minutes) * 60.0
    gap_limit = max(GAP_FLOOR_SECONDS, 3.0 * float(cfg.incidents.interval_seconds))

    for server in store.spec.servers:
        server_id = server.id
        if not store.is_fresh(server_id, moment):
            continue
        snap = store.photo(server_id) or {}
        state = snap.get("state")
        if not isinstance(state, dict):
            continue
        health = state.get("health")
        if not isinstance(health, dict) or not _reliable_list(health):
            # Sin lista fiable: ni abre, ni cierra, ni reinicia.
            continue

        photo: dict[str, dict[str, Any]] = {}
        raw_groups = state.get("groups")
        if isinstance(raw_groups, list):
            for row in raw_groups:
                if not isinstance(row, dict):
                    continue
                group_id = str(row.get("id") or "")
                if group_id:
                    photo[group_id] = row

        rows = _load_rows(db_path, server_id)
        for group_id in set(rows) | set(photo):
            row = photo.get(group_id)
            online_members = _members_online(row) if row is not None else []
            online = len(online_members)
            tracked = rows.get(group_id)

            if online > limit:
                if tracked is None:
                    since = moment
                    peak = online
                    opened = 0
                else:
                    since = float(tracked["since"])
                    opened = int(tracked["opened"])
                    if not opened and moment - float(tracked["last_at"]) > gap_limit:
                        # El tiempo sin datos no cuenta.
                        since = moment
                        peak = online
                    else:
                        peak = max(int(tracked["peak"]), online)

                if moment - since >= window:
                    key = incidents.entity_key(
                        "group", group_id, suffix=f"{server_id}:{int(since)}"
                    )
                    group_name = str(row.get("name") or "") if row is not None else ""
                    display = visible_name(group_name.strip()) or NAMELESS
                    title = f"{display}: {online} conectados (máximo {limit})"
                    evidence = {
                        "server_id": server_id,
                        "group_id": group_id,
                        "group_name": group_name,
                        "limit": limit,
                        "minutes": float(cfg.incidents.group_online_minutes),
                        "online": online,
                        "peak": peak,
                        "since": since,
                        "checked_at": moment,
                        "members": online_members,
                    }
                    created = incidents._open_or_touch_incident(  # noqa: SLF001
                        db_path,
                        rule=RULE,
                        kind="group",
                        key=key,
                        title=title,
                        evidence=evidence,
                        now=moment,
                        reopen=False,
                        first_event_at=since,
                        last_event_at=moment,
                    )
                    opened = 1
                    if created:
                        summary["opened"] += 1
                    elif audit.find_active_incident(db_path, RULE, key) is not None:
                        summary["updated"] += 1
                    store.set_incident_server(key, server_id, accounts=[], now=moment)

                _upsert(
                    db_path,
                    server_id,
                    group_id,
                    since=since,
                    last_at=moment,
                    below_since=None,
                    peak=peak,
                    opened=opened,
                )
                continue

            if tracked is None:
                continue
            if int(tracked["opened"]):
                below_since = tracked["below_since"]
                if below_since is None:
                    below_since = moment
                if moment - float(below_since) >= CLOSE_TOLERANCE_SECONDS:
                    since = float(tracked["since"])
                    key = incidents.entity_key(
                        "group", group_id, suffix=f"{server_id}:{int(since)}"
                    )
                    active = audit.find_active_incident(db_path, RULE, key)
                    if active is not None:
                        incidents._close_incident(  # noqa: SLF001
                            db_path,
                            active,
                            moment,
                            note="el grupo ya no pasa del máximo",
                        )
                        summary["closed"] += 1
                    _delete(db_path, server_id, group_id)
                else:
                    _upsert(
                        db_path,
                        server_id,
                        group_id,
                        since=float(tracked["since"]),
                        last_at=float(tracked["last_at"]),
                        below_since=float(below_since),
                        peak=int(tracked["peak"]),
                        opened=1,
                    )
            else:
                # Bajó antes de abrir: la cuenta empieza de cero.
                _delete(db_path, server_id, group_id)

    return summary
