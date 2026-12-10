"""Productor persistente del `.ADM` e identidad (SPEC-V3 §9).

Dos funciones que el ciclo de ingesta (`app.py`, integrador de otro carril) llama
en cada vuelta:

- ``ingest_cycle``: pide al ``AdmTailer`` el lote NUEVO de este sondeo, lo
  entrega a ``admstore.ingest`` con (fichero, generación) y publica la salud de
  la fuente. «Fuente caída» (``missing``/``stale``/``error``) **no** es
  «desconectado»: sin fichero no se inserta nada y el último estado conocido
  del jugador se queda como estaba (SPEC-V3 §9).
- ``feed_identity``: alimenta `uid_map` con los Steam64 que el panel ya conoce
  (grupos, usuarios, nombres de foto y eventos del mod) para poder abrir la
  ficha de alguien que no está en `groups.json`.

Decisiones de este módulo:

- El tailer sigue siendo el dueño de los offsets: aquí no se relee el fichero.
  ``AdmState.new_events`` (nuevo en ``sources/adm.py``) trae solo
  ``connected``/``disconnected`` del sondeo, así que reenviarlo a
  ``admstore.ingest`` dos veces no duplica nada (la clave única de §9 lo cubre).
- La generación es la de ``admstore.generation_of(file, cabecera)``: misma
  pareja fichero+cabecera -> mismo id; reinicio del servidor -> id nuevo.
- **Salud `stale`.** La spec fija los cuatro estados pero no el umbral. Se usa
  ``STALE_AFTER_SECONDS`` (15 min) sobre la marca más reciente de la fuente
  (último evento o `mtime` del fichero, lo que sea mayor). Un servidor sin
  nadie jugando también calla, así que el umbral es deliberadamente holgado;
  el estado es informativo y **no** descarta eventos ya leídos.
- ``feed_identity`` nunca lanza por una fuente rota: un `groups.json` ilegible,
  una tabla ausente o un Steam64 inválido simplemente no aportan filas.
  Devuelve cuántos UID distintos se han recordado en esta llamada.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any

from . import audit, identitymap
from .sources import adminqueue, admstore, groups as groups_source

#: Umbral de «stale» para la salud de la fuente (ver nota del módulo).
STALE_AFTER_SECONDS = 900.0

#: Estados que publica `ingest_cycle` (SPEC-V3 §9).
HEALTH_STATES = ("ok", "missing", "stale", "error")


def _unix(at: dt.datetime | None) -> float | None:
    """`AdmEvent.at` -> epoch UTC. Un naive es UTC (mismo criterio que admstore)."""
    if at is None:
        return None
    if at.tzinfo is None:
        return at.replace(tzinfo=dt.timezone.utc).timestamp()
    return at.timestamp()


def _health(state: Any, now: float) -> tuple[str, str]:
    """``ok`` | ``stale`` para un ``AdmState`` ya leído, con motivo."""
    marks: list[float] = []
    last = _unix(getattr(state, "last_event", None))
    if last is not None:
        marks.append(last)
    path = getattr(state, "path", None)
    if path is not None:
        try:
            marks.append(Path(path).stat().st_mtime)
        except OSError:
            pass
    if not marks:
        # Fichero recién creado y aún sin cabecera/eventos: no hay datos que
        # envejezcan, así que la fuente está viva.
        return "ok", ""
    latest = max(marks)
    if now - latest > STALE_AFTER_SECONDS:
        return "stale", f"sin actividad en el ADM desde hace {int(now - latest)} s"
    return "ok", ""


def ingest_cycle(cfg: Any, db: Path, tailer: Any, now: float) -> dict[str, Any]:
    """Un sondeo: persiste el lote nuevo y devuelve la salud de la fuente.

    No toca `app.py` ni guarda el tailer: el integrador lo conserva entre
    llamadas (los offsets viven en él). ``cfg`` se acepta por contrato con el
    ciclo de ingesta; el tailer ya lleva configurados perfil y glob.
    """
    del cfg  # el tailer trae la configuración; se mantiene la firma acordada
    db = Path(db)
    now = float(now)
    state = tailer.poll(now)

    path = getattr(state, "path", None)
    file = str(getattr(state, "file", "") or (Path(path).name if path is not None else ""))
    header = str(getattr(state, "header", "") or "")
    generation = admstore.generation_of(file, header) if file else ""

    status = str(getattr(state, "status", "error") or "error")
    reason = str(getattr(state, "error", "") or "")
    new_events = list(getattr(state, "new_events", []) or [])
    inserted = 0

    if status == "ok":
        # `new_events` ya viene filtrado a connected/disconnected.
        inserted = admstore.ingest(db, file, generation, new_events)
        status, reason = _health(state, now)
    elif status == "missing":
        # Fuente caída: no se inserta nada y no se infiere un desconectado.
        status = "missing"
        reason = reason or "ADM no disponible"
    else:
        status = "error"
        reason = reason or "error leyendo el ADM"

    return {
        "status": status,
        "reason": reason,
        "file": file,
        "header": header,
        "generation": generation,
        "new_events": len(new_events),
        "inserted": int(inserted),
    }


def _table_rows(db: Path, table: str, sql: str) -> list[sqlite3.Row]:
    """Filas de una tabla que puede no existir (BD nueva o de V2)."""
    path = Path(db)
    if not path.is_file():
        return []
    try:
        conn = audit.connect(path)
    except sqlite3.Error:
        return []
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if exists is None:
            return []
        return conn.execute(sql).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _profile_dir(cfg: Any) -> Path | None:
    dayz = getattr(cfg, "dayz", None)
    raw = getattr(dayz, "profile_dir", None)
    if raw is None or str(raw).strip() == "":
        return None
    return Path(raw)


def _snapshot_steam64s(profile_dir: Path | None) -> list[str]:
    """Steam64 de los nombres `<steam64>.json` de `admin/snapshots/`."""
    if profile_dir is None:
        return []
    try:
        directory = adminqueue.admin_dir(profile_dir) / "snapshots"
    except adminqueue.AdminQueueError:
        return []
    if not directory.is_dir():
        return []
    try:
        paths = sorted(directory.glob("*.json"))
    except OSError:
        return []
    return [
        path.stem
        for path in paths
        if adminqueue.PLAYER_UID_PATTERN.match(path.stem)
    ]


def feed_identity(cfg: Any, db: Path, now: float) -> int:
    """Alimenta `uid_map` desde grupos, `users`, fotos y eventos del mod.

    Devuelve el número de UID distintos recordados (idempotente: repetir la
    llamada devuelve el mismo número y no crea filas nuevas).
    """
    db = Path(db)
    now = float(now)
    profile = _profile_dir(cfg)
    remembered: set[str] = set()

    def feed(steam64: Any, source: str) -> None:
        try:
            uid = identitymap.remember(db, str(steam64), source, now)
        except (TypeError, ValueError):
            # Steam64 inválido o vacío: el evento/persona no aporta identidad.
            return
        remembered.add(uid)

    # 1) groups.json (m_PlayerUID del mod es el Steam64, adminqueue.py:62).
    if profile is not None:
        try:
            state = groups_source.read_groups(profile)
        except Exception:  # noqa: BLE001 - una fuente rota no para la ingesta
            state = None
        if state is not None:
            for group in state.groups:
                if group.leader_uid:
                    feed(group.leader_uid, "group")
                for member in group.members:
                    feed(member.uid, "group")

    # 2) Tabla `users` (la crea sgpanel/users.py; puede no existir todavía).
    for row in _table_rows(db, "users", "SELECT steam64 FROM users"):
        feed(row["steam64"], "user")

    # 3) Nombres de fichero de `admin/snapshots/<steam64>.json`.
    for steam64 in _snapshot_steam64s(profile):
        feed(steam64, "snapshot")

    # 4) Eventos del mod ya ingeridos (uid = Steam64, sources/events.py:10).
    for row in _table_rows(db, "events", "SELECT DISTINCT uid FROM events WHERE uid <> ''"):
        feed(row["uid"], "event")

    return len(remembered)
