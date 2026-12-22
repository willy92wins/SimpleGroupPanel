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

V3c (SPEC-V3 §10): `panel_while_playing`, «conectado al panel y jugando».
`evaluate_conflict` cruza sesiones vivas del panel (vistas hace <= 90 s) con
las dos fuentes de «está jugando» (RCon por GUID, ADM de la generación
vigente por UID), ambas inyectadas, y mantiene un aviso por episodio con
`entity_key("player", steam64)`: se abre tras `grace_seconds` de solape
continuo, se actualiza mientras dure y se resuelve al terminar. Si las dos
fuentes están caídas la regla no se evalúa. `[conflict] recent_logout_minutes`
activa un aviso menor (`panel_while_playing_recent`) para quien entra al juego
poco después de cerrar su sesión del panel. Las fuentes reales las pone el
integrador: `live_panel_sessions`, `rcon_online_steam64` y `adm_online_steam64`
las construyen a partir de `sessions.active`, la lista `players` de RCon y
`admstore.online_uids`.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import audit, background, conflict, identity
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
    # V3 §10: el solape es el aviso importante; el del cierre reciente es menor.
    "panel_while_playing": "critical",
    "panel_while_playing_recent": "warning",
    # Chatty (PLAN-FINAL §4.B): un nick parecido es un indicio para revisar a
    # mano, nunca una prueba; jamás pasa de `warning`. Las coincidencias de
    # otro servidor o sin saber dónde juega el streamer son silenciosas (`info`).
    "stream_sniping_suspect": "warning",
    "stream_sniping_possible": "info",
    # Máximo de jugadores por grupo conectados a la vez (regla del central).
    "group_online_limit": "critical",
}

SEVERITY_VALUES = ("critical", "warning", "info")
STATE_VALUES = ("open", "seen", "closed", "all")

# `audit.kv`: id del último evento `save_failed` ya volcado a una incidencia.
SAVE_FAILED_BOOKMARK = "incidents_seen:save_failed"

POLL_INTERVAL_SECONDS = 30.0

FLAG_UNKNOWN_REASON = "el mod no informa de la caducidad de las banderas (m_FlagExpiresAt)"

#: Nota con la que se cierran las incidencias de grupos cuando el mod no está
#: instalado (BRIEF §B).
ABSENT_NOTE = groups_source.ABSENT_ERROR

#: `reason` de la regla de banderas cuando SimpleGroup no está instalado.
FLAG_ABSENT_REASON = "SimpleGroup no está instalado: la regla no se evalúa"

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
        return {"kind": "group", "id": value.split("@", 1)[0]}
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


#: Reglas cuya evidencia (IP, sesiones, acciones) es material de auditoría: solo
#: viaja en la respuesta con `audit.view` (§7 y §10). Espeja
#: `RULE_PANEL_WHILE_PLAYING`, declarada más abajo con la regla.
# Las dos reglas del solape llevan sesiones, IP y Steam64 en su evidencia.
EVIDENCE_RULES: tuple[str, ...] = ("panel_while_playing", "panel_while_playing_recent")

#: Etiqueta de un operador humano cuando no hay nombre visible que dar.
GENERIC_OPERATOR = "operador"

#: `closed_by` de un cierre humano es el actor de V2/V3
#: (`routes/orders.actor_text`): `ip=… session=… [steam=…]`.
_ACTOR_TEXT_RE = re.compile(r"(?:^|\s)(?:ip|session)=")
_ACTOR_STEAM_RE = re.compile(r"(?:^|\s)steam=(7656119\d{10})(?=\s|$)")


def _user_name(db: Path | None, steam64: str) -> str:
    """Nombre visible del operador en `users`; `''` sin tabla (V2) o sin fila."""
    if db is None or not steam64:
        return ""
    conn = audit.connect(db)
    try:
        row = conn.execute("SELECT name FROM users WHERE steam64 = ?", (steam64,)).fetchone()
    except sqlite3.Error:
        return ""
    finally:
        conn.close()
    return str(row["name"] or "").strip() if row is not None else ""


def operator_label(db: Path | None, closed_by: str) -> str:
    """Etiqueta de operador para `closed_by`, sin IP ni ID de sesión.

    El texto de un cierre humano es el actor de V2 (`ip=… session=… [steam=…]`).
    Se reduce al nombre visible del operador; si no hay fila o no hay Steam64
    (modo password, emergencia), a `operador`. `system` ya es una etiqueta y se
    queda como está.
    """
    text = str(closed_by or "").strip()
    if not text:
        return ""
    if text == CLOSED_BY_SYSTEM:
        return text
    match = _ACTOR_STEAM_RE.search(text)
    if match:
        return _user_name(db, match.group(1)) or GENERIC_OPERATOR
    if _ACTOR_TEXT_RE.search(text):
        return GENERIC_OPERATOR
    return text  # nunca fue un actor de V2: ya era una etiqueta


def _already_serialized(row: dict[str, Any]) -> bool:
    """¿La fila ya pasó por `incident_json`? (`snapshot`, `seen` y `close` lo hacen.)

    Una fila de `audit.list_incidents`/`get_incident` trae `entity_kind` y
    `entity_key`; la forma que consume la interfaz trae `entity` y ya no las
    columnas. Distinguirlas evita serializar dos veces (ronda 2 de Sol,
    hallazgo P2: la segunda pasada convertía la entidad en `kind="mod"`).
    """
    return "entity" in row and "entity_kind" not in row


#: Un Steam64 dentro de un texto libre (título de incidencia).
_STEAM64_IN_TEXT_RE = re.compile(r"(?<!\d)7656119\d{10}(?!\d)")


def _redacted_conflict_title(item: dict[str, Any]) -> str:
    """Título de una regla de conflicto sin Steam64 ajenos a la entidad.

    La proyección de §7 quita `evidence` sin `audit.view`, pero el título se
    servía tal cual: una fila escrita por una versión anterior del panel (o a
    mano) podía nombrar la alternativa, y el historial o un `seen`/`close` la
    devolvían (revisión de Sol R2). Se sustituyen por «otra cuenta» los Steam64
    del texto que no sean el de la entidad (lo único que una incidencia de
    `player` ya revela); el resto del título se conserva tal cual.
    """
    entity = item.get("entity")
    own = str(entity.get("steam64") or "") if isinstance(entity, dict) else ""
    title = str(item.get("title") or "")

    def _keep_own(match: re.Match[str]) -> str:
        return match.group(0) if match.group(0) == own else "otra cuenta"

    return _STEAM64_IN_TEXT_RE.sub(_keep_own, title)


def project(
    row: dict[str, Any],
    principal: Any = None,
    *,
    db: Path | None = None,
) -> dict[str, Any]:
    """Proyección ÚNICA de una incidencia para una sesión (§7).

    La usan la bandeja, la ficha y las respuestas de `seen`/`close`, para que el
    filtrado no dependa del llamador (hallazgos 7 y 8 de la revisión de Sol):

    - `evidence` de las reglas de `EVIDENCE_RULES` solo con `audit.view`; sin él
      el bloque no aparece y el resto de la incidencia se sirve igual.
    - `title` de esas reglas sin `audit.view` se recompone con la cuenta del
      panel (`_redacted_conflict_title`): el título guardado no es una vía para
      ver otra cuenta (revisión de Sol R2).
    - `closed_by` sin `audit.view` se reduce a `operator_label`: nombre del
      operador o `system`, nunca IP, ID de sesión ni Steam64.

    Serializa una sola vez: si la fila ya viene de `incident_json`, redacta
    sobre ese objeto (que ya tiene `entity`) sin volver a serializarla.
    """
    item = dict(row) if _already_serialized(row) else incident_json(row)
    can_audit = bool(principal is not None and principal.has("audit.view"))
    if not can_audit:
        if item.get("rule") in EVIDENCE_RULES:
            item.pop("evidence", None)
            item["title"] = _redacted_conflict_title(item)
        item["closed_by"] = operator_label(db, str(item.get("closed_by") or ""))
    return item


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


def _open_or_touch_incident(
    db_path: Path,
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
    active = audit.find_active_incident(db_path, rule, key)
    if active is None:
        if not reopen and audit.find_incident(db_path, rule, key) is not None:
            return False
        audit.create_incident(
            db_path,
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
        db_path,
        int(active["id"]),
        title=title,
        evidence=evidence,
        at=now,
        first_event_at=first_event_at,
        last_event_at=last_event_at,
    )
    return False


def _close_incident(db_path: Path, incident: dict[str, Any], now: float, *, note: str) -> None:
    """Cierra una incidencia en nombre del sistema y lo audita."""
    audit.close_incident(
        db_path,
        int(incident["id"]),
        by=CLOSED_BY_SYSTEM,
        note=note,
        at=now,
    )
    audit.log(
        db_path,
        "incident_auto_close",
        actor="system",
        target=f"incident:{incident['id']}",
        result="ok",
        detail=f"regla={incident['rule']} {note}",
        at=now,
    )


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
        conflict_source: Callable[[float], ConflictInputs] | None = None,
    ):
        self.cfg = cfg
        self.events = events
        self._rcon = rcon or (lambda: ([], "RCon no disponible"))
        self._groups = groups_reader or (lambda: groups_source.read_server_groups(cfg))
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self.evaluated_at: float | None = None
        self._rules: list[dict[str, Any]] = self._default_rules()
        # V3c §10: sin proveedor la regla no se evalúa ni aparece en `rules()`
        # (así el panel V2 que todavía no la cablea sigue igual).
        self._conflict_source = conflict_source
        self._conflict_rules: list[dict[str, Any]] = _default_conflict_rules(cfg)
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
        items = [dict(item) for item in self._rules]
        if self._conflict_source is not None:
            items += [dict(item) for item in self._conflict_rules]
        return items

    def conflict_rules(self) -> list[dict[str, Any]]:
        """Estado de la regla de §10 (aunque no haya proveedor configurado)."""
        return [dict(item) for item in self._conflict_rules]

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
        """Un ciclo completo: ingesta incremental y las reglas.

        Las cuatro reglas de la bandeja de V2c y, si el integrador dio
        `conflict_source`, la de §10 «conectado al panel y jugando».
        """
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
            opened += self._rule_save_failed(gstate, now)[0]
            opened += self._rule_build_blocked(now)[0]
            opened += self._rule_drop_blocked(now)[0]
            flag_opened, flag_closed = self._rule_flag_expiring(gstate, now)
            opened += flag_opened
            closed += flag_closed
            conflict_result: dict[str, Any] | None = None
            if self._conflict_source is not None:
                conflict_result = evaluate_conflict(self.cfg, now, self._conflict_source(now))
                self._conflict_rules = [dict(item) for item in conflict_result["rules"]]
                opened += conflict_result["opened"]
                closed += conflict_result["closed"]
            self.evaluated_at = now
            summary = {
                "at": now,
                "at_iso": iso(now),
                "opened": opened,
                "closed": closed,
                "ingest": dict(self._ingest),
            }
            if conflict_result is not None:
                summary["conflict"] = conflict_result
            return summary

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

        Ver `_open_or_touch_incident` (la regla de §10 usa la misma pieza).
        """
        return _open_or_touch_incident(
            self.cfg.db_path,
            rule=rule,
            kind=kind,
            key=key,
            title=title,
            evidence=evidence,
            now=now,
            reopen=reopen,
            first_event_at=first_event_at,
            last_event_at=last_event_at,
        )

    def _close(self, incident: dict[str, Any], now: float, *, note: str) -> None:
        _close_incident(self.cfg.db_path, incident, now, note=note)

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
        if self.cfg.world_data_dir is not None:
            candidates.append(self.cfg.groups_path)
        elif self.cfg.dayz.profile_dir is not None:
            base = self.cfg.dayz.profile_dir
            candidates += [base / "SimpleGroup" / "groups.json", base / "groups.json"]
        for candidate in candidates:
            try:
                return Path(candidate).stat().st_mtime
            except OSError:
                continue
        return None

    def _mod_events_pending(self, gstate: groups_source.GroupsState) -> bool:
        """¿Quedan eventos del mod sin recuperar en `panel.db`? (P1-R2-1)

        Un `read_only` se recupera cuando `groups.json` es más nuevo que el
        evento; un `save_failed` solo lo cierra un admin (o todavía no se ha
        ingerido). Mientras existan, el mod está instalado: `absent` no puede
        apagar ni cerrar esas alertas.
        """
        if not self.cfg.db_path.exists():
            return False
        history = audit.events_of_type(self.cfg.db_path, EVENT_READ_ONLY, limit=1000)
        if history:
            latest = max(history, key=lambda row: (float(row["at"]), int(row["id"])))
            mtime = self._groups_mtime(gstate)
            if mtime is None or mtime <= float(latest["at"]):
                return True
        if audit.active_incidents(self.cfg.db_path, RULE_SAVE_FAILED):
            return True
        try:
            bookmark = int(audit.get_state(self.cfg.db_path, SAVE_FAILED_BOOKMARK, "0") or 0)
        except ValueError:
            bookmark = 0
        return bool(audit.events_of_type(self.cfg.db_path, EVENT_SAVE_FAILED, after_id=bookmark))

    def _rule_read_only(self, gstate: groups_source.GroupsState, now: float) -> tuple[int, int]:
        """Estado: se cierra sola. Devuelve (abiertas, cerradas)."""
        if gstate.absent and not self._mod_events_pending(gstate):
            # SimpleGroup no está instalado: no es un fallo, así que no se abre
            # nada y se cierra lo que hubiera quedado abierto (BRIEF §B).
            return (0, self._close_active(RULE_MOD_READ_ONLY, now, note=ABSENT_NOTE))
        red = gstate.red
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

    def _rule_save_failed(
        self, gstate: groups_source.GroupsState, now: float
    ) -> tuple[int, int]:
        """Evento: agrega en la incidencia abierta; solo la cierra un admin."""
        if gstate.absent and not self._mod_events_pending(gstate):
            # Los eventos `save_failed` los escribe el mod: sin SimpleGroup no
            # hay nada que vigilar y no se abre nada (BRIEF §B).
            return (0, 0)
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
        if gstate.absent and not self._mod_events_pending(gstate):
            # Sin SimpleGroup no hay banderas que vigilar (BRIEF §B).
            self._set_rule(RULE_FLAG_EXPIRING, available=False, reason=FLAG_ABSENT_REASON)
            return (0, self._close_active(RULE_FLAG_EXPIRING, now, note=ABSENT_NOTE))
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
                f"La bandera de {groups_source.visible_name(group.name) or group.id} caduca en "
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


# -- regla «conectado al panel y jugando» (SPEC-V3 §10) ----------------------

RULE_PANEL_WHILE_PLAYING = "panel_while_playing"
#: Aviso menor opcional (`[conflict] recent_logout_minutes > 0`): alguien entra
#: al juego menos de N minutos después de cerrar su sesión del panel.
RULE_PANEL_WHILE_PLAYING_RECENT = "panel_while_playing_recent"

CONFLICT_RULE_ORDER = (RULE_PANEL_WHILE_PLAYING, RULE_PANEL_WHILE_PLAYING_RECENT)

#: Clave de `audit.kv` con el inicio del episodio de solape de un Steam64
#: mientras todavía no se ha abierto la incidencia. En cuanto la incidencia
#: existe, el inicio canónico es su `first_event_at`/`evidence["overlap"]`; la
#: clave se borra al terminar el episodio. Persistirla hace que un reinicio del
#: panel a mitad de la ventana de gracia no reinicie la cuenta.
EPISODE_KEY_PREFIX = "incidents_conflict:episode:"

#: Tope de filas de auditoría que se copian a la evidencia (el resto se cuenta).
CONFLICT_ACTIONS_LIMIT = 100

RECENT_LOGOUT_DISABLED_REASON = (
    "recent_logout_minutes = 0: el aviso menor está desactivado"
)


@dataclass(frozen=True)
class PanelLogout:
    """Sesión del panel que ya se cerró (§10, aviso menor).

    La construye el integrador a partir de `user_sessions` (`ended_at` no
    nulo); este módulo no lee la tabla de sesiones.
    """

    session_id: str
    steam64: str
    ended_at: float


@dataclass(frozen=True)
class GameJoin:
    """Conexión al juego de un Steam64 (evento `connected` del ADM)."""

    steam64: str
    at: float


@dataclass(frozen=True)
class ConflictInputs:
    """Fuentes de un ciclo de la regla, todas inyectadas (§10 y §13).

    - `sessions`: sesiones vivas del panel, ya filtradas por el llamador
      (`ended_at IS NULL` y `now - last_seen <= 90 s`); ver
      `live_panel_sessions`. Basta con que tengan `session_id`, `steam64` y,
      opcionalmente, `kind`, `ip`, `created_at`, `last_activity`.
    - `online_rcon` / `online_adm`: Steam64 online según cada fuente, o `None`
      si esa fuente está caída. Ver `rcon_online_steam64` y
      `adm_online_steam64`.
    - `perms_of`: permisos concedidos a un Steam64 (los del dueño son
      implícitos; `owners` es aparte).
    - `owners`: Steam64 de los dueños (`[auth] owner_steam64`).
    - `health`: salud de cada fuente por nombre (`rcon`, `adm`): `ok`, `missing`,
      `stale`, `error`... Vacía = se deduce de `online_*`.
    - `linked`: cuentas alternativas de juego (BRIEF H5 §3): dado un Steam64,
      las **demás** cuentas de su grupo (las que declaró como alternativa y la
      que lo declaró a él). La sesión del panel de A cuenta como todo su grupo.
      `None` = sin alternativas declaradas.
    - `recent_logouts` / `game_joins`: solo para el aviso menor; vacías si
      `recent_logout_minutes = 0`.
    """

    sessions: Sequence[Any] = ()
    online_rcon: set[str] | None = None
    online_adm: set[str] | None = None
    perms_of: Callable[[str], frozenset[str]] | None = None
    owners: frozenset[str] = frozenset()
    health: Mapping[str, str] = field(default_factory=dict)
    recent_logouts: Sequence[PanelLogout] = ()
    game_joins: Sequence[GameJoin] = ()
    linked: Callable[[str], frozenset[str]] | None = None


def scope_filter(
    cfg_conflict: Any,
    perms_of: Callable[[str], frozenset[str]] | None,
    owners: Iterable[str] = (),
) -> Callable[[str], bool]:
    """`in_scope` de §10 según `[conflict] scope` e `include_owner`.

    - `scope = "privileged"`: cuentas con algún permiso concedido o dueñas.
    - `scope = "all"`: cualquiera con sesión.
    - `include_owner = false`: el dueño queda fuera aunque sea privilegiado.

    Un Steam64 vacío (sesión de emergencia, §12) nunca está en alcance. Con
    `scope = "privileged"` y sin lector de permisos no hay nadie en alcance:
    el fallo es del lado seguro (no se alerta de lo que no se sabe).
    """
    scope = str(getattr(cfg_conflict, "scope", "") or "").strip().lower()
    include_owner = bool(getattr(cfg_conflict, "include_owner", False))
    owner_set = {str(item) for item in owners if str(item)}

    def in_scope(steam64: str) -> bool:
        if not steam64:
            return False
        is_owner = steam64 in owner_set
        if is_owner and not include_owner:
            return False
        if scope == "all" or is_owner:
            return True
        if perms_of is None:
            return False
        return bool(perms_of(steam64))

    return in_scope


def _online_from(
    steam64s: Iterable[str],
    online: Iterable[str] | None,
    convert,
    *,
    case_insensitive: bool = False,
) -> set[str] | None:
    """Cruza candidatos Steam64 con un conjunto de UIDs/GUID online (None = caída)."""
    if online is None:
        return None
    raw = {str(item).strip() for item in online if str(item).strip()}
    known = {item.lower() for item in raw} if case_insensitive else raw
    found: set[str] = set()
    for steam64 in dict.fromkeys(str(item) for item in steam64s):
        if not steam64:
            continue
        try:
            key = convert(steam64)
        except identity.IdentityError:
            continue
        if (key.lower() if case_insensitive else key) in known:
            found.add(steam64)
    return found


def rcon_online_steam64(
    steam64s: Iterable[str], online_guids: Iterable[str] | None
) -> set[str] | None:
    """Steam64 de `steam64s` que están online según los GUID de RCon (§10).

    `online_guids is None` = RCon caído → `None` (la fuente no habla). Se
    compara sin distinguir mayúsculas: el GUID de BattlEye es hexadecimal y la
    lista `players` no garantiza el caso.
    """
    return _online_from(
        steam64s, online_guids, identity.steam64_to_guid, case_insensitive=True
    )


def adm_online_steam64(
    steam64s: Iterable[str], online_uids: Iterable[str] | None
) -> set[str] | None:
    """Steam64 de `steam64s` que están online según los UID del ADM (§9 y §10).

    `online_uids is None` = ADM sin datos de la generación vigente → `None`.
    El UID del motor es base64: la comparación distingue mayúsculas.
    """
    return _online_from(steam64s, online_uids, identity.steam64_to_uid)


def live_panel_sessions(cfg: Config, now: float) -> list[Any]:
    """Sesiones vivas del panel (§10): abiertas y vistas hace <= 90 s.

    Azúcar para el integrador; la regla recibe la lista ya hecha.
    """
    from . import sessions as session_store  # otro carril; import perezoso

    return session_store.active(
        cfg.db_path, float(now), seen_within_s=conflict.LIVE_SEEN_WITHIN_S
    )


def _default_conflict_rules(cfg: Config) -> list[dict[str, Any]]:
    """Estado de las dos reglas de §10, en el orden de `CONFLICT_RULE_ORDER`."""
    recent = int(getattr(cfg.conflict, "recent_logout_minutes", 0) or 0)
    spec: dict[str, tuple[bool, str]] = {
        RULE_PANEL_WHILE_PLAYING: (True, "sin evaluar todavía"),
        RULE_PANEL_WHILE_PLAYING_RECENT: (
            recent > 0,
            "" if recent > 0 else RECENT_LOGOUT_DISABLED_REASON,
        ),
    }
    return [
        {
            "rule": rule,
            "severity": SEVERITY[rule],
            "available": spec[rule][0],
            "reason": spec[rule][1],
        }
        for rule in CONFLICT_RULE_ORDER
    ]


def _set_rule_state(states: list[dict[str, Any]], rule: str, *, available: bool, reason: str) -> None:
    for item in states:
        if item["rule"] == rule:
            item["available"] = available
            item["reason"] = reason
            return


def _source_health(inputs: ConflictInputs) -> dict[str, str]:
    """Salud de las fuentes: la inyectada o, si no, deducida de `online_*`."""
    provided = inputs.health or {}
    out: dict[str, str] = {}
    for name, online in (("rcon", inputs.online_rcon), ("adm", inputs.online_adm)):
        value = str(provided.get(name) or "").strip().lower()
        out[name] = value or ("ok" if online is not None else "unavailable")
    return out


def _down_reason(health: Mapping[str, str]) -> str:
    parts = [
        f"{label} ({health.get(name) or 'unavailable'})"
        for name, label in (("rcon", "RCon caído"), ("adm", "ADM sin datos"))
    ]
    return f"{' y '.join(parts)}: la regla no se evalúa"


def _episode_starts(db_path: Path) -> dict[str, float]:
    """Inicios de episodio guardados en `audit.kv` (Steam64 → epoch)."""
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT key, value FROM kv WHERE key LIKE ?",
            (EPISODE_KEY_PREFIX + "%",),
        ).fetchall()
    finally:
        conn.close()
    starts: dict[str, float] = {}
    for row in rows:
        steam64 = str(row[0])[len(EPISODE_KEY_PREFIX) :]
        if not steam64:
            continue
        try:
            starts[steam64] = float(row[1])
        except (TypeError, ValueError):
            continue
    return starts


def _set_episode(db_path: Path, steam64: str, start: float) -> None:
    audit.set_state(db_path, EPISODE_KEY_PREFIX + steam64, str(float(start)))


def _clear_episode(db_path: Path, steam64: str) -> None:
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        conn.execute("DELETE FROM kv WHERE key = ?", (EPISODE_KEY_PREFIX + steam64,))
        conn.commit()
    finally:
        conn.close()


def _session_actions(
    db_path: Path, session_ids: Sequence[str], since: float, until: float
) -> tuple[list[dict[str, Any]], int, bool]:
    """Acciones auditadas de esas sesiones en `[since, until]`.

    Devuelve `(filas, total, truncado)`; las filas van en orden cronológico y,
    si hay más de `CONFLICT_ACTIONS_LIMIT`, se quedan las más recientes.
    """
    ids = [str(item) for item in dict.fromkeys(session_ids) if str(item)]
    if not ids:
        return ([], 0, False)
    audit.init_db(db_path)
    marks = ",".join("?" * len(ids))
    conn = audit.connect(db_path)
    try:
        total = int(
            conn.execute(
                f"SELECT COUNT(*) FROM audit WHERE session_id IN ({marks}) "
                "AND at >= ? AND at <= ?",
                (*ids, float(since), float(until)),
            ).fetchone()[0]
        )
        rows = conn.execute(
            f"SELECT at, action, target, result, detail, session_id FROM audit "
            f"WHERE session_id IN ({marks}) AND at >= ? AND at <= ? "
            "ORDER BY at DESC, id DESC LIMIT ?",
            (*ids, float(since), float(until), CONFLICT_ACTIONS_LIMIT),
        ).fetchall()
    finally:
        conn.close()
    items = [
        {
            "at": float(row["at"]),
            "at_iso": iso(row["at"]),
            "action": str(row["action"]),
            "target": str(row["target"]),
            "result": str(row["result"]),
            "detail": str(row["detail"]),
            "session_id": str(row["session_id"]),
        }
        for row in reversed(rows)
    ]
    return (items, total, total > len(items))


def _sessions_json(overlap: conflict.Overlap, sessions: Sequence[Any]) -> list[dict[str, Any]]:
    """Datos de sesión que van a la evidencia (sin tokens, §5)."""
    by_id = {str(getattr(item, "session_id", "")): item for item in sessions}
    out: list[dict[str, Any]] = []
    for session_id in overlap.session_ids:
        session = by_id.get(session_id)
        if session is None:
            continue
        out.append(
            {
                "session_id": session_id,
                "kind": str(getattr(session, "kind", "") or ""),
                "ip": str(getattr(session, "ip", "") or ""),
                "created_at": float(getattr(session, "created_at", 0.0) or 0.0),
                "last_activity": float(getattr(session, "last_activity", 0.0) or 0.0),
            }
        )
    return out


def _conflict_evidence(
    cfg: Config,
    overlap: conflict.Overlap,
    inputs: ConflictInputs,
    start: float,
    now: float,
    health: Mapping[str, str],
) -> dict[str, Any]:
    sessions = _sessions_json(overlap, inputs.sessions)
    actions, total, truncated = _session_actions(
        cfg.db_path, [item["session_id"] for item in sessions], start, now
    )
    return {
        "steam64": overlap.steam64,
        # BRIEF H5 §3: con qué cuentas del grupo está jugando. `steam64` es la
        # cuenta del panel (a la que se asocia la incidencia); `playing` dice qué
        # cuenta del grupo está online y `playing_alts`, cuáles son alternativas.
        "playing": list(overlap.accounts) or [overlap.steam64],
        "playing_alts": [item for item in overlap.accounts if item != overlap.steam64],
        "sources": list(overlap.sources),
        "health": dict(health),
        "ips": sorted({item["ip"] for item in sessions if item["ip"]}),
        "sessions": sessions,
        "overlap": {
            "first_at": float(start),
            "first_iso": iso(start),
            "last_at": float(now),
            "last_iso": iso(now),
            "seconds": round(float(now) - float(start), 3),
        },
        "actions": actions,
        "actions_total": int(total),
        "actions_truncated": bool(truncated),
        "checked_at": float(now),
        "checked_iso": iso(now),
    }


def _open_once(
    db_path: Path,
    *,
    rule: str,
    kind: str,
    key: str,
    title: str,
    evidence: dict[str, Any],
    now: float,
    first_event_at: float | None = None,
    last_event_at: float | None = None,
) -> bool:
    """Abre una incidencia solo si esa (regla, entidad) no tiene historia activa.

    Para reglas de evento que no deben resucitar lo que un admin cerró ni
    volver a tocarse en cada ciclo (`build_blocked_daily` no lo usa: agrega).
    """
    if audit.find_active_incident(db_path, rule, key) is not None:
        return False
    if audit.find_incident(db_path, rule, key) is not None:
        return False
    audit.create_incident(
        db_path,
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


def _recent_logout_evidence(
    logout: PanelLogout, joined_at: float, window_s: float, now: float, playing: str = ""
) -> dict[str, Any]:
    delay = float(joined_at) - float(logout.ended_at)
    return {
        "steam64": logout.steam64,
        "session_id": logout.session_id,
        # BRIEF H5 §3: con qué cuenta del grupo entró al juego (la del panel o
        # una alternativa declarada por ella).
        "playing": playing or logout.steam64,
        "playing_alt": bool(playing) and playing != logout.steam64,
        "logout_at": float(logout.ended_at),
        "logout_iso": iso(logout.ended_at),
        "joined_at": float(joined_at),
        "joined_iso": iso(joined_at),
        "delay_s": round(delay, 3),
        "window_s": float(window_s),
        "checked_at": float(now),
        "checked_iso": iso(now),
    }


def _conflict_title(overlap: conflict.Overlap) -> str:
    """Título de la incidencia: solo la cuenta del panel (`incidents.view`).

    Qué cuenta del grupo está jugando es dato de la evidencia, que §7 reserva a
    `audit.view`: el título no debe enseñarlo a quien solo ve la bandeja
    (revisión de Sol R1). Tampoco depende de la alternativa, así que el título de
    un episodio no cambia cuando cambia la cuenta que juega.
    """
    return f"Conectado al panel y jugando: {overlap.steam64}"


def evaluate_conflict(cfg: Config, now: float, inputs: ConflictInputs) -> dict[str, Any]:
    """Un ciclo de la regla `panel_while_playing` (§10). Devuelve el resumen.

    Función pura respecto a las fuentes: no lee el reloj (`now` inyectado), ni
    RCon, ni el ADM. Solo escribe en `panel.db` (incidencias y `kv` para el
    inicio del episodio). El llamador pasa las fuentes reales; ver
    `live_panel_sessions`, `rcon_online_steam64` y `adm_online_steam64`.

    - Un `Overlap` por Steam64: se abre tras `grace_seconds` de solape
      observado continuo, se actualiza mientras dure y se resuelve cuando la
      sesión deja de estar viva o el jugador ya no consta online.
    - Las cuentas alternativas (`inputs.linked`, BRIEF H5 §3) forman un grupo en
      los dos sentidos: la sesión del panel de A salta con A o con cualquier
      cuenta de su grupo online. La incidencia queda asociada a A (la cuenta del
      panel) y su evidencia dice con qué cuenta se está jugando.
    - Si las dos fuentes están caídas (`overlaps` devuelve `None`) la regla no
      se evalúa: no abre, no cierra y **no** reinicia los episodios en curso.
    - `recent_logout_minutes > 0`: aviso menor de severidad `warning` cuando
      alguien entra al juego menos de N minutos después de cerrar su sesión del
      panel; es una regla de evento y solo la cierra un admin.
    """
    now = float(now)
    in_scope = scope_filter(cfg.conflict, inputs.perms_of, inputs.owners)
    found = conflict.overlaps(
        inputs.sessions, inputs.online_rcon, inputs.online_adm, in_scope, inputs.linked
    )
    health = _source_health(inputs)
    states = _default_conflict_rules(cfg)
    summary: dict[str, Any] = {
        "at": now,
        "at_iso": iso(now),
        "evaluated": found is not None,
        "opened": 0,
        "closed": 0,
        "health": health,
        "overlaps": [],
        "minor": [],
        "rules": states,
    }

    # El aviso menor no depende de la salud de las dos fuentes online: se
    # alimenta de los eventos `connected` del ADM inyectados (si el ADM está
    # caído, la lista de conexiones llega vacía y no hay aviso). Por eso se
    # evalúa también cuando la regla principal no se puede evaluar.
    _evaluate_recent_logout(cfg, now, inputs, in_scope, summary, states)

    if found is None:
        _set_rule_state(
            states,
            RULE_PANEL_WHILE_PLAYING,
            available=True,
            reason=_down_reason(health),
        )
        return summary
    _set_rule_state(states, RULE_PANEL_WHILE_PLAYING, available=True, reason="")

    db = cfg.db_path
    grace = float(cfg.conflict.grace_seconds)
    episodes = _episode_starts(db)
    keep: set[str] = set()

    for overlap in found:
        key = entity_key("player", overlap.steam64)
        keep.add(key)
        start = episodes.pop(overlap.steam64, None)
        if start is None:
            start = now
            _set_episode(db, overlap.steam64, start)
        alerted = (now - start) >= grace
        summary["overlaps"].append(
            {
                "steam64": overlap.steam64,
                "session_ids": list(overlap.session_ids),
                "sources": list(overlap.sources),
                "playing": list(overlap.accounts),
                "start_at": float(start),
                "start_iso": iso(start),
                "alerted": alerted,
            }
        )
        if not alerted:
            continue
        evidence = _conflict_evidence(cfg, overlap, inputs, start, now, health)
        if _open_or_touch_incident(
            db,
            rule=RULE_PANEL_WHILE_PLAYING,
            kind="player",
            key=key,
            title=_conflict_title(overlap),
            evidence=evidence,
            now=now,
            first_event_at=start,
            last_event_at=now,
        ):
            summary["opened"] += 1

    # Episodios que ya no se ven: terminó el solape (o salió del alcance).
    for steam64 in list(episodes):
        _clear_episode(db, steam64)
    summary["closed"] = _close_conflict_incidents(cfg, keep, now)
    return summary


def _close_conflict_incidents(cfg: Config, keep: set[str], now: float) -> int:
    """Cierra las incidencias de la regla cuyo episodio ya no está en curso."""
    closed = 0
    for incident in audit.active_incidents(cfg.db_path, RULE_PANEL_WHILE_PLAYING):
        if incident["entity_key"] in keep:
            continue
        _close_incident(cfg.db_path, incident, now, note="el solape terminó")
        closed += 1
    return closed


def _evaluate_recent_logout(
    cfg: Config,
    now: float,
    inputs: ConflictInputs,
    in_scope: Callable[[str], bool],
    summary: dict[str, Any],
    states: list[dict[str, Any]],
) -> None:
    """Aviso menor opcional: del panel al juego con menos de N minutos (§10)."""
    minutes = int(getattr(cfg.conflict, "recent_logout_minutes", 0) or 0)
    if minutes <= 0:
        _set_rule_state(
            states,
            RULE_PANEL_WHILE_PLAYING_RECENT,
            available=False,
            reason=RECENT_LOGOUT_DISABLED_REASON,
        )
        return
    window_s = float(minutes) * 60.0
    _set_rule_state(states, RULE_PANEL_WHILE_PLAYING_RECENT, available=True, reason="")

    joins_by_steam: dict[str, list[float]] = {}
    for join in inputs.game_joins:
        steam64 = str(getattr(join, "steam64", "") or "")
        if steam64:
            joins_by_steam.setdefault(steam64, []).append(float(join.at))

    for logout in inputs.recent_logouts:
        steam64 = str(getattr(logout, "steam64", "") or "")
        if not steam64 or not in_scope(steam64):
            continue
        ended = float(logout.ended_at)
        # BRIEF H5 §3: el grupo de la cuenta del panel, en los dos sentidos. El
        # aviso queda asociado a la cuenta del panel (la de la sesión cerrada) y
        # la evidencia dice con qué cuenta del grupo se entró al juego.
        candidates = sorted(
            (at, account)
            for account in conflict.account_group(steam64, inputs.linked)
            for at in joins_by_steam.get(account, ())
            if 0.0 <= at - ended < window_s
        )
        if not candidates:
            continue
        joined_at, playing = candidates[0]
        key = entity_key("player", steam64, suffix=f"logout:{logout.session_id}")
        evidence = _recent_logout_evidence(logout, joined_at, window_s, now, playing)
        summary["minor"].append(
            {
                "steam64": steam64,
                "session_id": logout.session_id,
                "playing": playing,
                "joined_at": joined_at,
                "delay_s": evidence["delay_s"],
            }
        )
        title = (
            f"Salió del panel y entró al juego {evidence['delay_s']:.0f} s después: {steam64}"
        )
        # Sin la cuenta que jugó en el título (revisión de Sol R1): eso va en la
        # evidencia, que solo se sirve con `audit.view`.
        if _open_once(
            cfg.db_path,
            rule=RULE_PANEL_WHILE_PLAYING_RECENT,
            kind="player",
            key=key,
            title=title,
            evidence=evidence,
            now=now,
            first_event_at=joined_at,
            last_event_at=now,
        ):
            summary["opened"] += 1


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
            await background.to_thread_waiting(engine.evaluate)
        except (sqlite3.Error, OSError):
            continue
