"""Cuerpo de `POST /agent/v1/snapshot` (`docs/AGENT-PROTOCOL.md`).

Se construye a partir de un `Panel` ya existente:

- `state`: `Panel.build_state()` sin `incidents` y sin `players[].steam_name`
  ni `players[].avatar_url` (el central los rellena).
- `map`: el resultado de `sources.mapdata.build_map`, sin imagen (esa la sirve
  el panel, no viaja en el snapshot).
- `events`: entradas de `ServerLog` posteriores a `after` (como mucho
  `EVENTS_LIMIT`) y el cursor nuevo. El cursor es estable y monotónico dentro
  del proceso (`sources/serverlog.py:ServerLog.since`).
- `incidents`: incidencias abiertas del motor local, con los `kind` del
  contrato (`read_only`, `save_failed`, `build_blocked`, `drop_blocked`,
  `flag_expiring`).

Nada de este módulo toca la red: el `runner` envía el cuerpo.
"""

from __future__ import annotations

import datetime as dt
import time
from typing import Any, Callable

from .. import __version__, audit, incidents as incidents_engine
from ..sources import groups as groups_source
from ..sources import heartbeat
from ..sources import mapdata
from .config import AgentConfig

#: Tope de eventos por snapshot (contrato).
EVENTS_LIMIT = 500

#: `rule` del motor local -> `kind` del contrato.
INCIDENT_KINDS: dict[str, str] = {
    incidents_engine.RULE_MOD_READ_ONLY: "read_only",
    incidents_engine.RULE_SAVE_FAILED: "save_failed",
    incidents_engine.RULE_BUILD_BLOCKED: "build_blocked",
    incidents_engine.RULE_DROP_BLOCKED: "drop_blocked",
    incidents_engine.RULE_FLAG_EXPIRING: "flag_expiring",
}


def iso_z(stamp: float | None) -> str | None:
    """Epoch -> ISO-8601 UTC con `Z` (formato del contrato)."""
    if stamp is None:
        return None
    moment = dt.datetime.fromtimestamp(float(stamp), dt.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def open_incidents(cfg) -> list[dict[str, Any]]:
    """Incidencias abiertas (o vistas) de las reglas del motor local."""
    rows = audit.list_incidents(cfg.db_path, state="open", limit=200)
    out: list[dict[str, Any]] = []
    for row in rows:
        item = incidents_engine.incident_json(row)
        kind = INCIDENT_KINDS.get(str(item.get("rule") or ""))
        if kind is None:
            continue  # reglas de V3 (solape del panel): no las publica el agente F1
        out.append(
            {
                "id": item["id"],
                "kind": kind,
                "severity": item["severity"],
                "title": item["title"],
                "opened_at": iso_z(item.get("opened_at")),
                "details": item.get("evidence") or {},
            }
        )
    return out


class SnapshotBuilder:
    """Arma snapshots de un servidor y lleva el `seq` del contrato.

    `seq` cuenta snapshots construidos desde que arranca el proceso (un
    reinicio vuelve a 1); se incrementa con cada `build`, aunque el envío
    falle, igual que «increments by 1 per snapshot» del contrato.
    """

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock if clock is not None else time.time
        self.seq = 0

    def build(self, panel, agent: AgentConfig, *, after: str | None = None) -> dict[str, Any]:
        cfg = panel.cfg
        self.seq += 1

        state = panel.build_state()
        # Contrato: el central rellena los nombres/avatares de Steam y las
        # incidencias viajan aparte (solo las abiertas del motor local).
        state.pop("incidents", None)
        for player in state.get("players") or ():
            if isinstance(player, dict):
                player.pop("steam_name", None)
                player.pop("avatar_url", None)

        # `build_state` ya ha sondeado el ADM y RCon (caché corta): se reutiliza
        # lo leído, igual que `routes/map.py`, para no duplicar lecturas.
        gstate = groups_source.read_groups(cfg.dayz.profile_dir)
        adm_state = panel.tailer.poll()
        # RCon y, si falla, los conectados de `players.json` (BRIEF §2).
        online_guids = panel.online_guids()
        world = heartbeat.read_heartbeat(cfg.dayz.profile_dir).world
        map_body = mapdata.build_map(cfg, gstate, adm_state.latest, online_guids, world=world)

        items, cursor = panel.serverlog.since(after, limit=EVENTS_LIMIT)

        return {
            "server_id": agent.server_id,
            "agent_id": agent.id,
            "agent_version": __version__,
            "sent_at": iso_z(self._clock()),
            "seq": self.seq,
            "state": state,
            "map": map_body,
            "events": {"after": after, "items": items, "cursor": cursor},
            "incidents": open_incidents(cfg),
        }
