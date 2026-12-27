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

import base64
import copy
import datetime as dt
import hashlib
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .. import audit, scan
from ..identity import IdentityError, steam64_to_uid
from ..sources.serverlog import CATEGORIES
from .config import CentralSpec
from .letters import plain

Span = tuple[float | None, float | None]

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
-- Historia de un jugador: sus eventos por UID y las muertes, que llevan al autor en `raw`.
CREATE INDEX IF NOT EXISTS idx_server_events_uid
    ON server_events(
        server_id,
        json_extract(CASE WHEN json_valid(payload) THEN payload ELSE '{}' END, '$.uid'),
        at
    );
CREATE INDEX IF NOT EXISTS idx_server_events_deaths
    ON server_events(server_id, at) WHERE category = 'death';
-- Cuántos hay de cada tipo y la página de un tipo, sin abrir las demás filas.
CREATE INDEX IF NOT EXISTS idx_server_events_category
    ON server_events(server_id, category, at);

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

-- BRIEF v2.2: pareja `cftools_id` <-> Steam64 y nombre de CFTools, aprendidos
-- por `lookup`, `GSM/list` y `v2 player` (ver `sgpanel/central/identities.py`).
-- Persistente: sobrevive al reinicio, al contrario que la caché en memoria.
CREATE TABLE IF NOT EXISTS cftools_identities (
    cftools_id  TEXT PRIMARY KEY,
    steam64     TEXT,
    name        TEXT,
    name_source TEXT NOT NULL DEFAULT '',
    fetched_at  REAL NOT NULL DEFAULT 0,
    miss_until  REAL
);

-- Notas, Twitch y usuario personalizados de un jugador (BRIEF player-notes):
-- ligados al Steam64 y compartidos por todos los servidores. Aditiva: una
-- versión anterior del panel arranca con esta tabla y la ignora.
CREATE TABLE IF NOT EXISTS player_notes (
    steam64    TEXT PRIMARY KEY,
    notes      TEXT NOT NULL DEFAULT '',
    twitch     TEXT NOT NULL DEFAULT '',
    alias      TEXT NOT NULL DEFAULT '',
    updated_at REAL,
    updated_by TEXT
);
"""

#: Columnas de la foto que se leen al arrancar.
SNAPSHOT_COLUMNS = (
    "server_id, agent_id, agent_version, seq, sent_at, received_at, state, map, events_cursor"
)

#: Tope de una página de eventos (`limit` mayor se recorta, no da error).
# Tope por página: la tarjeta del mapa pide 5000 (capacidad del anillo de 1.x).
MAX_EVENT_PAGE = 5000

#: Campos del evento en los que busca `q` (el contrato excluye `raw` y `uid`).
SEARCH_FIELDS: tuple[str, ...] = ("name", "steam64", "text")

#: El UID de un evento, escrito como en `idx_server_events_uid`: solo así SQLite usa ese índice.
EVENT_UID = "json_extract(CASE WHEN json_valid(payload) THEN payload ELSE '{}' END, '$.uid')"

#: Con menos eventos guardados, buscar con un solo hilo no se nota.
ALONE_UP_TO = 50_000

#: Filas que borra de una vez la purga, y lo que descansa después: es cuando escriben los demás. SQLite mira
#: si puede cada 100 ms como mucho; con menos hueco, quien espera podría no entrar nunca.
PURGE_ROWS = 2000
PURGE_PAUSE = 0.1

#: Longitud máxima de `q` (más largo -> 400, contrato v2.2).
MAX_EVENT_QUERY = 100

#: Versión del cursor opaco de `before` (`v1:<at>:<id>` en base64url).
_BEFORE_VERSION = "v1"


def encode_before(at: float, event_id: int) -> str:
    """Cursor opaco de paginación hacia atrás para el evento `(at, id)`.

    Base64url de `v1:<at>:<id>`: el cliente no lo interpreta, solo lo reenvía
    en `before`. `at` va con `repr` (ida y vuelta exacta del `float`) e `id`
    desempata los eventos del mismo segundo (el `id` es el rowid de la tabla).
    """
    raw = f"{_BEFORE_VERSION}:{float(at)!r}:{int(event_id)}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_before(cursor: str) -> tuple[float, int]:
    """`encode_before` al revés. `ValueError` si el cursor no es válido."""
    text = str(cursor or "").strip()
    if not text:
        raise ValueError("cursor vacío")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
    except (ValueError, TypeError, UnicodeDecodeError) as exc:
        raise ValueError("cursor que no es base64url") from exc
    version, sep, rest = raw.partition(":")
    if not sep or version != _BEFORE_VERSION:
        raise ValueError("cursor de otra versión")
    at_text, sep2, id_text = rest.rpartition(":")
    if not sep2:
        raise ValueError("cursor incompleto")
    try:
        at = float(at_text)
        event_id = int(id_text)
    except ValueError as exc:
        raise ValueError("cursor ilegible") from exc
    if not math.isfinite(at) or event_id < 0:
        raise ValueError("cursor fuera de rango")
    return at, event_id


def init_db(db_path: str | Path) -> None:
    """Crea las tablas del central. Idempotente; `audit.init_db` va antes."""
    audit.init_db(db_path)
    conn = audit.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        # Hasta 2.0.0a11 la desconexión iba en `connection`. Idempotente; el código anterior lee
        # `disconnection` como categoría desconocida y la pinta como «Otros», sin perder la fila.
        # Con el servidor, SQLite usa el índice por tipo y no lee la tabla entera en cada arranque.
        conn.execute(
            "UPDATE server_events SET category = 'disconnection', "
            "payload = json_set(payload, '$.category', 'disconnection') "
            "WHERE server_id IN (SELECT DISTINCT server_id FROM server_events) "
            "AND category = 'connection' AND json_valid(payload) "
            "AND json_extract(payload, '$.kind') = 'disconnected'"
        )
        conn.commit()
    finally:
        conn.close()


def _with_disconnection(item: dict) -> dict:
    """Un agente de 2.0.0a11 o anterior manda la desconexión como `connection`: se corrige aquí."""
    if item.get("kind") == "disconnected" and item.get("category") == "connection":
        return {**item, "category": "disconnection"}
    return item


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


def _like(text: str, loose: Iterable[str] = ()) -> str:
    """Patrón de `LIKE … ESCAPE '!'` que encuentra `text` en cualquier sitio, con cualquier letra en el de las de `loose`."""
    return "%" + "".join("_" if char in loose else f"!{char}" if char in "!%_" else char for char in text) + "%"


def _like_any(q: str, names: Iterable[str]) -> str | None:
    """Patrón de `LIKE` que cumplen `q` y todos los `names`: el de `q`, con cualquier letra donde alguno lleva tilde.

    None si alguno no cabe en él, por ejemplo porque lleva la tilde suelta detrás de su letra.
    """
    names = list(names)
    marked = {plain(char) for name in names for char in name if not char.isascii()}
    loose = {char for char in q if not char.isascii() or char in marked}
    if not q.isprintable() or set(q) & {'"', "\\"}:
        return None
    shape = re.compile("".join("." if char in loose else re.escape(char) for char in q), re.IGNORECASE | re.ASCII | re.DOTALL)
    # Se busca en la línea guardada, donde una comilla del nombre lleva su barra delante.
    return _like(q, loose) if all(shape.search(json.dumps(name, ensure_ascii=False)) for name in names) else None


def _within(span: Span) -> tuple[str, list[float]]:
    """Condición de un trozo de tiempo: desde el primero, sin llegar al segundo."""
    limits = [(f" AND at {sign} ?", edge) for sign, edge in zip((">=", "<"), span) if edge is not None]
    return "".join(text for text, _ in limits), [edge for _, edge in limits]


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
        self._purge_lock = threading.Lock()
        #: Por servidor, hasta qué fila se ha contado y cuántos eventos hay de cada tipo.
        self._counts: dict[str, tuple[int, dict[str, int]]] = {}
        self._purges = 0
        self._counts_lock = threading.Lock()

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
                # El agente no conoce la cuenta de quien no tiene grupo; la foto, sí.
                accounts_by_uid: dict[str, str] = {}
                for player in state.get("players") or []:
                    if not isinstance(player, dict):
                        continue
                    player_uid, player_steam = player.get("uid"), player.get("steam64")
                    if isinstance(player_uid, str) and player_uid and isinstance(player_steam, str) and player_steam:
                        accounts_by_uid.setdefault(player_uid, player_steam)
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    cursor = _event_cursor(item)
                    stored = cursor
                    at = item.get("t")
                    at = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else now
                    if not item.get("steam64"):
                        event_uid = item.get("uid")
                        if isinstance(event_uid, str) and event_uid in accounts_by_uid:
                            item = {**item, "steam64": accounts_by_uid[event_uid]}
                    item = _with_disconnection(item)
                    category = str(item.get("category") or "")
                    raw = item.get("raw")
                    # Un agente que se reinicia relee su registro y lo manda con otro
                    # cursor: la misma línea a la misma hora ya está guardada.
                    conn.execute(
                        "INSERT OR IGNORE INTO server_events "
                        "(server_id, cursor, at, category, payload, received_at) "
                        "SELECT ?, ?, ?, ?, ?, ? WHERE NOT EXISTS ("
                        "SELECT 1 FROM server_events WHERE server_id = ? AND at = ? AND json_extract("
                        "CASE WHEN json_valid(payload) THEN payload ELSE '{}' END, '$.raw') = ?)",
                        (
                            server_id,
                            cursor,
                            at,
                            category,
                            json.dumps(item, ensure_ascii=False, separators=(",", ":")),
                            now,
                            server_id,
                            at,
                            raw if isinstance(raw, str) and raw else None,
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
                "state": state,
                "map": map_doc,
                "events_cursor": stored,
            }
            return stored

    # -- lectura ----------------------------------------------------------
    def photo(self, server_id: str) -> dict[str, Any] | None:
        """Última foto tal cual está guardada, sin copiar: solo para leer.

        Cada foto nueva sustituye a la anterior entera, así que quien la esté leyendo
        no ve cambios a medias. Quien necesite modificarla, que pida `latest`.

        Sin el lock a propósito: lo tiene quien guarda la foto hasta que el disco contesta,
        y quien solo lee no tiene por qué esperarlo.
        """
        return self._snapshots.get(server_id)

    def latest(self, server_id: str) -> dict[str, Any] | None:
        """Última foto del servidor (copia), o None si no hay ninguna."""
        return copy.deepcopy(self.photo(server_id))

    def age_seconds(self, server_id: str, now: float) -> float | None:
        snap = self.photo(server_id)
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
            snap = self.photo(server.id)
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
        until: float | None = None,
        limit: int = 200,
        category: str | None = None,
        categories: Iterable[str] | None = None,
        q: str | None = None,
        names: Iterable[str] = (),
        steam64: str | None = None,
        near: tuple[float, float, float] | None = None,
        before: str | None = None,
        count: bool = True,
        stop: scan.Stop | None = None,
    ) -> dict[str, Any]:
        """JSON de `GET /api/servers/{id}/server-events` (misma forma que en 1.x).

        Sin los argumentos nuevos el cuerpo es el de siempre (`events` y
        `categories` idénticos) más `matched` y `next_before`. Filtros, todos
        opcionales y combinables: `since`/`until` por `at`, `category` o
        `categories` (lista), `steam64` exacto y `q` como subcadena sin
        distinguir mayúsculas sobre `SEARCH_FIELDS` (nunca `raw` ni `uid`).
        Con `q`, valen también los de quien se llame como alguno de `names`.
        `near` es (x, z, metros): los de ese círculo. Los que no llevan posición, no.

        `matched` cuenta **todos** los que cumplen los filtros (no la página) y
        `next_before` es el cursor de `before` del último evento de la página
        cuando quedan más, o `None`. La paginación va por `(at, id)`: estable
        con varios eventos en el mismo segundo.

        Contar es mirar el historial entero, y la página puede salir mucho antes: con
        `count` a False, `matched` es None si no se sabe sin contar. Con `limit` a 0
        solo se cuenta. `stop` corta la búsqueda desde fuera (`scan.Stopped`).

        Con un millón de filas, mirarlas todas son segundos: nunca desde el bucle de eventos.
        """
        size = max(0, min(int(limit), MAX_EVENT_PAGE))
        selected = list(dict.fromkeys(str(name) for name in (categories or ()) if str(name)))
        if category:
            selected = [str(category)]
        clauses = ["server_id = ?"]
        params: list[Any] = [server_id]
        # SQLite elige el índice a ojo y con tantas filas equivocarse son segundos: aquí se le dice cuál.
        index = "idx_server_events_at"
        if steam64:
            # El UID solo depende de la cuenta. Se miran también las filas que no lo llevan.
            index = "idx_server_events_uid"
            try:
                uid = steam64_to_uid(steam64)
            except IdentityError:
                uid = ""
            clauses = [
                f"((server_id = ? AND {EVENT_UID} IN (?, '')) OR (server_id = ? AND {EVENT_UID} IS NULL))",
                "json_extract(payload, '$.steam64') = ?",
            ]
            params = [server_id, uid, server_id, str(steam64)]
        elif selected:
            index = "idx_server_events_category"
        if since is not None:
            clauses.append("at >= ?")
            params.append(float(since))
        if until is not None:
            clauses.append("at <= ?")
            params.append(float(until))
        if q:
            # `LIKE` solo iguala mayúsculas de la A a la Z: las demás que se hayan escrito se pasan a minúsculas en cada
            # campo. Con una función de Python por línea, un millón de eventos eran varios segundos más.
            q = "".join(char.lower() if len(char.lower()) == 1 else char for char in q)
            others = {char for char in q if not char.isascii() and len(char.upper()) == 1 and char.upper() != char}
            text = "json_extract(payload, '$.{}')"
            for char in others:
                text = f"replace({text}, '{char.upper()}', '{char}')"
            found = " OR ".join(f"{text.format(field)} LIKE ? ESCAPE '!'" for field in SEARCH_FIELDS)
            patterns = [_like(q)] * len(SEARCH_FIELDS)
            if q.isprintable() and not set(q) & {'"', "\\"}:
                # Tal cual está en la línea: descartar así las que no lo llevan ahorra abrir su JSON.
                found = f"payload LIKE ? ESCAPE '!' AND ({found})"
                patterns.insert(0, _like(q, others))
            names = list(names)
            if names:
                found = f"({found}) OR json_extract(payload, '$.name') IN (SELECT value FROM json_each(?))"
                patterns.append(json.dumps(names))
                loose = _like_any(q, names)
                if loose:
                    found = f"payload LIKE ? ESCAPE '!' AND ({found})"
                    patterns.insert(0, loose)
            clauses.append(f"({found})")
            params += patterns
        if near:
            x, z, radius = near
            # Primero un cuadro, un metro más grande: casi todos caen fuera y sale mucho más barato que medir la distancia.
            clauses.append(
                "{0} BETWEEN ? AND ? AND {1} BETWEEN ? AND ? AND ({0} - ?) * ({0} - ?) + ({1} - ?) * ({1} - ?) <= ?".format(
                    "json_extract(payload, '$.pos[0]')", "json_extract(payload, '$.pos[1]')"))
            edge = radius + 1
            params += [x - edge, x + edge, z - edge, z + edge, x, x, z, z, radius * radius]
        unfiltered = clauses == ["server_id = ?"]
        of_type = f"category IN ({', '.join('?' * len(selected))})"
        paged, paged_params = list(clauses), list(params)
        if before:
            paged.append("(at, id) < (?, ?)")
            paged_params.extend(decode_before(before))

        def read(conn: Any, span: Span) -> list[Any]:
            within, edges = _within(span)

            def page(condition: str = "1", *values: str) -> list[Any]:
                return conn.execute(
                    f"SELECT payload, at, id FROM server_events INDEXED BY {index} "
                    f"WHERE {' AND '.join(paged)} AND {condition}{within} ORDER BY at DESC, id DESC LIMIT ?",
                    (*paged_params, *values, *edges, size + 1),
                ).fetchall()

            if steam64 and selected:
                return page(of_type, *selected)
            if not selected:
                return page()
            # Cada tipo está en orden en el índice; todos juntos, no: se pide una página de cada uno.
            rows = [row for name in selected for row in page("category = ?", name)]
            return sorted(rows, key=lambda row: (row["at"], row["id"]), reverse=True)[: size + 1]

        def tally(conn: Any, span: Span) -> int:
            within, edges = _within(span)
            row = conn.execute(
                f"SELECT COUNT(*) AS total FROM server_events INDEXED BY {index} "
                f"WHERE {' AND '.join(clauses)} AND {of_type if selected else '1'}{within}",
                (*params, *selected, *edges),
            ).fetchone()
            return int(row["total"] or 0)

        stop = stop or scan.Stop()
        conn = audit.connect(self.db_path)
        try:
            with stop.watch(conn):
                counts = self._category_counts(conn, server_id)
                alone = not (q or near) or bool(steam64) or sum(counts.values()) <= ALONE_UP_TO
                spans = [(None, None)] if alone else self._spans(conn, server_id)
        finally:
            conn.close()
        matched = sum(total for name, total in counts.items() if not selected or name in selected) if unfiltered else None
        rows: list[Any] = []
        if matched != 0 and size:
            found = scan.by_parts(self.db_path, spans, read, stop, lambda found: sum(map(len, found)) > size)
            rows = [row for part in found for row in part][: size + 1]
        if matched is None and size and not before and len(rows) <= size:
            matched = len(rows)  # Han cabido todos: contarlos aparte sería mirar otra vez cada línea.
        elif matched is None and count:
            matched = sum(scan.by_parts(self.db_path, spans, tally, stop))
        next_before = None
        if len(rows) > size:
            last = rows[size - 1]
            next_before = encode_before(float(last["at"]), int(last["id"]))
            rows = rows[:size]
        events = [_loads(row["payload"], {}) for row in rows]
        categories_counts = {name: counts.get(name, 0) for name in CATEGORIES}
        for name, total in counts.items():
            categories_counts.setdefault(name, total)
        return {
            "events": events,
            "categories": categories_counts,
            "matched": matched,
            "next_before": next_before,
        }

    def _spans(self, conn: Any, server_id: str) -> list[Span]:
        """Trozos de tiempo con más o menos los mismos eventos, del más nuevo al más viejo, para mirar varios a la vez.

        Las filas entran casi por orden de hora: la hora de unas cuantas, repartidas, dice por dónde cortar.
        """
        # Uno a uno: juntos en una consulta, SQLite los busca recorriendo la tabla.
        low, high = (conn.execute(f"SELECT IFNULL({end}(id), 0) FROM server_events").fetchone()[0] for end in ("MIN", "MAX"))
        parts, cuts = scan.THREADS * 4, set()
        for number in range(1, parts):
            row = conn.execute(
                # Sin tope, con un servidor que dejó de mandar, esto leería lo de todos los demás.
                "SELECT at FROM (SELECT at, server_id FROM server_events NOT INDEXED WHERE id >= ? ORDER BY id LIMIT 500) "
                "WHERE server_id = ? LIMIT 1",
                (low + (high - low) * number // parts, server_id),
            ).fetchone()
            if row is not None:
                cuts.add(row["at"])
        edges = [None, *sorted(cuts, reverse=True), None]
        return list(zip(edges[1:], edges[:-1]))

    def _category_counts(self, conn: Any, server_id: str) -> dict[str, int]:
        """Cuántos eventos guardados hay de cada tipo, contando solo los que han llegado desde la última vez.

        Cada mapa abierto lo pregunta cada 15 s y contarlos todos, con un millón, son segundos. Los números de
        fila solo suben, así que nada nuevo queda por debajo de `top`; lo que se borra, lo borra la purga.
        """
        with self._counts_lock:
            purges = self._purges
            known = self._counts.get(server_id)
        top = int(conn.execute("SELECT MAX(id) AS top FROM server_events").fetchone()["top"] or 0)
        last, counts = known or (0, {})
        if known is None:
            rows = conn.execute(
                "SELECT category, COUNT(*) AS total FROM server_events INDEXED BY idx_server_events_category "
                "WHERE server_id = ? AND id <= ? GROUP BY category",
                (server_id, top),
            ).fetchall()
        elif top > last:
            rows = conn.execute(
                "SELECT category, COUNT(*) AS total FROM server_events NOT INDEXED "
                "WHERE id > ? AND id <= ? AND server_id = ? GROUP BY category",
                (last, top, server_id),
            ).fetchall()
        else:
            return counts
        counts = dict(counts)
        for row in rows:
            category = str(row["category"])
            counts[category] = counts.get(category, 0) + int(row["total"])
        with self._counts_lock:
            # Si entretanto ha pasado la purga, esta cuenta lleva filas que ya no están.
            if purges == self._purges and top >= self._counts.get(server_id, (0, {}))[0]:
                self._counts[server_id] = (top, counts)
        return counts

    def server_events_count(self, server_id: str) -> int:
        conn = audit.connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS total FROM server_events WHERE server_id = ?", (server_id,)
            ).fetchone()
        finally:
            conn.close()
        return int(row["total"] or 0)

    def purge_events(self, now: float) -> None:
        """Retención de eventos: una pasada por día UTC, en el ciclo de reglas del central.

        A trozos: borrar de golpe lo de un día tiene la base cogida segundos, y quien quiera escribir entretanto
        falla a los cinco.
        """
        day = str(int(float(now) // 86400.0))
        if day == self._last_purge_day or not self._purge_lock.acquire(blocking=False):
            return
        try:
            cutoff = float(now) - float(self.spec.events_retention_days) * 86400.0
            conn = audit.connect(self.db_path)
            try:
                old = [
                    int(row["id"])
                    for row in conn.execute(
                        "SELECT id FROM server_events WHERE received_at < ? ORDER BY id", (cutoff,)
                    )
                ]
                for start in range(0, len(old), PURGE_ROWS):
                    part = old[start : start + PURGE_ROWS]
                    conn.execute(
                        "DELETE FROM server_events WHERE id BETWEEN ? AND ? AND received_at < ?",
                        (part[0], part[-1], cutoff),
                    )
                    conn.commit()
                    time.sleep(PURGE_PAUSE)
            finally:
                conn.close()
                with self._counts_lock:
                    self._purges += 1
                    self._counts.clear()
            self._last_purge_day = day
        finally:
            self._purge_lock.release()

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
        snap = self.photo(server_id)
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
        """`open_critical`/`open_warning`/`open_info` del servidor: agentes + reglas del central."""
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
            "open_info": counts.get("info", 0),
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
        return [
            {**dict(row), "evidence": audit._loads_evidence(row["evidence"])}  # noqa: SLF001
            for row in rows
        ]
