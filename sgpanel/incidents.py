"""Reglas del registro de eventos a la bandeja de incidencias (SPEC-V2 §4).

Cuatro reglas:

- `mod_read_only` (crítica): evento `read_only` sin guardado posterior de
  `groups.json`, o salud V1 roja (`corrupt_marker` o `groups.json` ilegible o
  ausente). Se cierra sola cuando la salud vuelve a verde **y** el mod ha
  guardado los grupos después del evento (mtime de `groups.json` > `t`).
- `save_failed` (crítica): eventos `save_failed`; todos los que lleguen
  mientras la incidencia siga abierta se agregan en ella (contador y última
  hora), no crean una por línea. Solo la cierra un admin.
- `build_blocked_daily` (aviso): suma de `count` de `build_blocked` con `kind` de
  colocación (`build`, `deploy` o desconocido) por jugador y día UTC >=
  `[incidents] build_blocked_per_day`.
- `drop_blocked_daily` (aviso): lo mismo para `kind = "drop"` (soltar en sitio
  prohibido, que pasa en partidas normales) con su propio umbral
  `[incidents] drop_blocked_per_day`. Una incidencia por jugador
  y día. Solo la cierra un admin.
- `flag_expiring` (aviso): grupo con `m_FlagExpiresAt > 0` que caduca en menos
  de `[incidents] flag_expiry_hours` y sin miembros conectados según RCon. Se
  cierra sola cuando la condición desaparece. Si RCon falla no se evalúa (ni
  abre ni cierra); si ningún grupo trae `m_FlagExpiresAt`, la regla está «no
  disponible» y la API lo dice.

La deduplicación es por (regla, clave de entidad) mientras la incidencia esté
abierta o vista (índice único parcial en `audit.SCHEMA`).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import audit, identity
from .config import Config
from .sources import events as events_source
from .sources import groups as groups_source

RULE_MOD_READ_ONLY = "mod_read_only"
RULE_SAVE_FAILED = "save_failed"
RULE_BUILD_BLOCKED = "build_blocked_daily"
RULE_DROP_BLOCKED = "drop_blocked_daily"
# `kind` de `build_blocked` que va a la regla de soltados; el resto, colocación.
DROP_KIND = "drop"
RULE_FLAG_EXPIRING = "flag_expiring"

# Tipos de evento del mod (§3). Solo `build_blocked_daily` se llama distinto que
# su evento: la regla suma por jugador y día, el evento es `build_blocked`.
EVENT_READ_ONLY = "read_only"
EVENT_SAVE_FAILED = "save_failed"
EVENT_BUILD_BLOCKED = "build_blocked"

RULE_ORDER = (
    RULE_MOD_READ_ONLY,
    RULE_SAVE_FAILED,
    RULE_BUILD_BLOCKED,
    RULE_DROP_BLOCKED,
    RULE_FLAG_EXPIRING,
)

SEVERITY = {
    RULE_MOD_READ_ONLY: "critical",
    RULE_SAVE_FAILED: "critical",
    RULE_BUILD_BLOCKED: "warning",
    RULE_DROP_BLOCKED: "warning",
    RULE_FLAG_EXPIRING: "warning",
}

SEVERITY_VALUES = ("critical", "warning")
STATE_VALUES = ("open", "seen", "closed", "all")

# `audit.kv`: id del último evento `save_failed` ya volcado a una incidencia.
SAVE_FAILED_BOOKMARK = "incidents_seen:save_failed"

POLL_INTERVAL_SECONDS = 30.0

FLAG_UNKNOWN_REASON = "el mod no informa de la caducidad de las banderas (m_FlagExpiresAt)"

CLOSED_BY_SYSTEM = "system"


class IncidentsError(ValueError):
    """Error controlado que la API traduce a HTTP con `status_code`."""

    status_code = 400

    def __init__(self, detail: str, status_code: int | None = None):
        super().__init__(detail)
        if status_code is not None:
            self.status_code = status_code

    @property
    def detail(self) -> str:
        return str(self)


def iso(stamp: float | None) -> str | None:
    if stamp is None:
        return None
    return dt.datetime.fromtimestamp(float(stamp), dt.timezone.utc).isoformat(timespec="seconds")


def utc_day_start(stamp: float) -> float:
    """Medianoche UTC (epoch) del día que contiene `stamp`."""
    moment = dt.datetime.fromtimestamp(float(stamp), dt.timezone.utc)
    midnight = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.timestamp()


def entity_key(kind: str, value: str, *, suffix: str = "") -> str:
    """Clave interna de entidad: `player:<steam64>[@<día>]`, `group:<id>`, `mod:mod`."""
    key = f"{kind}:{value}"
    return f"{key}@{suffix}" if suffix else key


def entity_json(kind: str, key: str) -> dict[str, Any]:
    """Enlace lógico de la incidencia con su entidad (§4)."""
    value = key.split(":", 1)[1] if ":" in key else key
    if kind == "player":
        return {"kind": "player", "steam64": value.split("@", 1)[0]}
    if kind == "group":
        return {"kind": "group", "id": value}
    return {"kind": "mod", "id": "mod"}


def incident_json(row: dict[str, Any]) -> dict[str, Any]:
    """Incidencia en la forma que consume la interfaz."""
    opened = row.get("opened_at")
    updated = row.get("updated_at")
    closed = row.get("closed_at")
    first_event = row.get("first_event_at")
    last_event = row.get("last_event_at")
    return {
        "id": int(row["id"]),
        "rule": row["rule"],
        "severity": row["severity"],
        "entity": entity_json(str(row.get("entity_kind") or ""), str(row.get("entity_key") or "")),
        "title": row.get("title") or "",
        "evidence": row.get("evidence") or {},
        "state": row["state"],
        "opened_at": opened,
        "opened_iso": iso(opened),
        "updated_at": updated,
        "updated_iso": iso(updated),
        "closed_at": closed,
        "closed_iso": iso(closed),
        "closed_by": row.get("closed_by") or "",
        "note": row.get("note") or "",
        "first_event_at": first_event,
        "first_event_iso": iso(first_event),
        "last_event_at": last_event,
        "last_event_iso": iso(last_event),
    }


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    try:
        doc = json.loads(row.get("payload") or "{}")
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def _count_of(doc: dict[str, Any]) -> int:
    value = doc.get("count", 1)
    if isinstance(value, bool):
        return 1
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 1
    return max(1, number)


def _detail_of(doc: dict[str, Any]) -> str:
    value = doc.get("detail")
    return value if isinstance(value, str) else ""


def _hours(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


class Engine:
    """Ingesta + evaluación de reglas. Un `threading.Lock` serializa los ciclos."""

    def __init__(
        self,
        cfg: Config,
        *,
        events: events_source.EventsTailer | None = None,
        rcon: Callable[[], tuple[list[Any], str]] | None = None,
        groups_reader: Callable[[], groups_source.GroupsState] | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.cfg = cfg
        self.events = events
        self._rcon = rcon or (lambda: ([], "RCon no disponible"))
        self._groups = groups_reader or (lambda: groups_source.read_groups(cfg.dayz.profile_dir))
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self.evaluated_at: float | None = None
        self._rules: list[dict[str, Any]] = self._default_rules()
        self._ingest: dict[str, Any] = {
            "status": "missing",
            "dir": None,
            "files": [],
            "skipped": 0,
            "last_event": None,
            "error": "",
        }

    # -- estado público ---------------------------------------------------
    @staticmethod
    def _default_rules() -> list[dict[str, Any]]:
        return [
            {
                "rule": rule,
                "severity": SEVERITY[rule],
                "available": rule != RULE_FLAG_EXPIRING,
                "reason": "" if rule != RULE_FLAG_EXPIRING else "sin evaluar todavía",
            }
            for rule in RULE_ORDER
        ]

    def _set_rule(self, rule: str, *, available: bool, reason: str = "") -> None:
        for item in self._rules:
            if item["rule"] == rule:
                item["available"] = available
                item["reason"] = reason
                return

    def rules(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._rules]

    def ingest(self) -> dict[str, Any]:
        return dict(self._ingest)

    def _ingest_json(self, state: events_source.EventsState) -> dict[str, Any]:
        return {
            "status": state.status,
            "dir": str(state.directory) if state.directory is not None else None,
            "files": [dict(item) for item in state.files],
            "skipped": int(state.skipped),
            "last_event": iso(state.last_event),
            "error": state.error,
        }

    # -- ciclo ------------------------------------------------------------
    def evaluate(self, now: float | None = None) -> dict[str, Any]:
        """Un ciclo completo: ingesta incremental y las cuatro reglas."""
        now = self._clock() if now is None else float(now)
        with self._lock:
            if self.events is not None:
                state = self.events.poll(now)
                self._ingest = self._ingest_json(state)
            gstate = self._groups()
            opened = closed = 0
            read_opened, read_closed = self._rule_read_only(gstate, now)
            opened += read_opened
            closed += read_closed
            opened += self._rule_save_failed(now)[0]
            opened += self._rule_build_blocked(now)[0]
            opened += self._rule_drop_blocked(now)[0]
            flag_opened, flag_closed = self._rule_flag_expiring(gstate, now)
            opened += flag_opened
            closed += flag_closed
            self.evaluated_at = now
            return {
                "at": now,
                "at_iso": iso(now),
                "opened": opened,
                "closed": closed,
                "ingest": dict(self._ingest),
            }

    # -- reglas -----------------------------------------------------------
    def _open_or_touch(
        self,
        *,
        rule: str,
        kind: str,
        key: str,
        title: str,
        evidence: dict[str, Any],
        now: float,
        reopen: bool = True,
        first_event_at: float | None = None,
        last_event_at: float | None = None,
    ) -> bool:
        """Abre si no había incidencia activa; si la había, actualiza. True = abierta.

        `reopen=False`: si esa (regla, entidad) ya se cerró a mano, no se vuelve a
        abrir (las reglas de evento no deben resucitar lo que un admin cerró).

        `first_event_at`/`last_event_at` son la hora del evento (reglas de evento)
        o de la detección (reglas de estado); si no se pasan, quedan sin tocar.
        """
        active = audit.find_active_incident(self.cfg.db_path, rule, key)
        if active is None:
            if not reopen and audit.find_incident(self.cfg.db_path, rule, key) is not None:
                return False
            audit.create_incident(
                self.cfg.db_path,
                rule=rule,
                severity=SEVERITY[rule],
                entity_kind=kind,
                entity_key=key,
                title=title,
                evidence=evidence,
                at=now,
                first_event_at=first_event_at,
                last_event_at=last_event_at,
            )
            return True
        audit.touch_incident(
            self.cfg.db_path,
            int(active["id"]),
            title=title,
            evidence=evidence,
            at=now,
            first_event_at=first_event_at,
            last_event_at=last_event_at,
        )
        return False

    def _close(self, incident: dict[str, Any], now: float, *, note: str) -> None:
        audit.close_incident(
            self.cfg.db_path,
            int(incident["id"]),
            by=CLOSED_BY_SYSTEM,
            note=note,
            at=now,
        )
        audit.log(
            self.cfg.db_path,
            "incident_auto_close",
            actor="system",
            target=f"incident:{incident['id']}",
            result="ok",
            detail=f"regla={incident['rule']} {note}",
            at=now,
        )

    def _close_active(self, rule: str, now: float, *, note: str = "condición resuelta") -> int:
        count = 0
        for incident in audit.active_incidents(self.cfg.db_path, rule):
            self._close(incident, now, note=note)
            count += 1
        return count

    def _close_outside(self, rule: str, keep: set[str], now: float) -> int:
        count = 0
        for incident in audit.active_incidents(self.cfg.db_path, rule):
            if incident["entity_key"] in keep:
                continue
            self._close(incident, now, note="condición resuelta")
            count += 1
        return count

    def _groups_mtime(self, gstate: groups_source.GroupsState) -> float | None:
        candidates: list[Any] = []
        if gstate.source:
            candidates.append(gstate.source)
        if self.cfg.dayz.profile_dir is not None:
            base = self.cfg.dayz.profile_dir
            candidates += [base / "SimpleGroup" / "groups.json", base / "groups.json"]
        for candidate in candidates:
            try:
                return Path(candidate).stat().st_mtime
            except OSError:
                continue
        return None

    def _rule_read_only(self, gstate: groups_source.GroupsState, now: float) -> tuple[int, int]:
        """Estado: se cierra sola. Devuelve (abiertas, cerradas)."""
        red = gstate.status in ("unreadable", "missing") or gstate.corrupt_marker
        latest = None
        if self.cfg.db_path.exists():
            history = audit.events_of_type(self.cfg.db_path, EVENT_READ_ONLY, limit=1000)
            latest = max(history, key=lambda row: (float(row["at"]), int(row["id"]))) if history else None
        recovered = False
        if latest is not None:
            mtime = self._groups_mtime(gstate)
            recovered = mtime is not None and mtime > float(latest["at"])

        evidence: dict[str, Any] = {
            "health": {
                "status": gstate.status,
                "error": gstate.error,
                "corrupt_marker": bool(gstate.corrupt_marker),
                "source": gstate.source,
            }
        }
        title = "groups.json ilegible o ausente (salud V1)"
        if latest is not None:
            evidence["event"] = {
                "t": latest["t"],
                "at": latest["at"],
                "at_iso": iso(latest["at"]),
                "payload": _payload(latest),
            }
            title = "El mod arrancó en solo lectura (m_GroupsLoadFailed)"

        if red or (latest is not None and not recovered):
            opened = self._open_or_touch(
                rule=RULE_MOD_READ_ONLY,
                kind="mod",
                key=entity_key("mod", "mod"),
                title=title,
                evidence=evidence,
                now=now,
                # Regla de estado: primera y última detección.
                first_event_at=now,
                last_event_at=now,
            )
            return (1 if opened else 0, 0)
        return (0, self._close_active(RULE_MOD_READ_ONLY, now))

    def _rule_save_failed(self, now: float) -> tuple[int, int]:
        """Evento: agrega en la incidencia abierta; solo la cierra un admin."""
        if not self.cfg.db_path.exists():
            return (0, 0)
        try:
            bookmark = int(audit.get_state(self.cfg.db_path, SAVE_FAILED_BOOKMARK, "0") or 0)
        except ValueError:
            bookmark = 0
        rows = audit.events_of_type(self.cfg.db_path, EVENT_SAVE_FAILED, after_id=bookmark)
        if not rows:
            return (0, 0)

        last = rows[-1]
        last_doc = _payload(last)
        last_detail = _detail_of(last_doc) or "SaveGroups falló"
        active = audit.find_active_incident(
            self.cfg.db_path, RULE_SAVE_FAILED, entity_key("mod", "mod")
        )
        count = len(rows)
        # Por `at`, no por orden de llegada: los eventos pueden ingerirse tarde y
        # fuera de orden.
        stamps = [float(row["at"]) for row in rows]
        first_at = min(stamps)
        last_at = max(stamps)
        if active is None:
            evidence = {
                "first_at": first_at,
                "first_iso": iso(first_at),
                "last_at": last_at,
                "last_iso": iso(last_at),
                "count": count,
                "detail": last_detail,
            }
            audit.create_incident(
                self.cfg.db_path,
                rule=RULE_SAVE_FAILED,
                severity=SEVERITY[RULE_SAVE_FAILED],
                entity_kind="mod",
                entity_key=entity_key("mod", "mod"),
                title="Fallo al guardar los grupos",
                evidence=evidence,
                at=now,
                first_event_at=first_at,
                last_event_at=last_at,
            )
            opened = 1
        else:
            evidence = dict(active.get("evidence") or {})
            evidence["count"] = int(evidence.get("count") or 0) + count
            # La evidencia también se queda con el mínimo y el máximo.
            evidence["first_at"] = min(float(evidence.get("first_at") or first_at), first_at)
            evidence["first_iso"] = iso(evidence["first_at"])
            evidence["last_at"] = max(float(evidence.get("last_at") or last_at), last_at)
            evidence["last_iso"] = iso(evidence["last_at"])
            evidence["last_detail"] = last_detail
            audit.touch_incident(
                self.cfg.db_path,
                int(active["id"]),
                title=f"Fallo al guardar los grupos ({evidence['count']} eventos)",
                evidence=evidence,
                at=now,
                first_event_at=first_at,
                last_event_at=last_at,
            )
            opened = 0
        audit.set_state(self.cfg.db_path, SAVE_FAILED_BOOKMARK, str(int(last["id"])))
        return (opened, 0)

    def _rule_build_blocked(self, now: float) -> tuple[int, int]:
        """Colocaciones bloqueadas (`build`, `deploy`, `kind` desconocido) por jugador y día UTC."""
        return self._blocked_daily(
            now,
            rule=RULE_BUILD_BLOCKED,
            threshold=self.cfg.incidents.build_blocked_per_day,
            drops=False,
            label="Construcciones bloqueadas",
        )

    def _rule_drop_blocked(self, now: float) -> tuple[int, int]:
        """Soltados bloqueados (`kind = "drop"`) por jugador y día UTC, con su propio umbral."""
        return self._blocked_daily(
            now,
            rule=RULE_DROP_BLOCKED,
            threshold=self.cfg.incidents.drop_blocked_per_day,
            drops=True,
            label="Objetos soltados bloqueados",
        )

    def _blocked_daily(
        self, now: float, *, rule: str, threshold: int, drops: bool, label: str
    ) -> tuple[int, int]:
        """Suma por jugador y día UTC; solo la cierra un admin."""
        if not self.cfg.db_path.exists():
            return (0, 0)
        threshold = max(1, int(threshold))
        today_start = utc_day_start(now)
        opened = 0
        for offset in (86400.0, 0.0):  # ayer y hoy (un evento justo tras medianoche)
            day_start = today_start - offset
            day_end = day_start + 86400.0
            rows = audit.events_of_type(
                self.cfg.db_path, EVENT_BUILD_BLOCKED, since=day_start, until=day_end, limit=10000
            )
            totals: dict[str, dict[str, Any]] = {}
            for row in rows:
                uid = row.get("uid") or ""
                if not uid:
                    continue
                if (str(_payload(row).get("kind") or "") == DROP_KIND) != drops:
                    continue
                entry = totals.setdefault(
                    uid, {"total": 0, "first_at": row["at"], "last_at": row["at"]}
                )
                entry["total"] += _count_of(_payload(row))
                entry["first_at"] = min(float(entry["first_at"]), float(row["at"]))
                entry["last_at"] = max(float(entry["last_at"]), float(row["at"]))
            day_iso = dt.datetime.fromtimestamp(day_start, dt.timezone.utc).strftime("%Y-%m-%d")
            for uid, entry in totals.items():
                if int(entry["total"]) < threshold:
                    continue
                key = entity_key("player", uid, suffix=day_iso)
                title = f"{label} de {uid} el {day_iso}: {entry['total']} (umbral {threshold})"
                evidence = {
                    "steam64": uid,
                    "date": day_iso,
                    "total": int(entry["total"]),
                    "threshold": threshold,
                    "builds": int(entry["total"]),
                    "first_at": entry["first_at"],
                    "first_iso": iso(entry["first_at"]),
                    "last_at": entry["last_at"],
                    "last_iso": iso(entry["last_at"]),
                }
                if self._open_or_touch(
                    rule=rule,
                    kind="player",
                    key=key,
                    title=title,
                    evidence=evidence,
                    now=now,
                    reopen=False,
                    first_event_at=entry["first_at"],
                    last_event_at=entry["last_at"],
                ):
                    opened += 1
        return (opened, 0)

    @staticmethod
    def _members_online(group: groups_source.Group, online_guids: set[str]) -> int:
        online = 0
        for member in group.members:
            try:
                guid = identity.steam64_to_guid(member.uid)
            except identity.IdentityError:
                continue
            if guid in online_guids:
                online += 1
        return online

    def _rule_flag_expiring(
        self, gstate: groups_source.GroupsState, now: float
    ) -> tuple[int, int]:
        """Estado: se cierra sola; no se evalúa si RCon falla."""
        players, rcon_error = self._rcon()
        if rcon_error:
            self._set_rule(
                RULE_FLAG_EXPIRING,
                available=True,
                reason=f"RCon caído: la regla no se evalúa ({rcon_error})",
            )
            return (0, 0)

        groups = list(gstate.groups) if gstate.readable else []
        if not any(group.flag_expires_at_set for group in groups):
            self._set_rule(RULE_FLAG_EXPIRING, available=False, reason=FLAG_UNKNOWN_REASON)
            return (0, 0)
        self._set_rule(RULE_FLAG_EXPIRING, available=True, reason="")

        window = float(self.cfg.incidents.flag_expiry_hours) * 3600.0
        online_guids = {player.guid.lower() for player in players}
        keep: set[str] = set()
        opened = 0
        for group in groups:
            expires = int(group.flag_expires_at)
            if expires <= 0:
                continue
            remaining = float(expires - now)
            if remaining <= 0 or remaining > window:
                continue
            online = self._members_online(group, online_guids)
            if online:
                continue
            keep.add(entity_key("group", group.id))
            evidence = {
                "group_id": group.id,
                "group_name": group.name,
                "expires_at": expires,
                "expires_iso": iso(expires),
                "hours_left": round(remaining / 3600.0, 2),
                "members": len(group.members),
                "members_online": 0,
                "checked_at": now,
                "checked_iso": iso(now),
            }
            title = (
                f"La bandera de {group.name or group.id} caduca en "
                f"{_hours(remaining / 3600.0)} h y no hay miembros conectados"
            )
            if self._open_or_touch(
                rule=RULE_FLAG_EXPIRING,
                kind="group",
                key=entity_key("group", group.id),
                title=title,
                evidence=evidence,
                now=now,
                # Regla de estado: primera y última detección.
                first_event_at=now,
                last_event_at=now,
            ):
                opened += 1
        return (opened, self._close_outside(RULE_FLAG_EXPIRING, keep, now))

    # -- consulta ---------------------------------------------------------
    def snapshot(
        self,
        *,
        state: str = "open",
        severity: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Cuerpo de `GET /api/incidents` (refresca la ingesta, no las reglas)."""
        with self._lock:
            if self.events is not None:
                self._ingest = self._ingest_json(self.events.poll())
            rows = audit.list_incidents(
                self.cfg.db_path, state=state, severity=severity, limit=limit
            )
            counts = audit.incident_counts(self.cfg.db_path)
        incidents = [incident_json(row) for row in rows]
        return {
            "incidents": incidents,
            "count": len(incidents),
            "counts": counts,
            "rules": self.rules(),
            "ingest": self.ingest(),
            "evaluated_at": self.evaluated_at,
            "evaluated_iso": iso(self.evaluated_at),
        }


# -- acciones de la API ------------------------------------------------------


NOTE_MAX = 500


def parse_note(body: dict[str, Any]) -> str:
    """Nota de cierre: obligatoria, texto, 1..500 caracteres."""
    value = body.get("note")
    if not isinstance(value, str) or not value.strip():
        raise IncidentsError("'note' es obligatoria para cerrar una incidencia", 400)
    note = value.strip()
    if len(note) > NOTE_MAX:
        raise IncidentsError(f"'note' no puede pasar de {NOTE_MAX} caracteres", 400)
    return note


def mark_seen(cfg: Config, incident_id: int, actor: str) -> dict[str, Any]:
    row = audit.get_incident(cfg.db_path, incident_id)
    if row is None:
        raise IncidentsError("incidencia desconocida", 404)
    if row["state"] == "closed":
        raise IncidentsError("la incidencia ya está cerrada", 409)
    if row["state"] == "open":
        audit.mark_incident_seen(cfg.db_path, incident_id)
        audit.log(
            cfg.db_path,
            "incident_seen",
            actor,
            target=f"incident:{incident_id}",
            detail=f"regla={row['rule']}",
        )
    fresh = audit.get_incident(cfg.db_path, incident_id)
    return incident_json(fresh or row)


def close(cfg: Config, incident_id: int, body: dict[str, Any], actor: str) -> dict[str, Any]:
    row = audit.get_incident(cfg.db_path, incident_id)
    if row is None:
        raise IncidentsError("incidencia desconocida", 404)
    if row["state"] == "closed":
        raise IncidentsError("la incidencia ya está cerrada", 409)
    note = parse_note(body)
    audit.close_incident(cfg.db_path, incident_id, by=actor, note=note)
    audit.log(
        cfg.db_path,
        "incident_close",
        actor,
        target=f"incident:{incident_id}",
        result="ok",
        detail=f"regla={row['rule']} nota={note}",
    )
    fresh = audit.get_incident(cfg.db_path, incident_id)
    return incident_json(fresh or row)


# -- tarea de fondo ----------------------------------------------------------


async def evaluate_poller(engine: Engine, interval: float = POLL_INTERVAL_SECONDS) -> None:
    """Tarea del lifespan: un ciclo de reglas cada `interval` s.

    La BD rota no debe matar el sondeo: el error se ignora hasta el siguiente
    ciclo. Al cerrar la app la tarea se cancela (`CancelledError` propaga).
    """
    delay = max(0.01, float(interval))
    while True:
        await asyncio.sleep(delay)
        try:
            await asyncio.to_thread(engine.evaluate)
        except (sqlite3.Error, OSError):
            continue
