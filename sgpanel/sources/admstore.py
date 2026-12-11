"""ADM persistido: eventos de conexión y estadísticas de juego (SPEC-V3 §9).

El `.ADM` es la única fuente de la que el panel saca «quién jugó y cuándo» sin
tocar el mod. `sources/adm.py` lo parsea en memoria y se queda con el último
evento por UID; aquí se guarda en `panel.db` para que sobreviva a los reinicios
y permita calcular la ficha (§8).

Solo se guardan `connected` y `disconnected` (los únicos formatos verificados
del log). El resto de líneas se descarta: el parser las clasifica como
`connecting`, `action` u `other`, y aquí no entran.

Decisiones que otros carriles necesitan conocer:

- **Generación.** Cada arranque del servidor abre un `.ADM` nuevo, cuya
  cabecera dice cuándo empezó («AdminLog started on ...»). Una generación es
  (fichero, cabecera): ``generation_of`` devuelve un id estable derivado de
  ambos, así que reingerir el mismo fichero da la misma generación y el
  fichero rotado da otra distinta. `last_state` y `online_uids` miran **solo**
  la generación pedida: un `connected` de un arranque anterior no es «jugando».
- **Hora sin zona.** `sources/adm.py` construye `AdmEvent.at` combinando la
  fecha de la cabecera con la hora de la línea, es decir, un `datetime`
  *naive*: el `.ADM` no trae zona **y DayZ lo escribe en hora local del
  servidor** (BRIEF h4-admtime). La fila guarda `adm.to_epoch(event.at, zone)`
  con la zona de `[dayz] adm_timezone` — la misma función que usan
  `serverlog`, `mapdata` y `v3ingest`, sin un segundo criterio. Las filas
  escritas antes de este cambio (interpretadas como UTC) se quedan como están:
  el panel V3 solo había corrido en una prueba.
- **Idempotencia.** `key = sha256(fichero|hora UTC|uid|kind|texto)` con
  `INSERT OR IGNORE` y `UNIQUE(key)`: reingerir el mismo lote, un solapamiento
  tras una rotación o dos líneas idénticas del mismo fichero en el mismo
  segundo no duplican filas (colapsan en la primera; es el precio de la clave
  que fija §9). La hora de la clave es **a propósito** la interpretación vieja
  (UTC, `_legacy_epoch`): cambiarla haría que la primera vuelta tras el
  despliegue reingiriera el ADM actual entero como duplicado. La segunda
  ocurrencia de la hora repetida (`fold=1`) añade un sufijo a la clave: son dos
  eventos distintos en la misma hora de pared. Si la clave ya existe con otro
  `at` (BD de la V3 anterior en UTC o cambio de `adm_timezone`), la ingesta
  **actualiza el `at` en su sitio** para que la generación activa quede en
  orden (NEON-R1 P1 #5).
- **Sesiones de juego.** Par `connected` → `disconnected` del mismo UID y la
  misma generación. Un `connected` sin cierre (siguiente `connected`, rotación
  o fin del log) no suma tiempo; un `disconnected` sin `connected` previo
  tampoco abre sesión.
- Las horas se devuelven como ISO 8601 UTC con sufijo ``Z``, la forma literal
  de §8.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .adm import AdmEvent, to_epoch

# Únicos formatos verificados del `.ADM` que se persisten.
KINDS = ("connected", "disconnected")

HEADER_PREFIX = "AdminLog started on"

SCHEMA = """
CREATE TABLE IF NOT EXISTS adm_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    key        TEXT NOT NULL UNIQUE,
    file       TEXT NOT NULL,
    generation TEXT NOT NULL,
    at         REAL NOT NULL,
    uid        TEXT NOT NULL,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    x          REAL,
    y          REAL,
    z          REAL
);
CREATE INDEX IF NOT EXISTS idx_adm_events_uid ON adm_events(uid, generation, at);
CREATE INDEX IF NOT EXISTS idx_adm_events_generation ON adm_events(generation, at);
"""


def _connect(db: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db), timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'adm_events'"
    ).fetchone()
    return row is not None


def init(db: Path) -> None:
    """Crea `adm_events` si falta. Idempotente."""
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(db)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _legacy_epoch(at: dt.datetime) -> float:
    """Interpretación **vieja** de la hora del ADM (naive = UTC).

    Solo se usa para la clave de idempotencia: la clave no puede cambiar o el
    primer sondeo tras el despliegue reingiere el ADM actual como duplicado.
    La hora que se guarda en `at` la decide `ingest` con `adm.to_epoch`.
    """
    if at.tzinfo is None:
        return at.replace(tzinfo=dt.timezone.utc).timestamp()
    return at.timestamp()


def _iso(stamp: float | None) -> str | None:
    """Epoch -> `2026-12-10T12:03:26Z`; None si no hay hora."""
    if stamp is None:
        return None
    moment = dt.datetime.fromtimestamp(float(stamp), dt.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def generation_of(file: str, header_started_at: str) -> str:
    """Id estable de la generación: (fichero, cabecera «AdminLog started on ...»).

    Acepta la línea de cabecera completa o solo la hora; se normaliza el
    prefijo y los espacios para que las dos formas den el mismo id.
    """
    header = " ".join(str(header_started_at or "").split())
    if header.startswith(HEADER_PREFIX):
        header = header[len(HEADER_PREFIX) :].strip()
    raw = f"{str(file or '').strip()}|{header}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _key(file: str, kind: str, event: AdmEvent) -> str:
    """`sha256(fichero|hora|uid|kind|texto)`: la clave única de §9.

    La hora sigue siendo la interpretación vieja (`_legacy_epoch`), de modo que
    las claves ya guardadas no cambian. Solo la segunda ocurrencia de la hora
    repetida (`fold=1`) añade un sufijo: son dos eventos distintos en el mismo
    instante de pared y sin él la clave los colapsaría (NEON-R1 P4/P5).
    """
    raw = "|".join(
        (
            file,
            _iso(_legacy_epoch(event.at)) or "",
            event.uid,
            kind,
            event.text or "",
        )
    )
    if getattr(event.at, "fold", 0) == 1:
        raw += "|fold=1"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def ingest(
    db: Path,
    file: str,
    generation: str,
    events: Iterable[AdmEvent],
    *,
    zone: dt.tzinfo | None = None,
) -> int:
    """Guarda `connected`/`disconnected` de un lote. Devuelve los nuevos insertados.

    `zone` es la de `[dayz] adm_timezone` (None = hora local de la máquina):
    con ella se convierte la hora de pared del `.ADM` a epoch en la columna
    `at`, mientras la clave sigue calculándose con la interpretación vieja
    (`_legacy_epoch`) para no reingerir lo ya guardado.

    Si la clave ya existe pero el `at` calculado es otro (filas escritas por la
    V3 anterior en UTC, o un cambio de `adm_timezone`), se **actualiza el `at`
    en su sitio** (NEON-R1 P1 #5): así la generación activa queda ordenada sin
    duplicar filas. Reingerir con la misma zona no cambia nada.
    """
    file = str(file or "")
    generation = str(generation or "")
    rows: list[tuple[Any, ...]] = []
    for event in events:
        kind = str(event.kind or "").strip().lower()
        if kind not in KINDS:
            continue
        uid = str(event.uid or "").strip()
        if not uid:
            continue
        key = _key(file, kind, event)
        position = event.position
        rows.append(
            (
                key,
                file,
                generation,
                to_epoch(event.at, zone),
                uid,
                str(event.name or ""),
                kind,
                None if position is None else float(position[0]),
                None if position is None else float(position[1]),
                None if position is None else float(position[2]),
            )
        )
    if not rows:
        return 0

    Path(db).parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(db)
    try:
        conn.executescript(SCHEMA)
        inserted = 0
        cursor = conn.cursor()
        for row in rows:
            cursor.execute(
                "INSERT OR IGNORE INTO adm_events"
                " (key, file, generation, at, uid, name, kind, x, y, z)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                row,
            )
            if cursor.rowcount:
                inserted += 1
                continue
            # La clave ya existía: el único dato que puede haber cambiado es la
            # interpretación de la hora (zona nueva). El `WHERE` evita escribir
            # cuando la reingesta es idéntica.
            cursor.execute(
                "UPDATE adm_events SET at = ? WHERE key = ? AND at <> ?",
                (row[3], row[0], row[3]),
            )
        conn.commit()
        return inserted
    finally:
        conn.close()


def _sessions(rows: Iterable[sqlite3.Row]) -> list[tuple[float, float]]:
    """Pares cerrados (inicio, fin) de un UID, por generación y en orden de hora."""
    sessions: list[tuple[float, float]] = []
    generation: str | None = None
    start: float | None = None
    for row in rows:
        if row["generation"] != generation:
            generation = row["generation"]
            start = None  # rotación: lo abierto se cierra sin tiempo
        at = float(row["at"])
        if row["kind"] == "connected":
            start = at  # un conectado sin cierre se cierra con el siguiente, sin tiempo
        elif start is not None:
            end = max(at, start)
            sessions.append((start, end))
            start = None
    return sessions


def stats(db: Path, uid: str, now: float, window_days: int = 30) -> dict:
    """Claves de `card.stats` (§8) de un UID según el ADM persistido."""
    now = float(now)
    try:
        days = max(0.0, float(window_days))
    except (TypeError, ValueError):
        days = 30.0
    window_start = now - days * 86400.0

    conn = _connect(db)
    try:
        if _table_exists(conn):
            uid = str(uid or "")
            event_rows = conn.execute(
                "SELECT generation, at, kind FROM adm_events WHERE uid = ?"
                " ORDER BY generation, at, id",
                (uid,),
            ).fetchall()
            seen_row = conn.execute(
                "SELECT MIN(at) AS first_seen, MAX(at) AS last_seen FROM adm_events WHERE uid = ?",
                (uid,),
            ).fetchone()
            coverage_row = conn.execute("SELECT MIN(at) AS coverage_since FROM adm_events").fetchone()
            name_rows = conn.execute(
                "SELECT name, MAX(at) AS last_at FROM adm_events"
                " WHERE uid = ? AND name <> '' GROUP BY name"
                " ORDER BY last_at DESC, name",
                (uid,),
            ).fetchall()
            connections = conn.execute(
                "SELECT COUNT(*) AS n FROM adm_events"
                " WHERE uid = ? AND kind = 'connected' AND at >= ?",
                (uid, window_start),
            ).fetchone()["n"]
        else:
            event_rows, name_rows, connections = [], [], 0
            seen_row = coverage_row = None
    finally:
        conn.close()

    total = 0.0
    recent = 0.0
    for start, end in _sessions(event_rows):
        total += end - start
        begin = max(start, window_start)  # recorta la sesión a la ventana
        stop = min(end, now)
        if stop > begin:
            recent += stop - begin

    return {
        "connections_30d": int(connections or 0),
        "played_seconds_30d": int(round(recent)),
        "played_seconds_total": int(round(total)),
        "first_seen": _iso(seen_row["first_seen"]) if seen_row is not None else None,
        "last_seen": _iso(seen_row["last_seen"]) if seen_row is not None else None,
        "names": [str(row["name"]) for row in name_rows],
        "coverage_since": _iso(coverage_row["coverage_since"]) if coverage_row is not None else None,
    }


def last_disconnect(db: Path, uid: str) -> dict | None:
    """Última desconexión del UID: `{"at": ISO, "pos": [x, y, z] | None}`."""
    conn = _connect(db)
    try:
        if not _table_exists(conn):
            return None
        row = conn.execute(
            "SELECT at, x, y, z FROM adm_events WHERE uid = ? AND kind = 'disconnected'"
            " ORDER BY at DESC, id DESC LIMIT 1",
            (str(uid or ""),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    pos = None
    if row["x"] is not None and row["y"] is not None and row["z"] is not None:
        pos = [float(row["x"]), float(row["y"]), float(row["z"])]
    return {"at": _iso(row["at"]), "pos": pos}


def last_state(db: Path, uid: str, generation: str) -> str | None:
    """`connected` | `disconnected` en ESA generación; None si el UID no aparece."""
    conn = _connect(db)
    try:
        if not _table_exists(conn):
            return None
        row = conn.execute(
            "SELECT kind FROM adm_events WHERE uid = ? AND generation = ?"
            " ORDER BY at DESC, id DESC LIMIT 1",
            (str(uid or ""), str(generation or "")),
        ).fetchone()
    finally:
        conn.close()
    return None if row is None else str(row["kind"])


def online_uids(db: Path, generation: str) -> set[str]:
    """UIDs cuyo último evento de la generación es `connected`."""
    conn = _connect(db)
    try:
        if not _table_exists(conn):
            return set()
        rows = conn.execute(
            "SELECT uid FROM ("
            "  SELECT uid, kind, ROW_NUMBER() OVER"
            "   (PARTITION BY uid ORDER BY at DESC, id DESC) AS position"
            "  FROM adm_events WHERE generation = ?"
            ") WHERE position = 1 AND kind = 'connected'",
            (str(generation or ""),),
        ).fetchall()
    finally:
        conn.close()
    return {str(row["uid"]) for row in rows}
