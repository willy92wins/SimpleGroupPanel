"""Ingesta del registro de eventos del mod (SPEC-V2 §3).

El mod escribe `$profile:SimpleGroup/events/events-<AAAAMMDD>.jsonl`, una línea
JSON por evento. Este módulo hace tail con offset por fichero persistido en
`kv` (igual que `AdmTailer` con el `.ADM`) y vuelca cada línea válida a la
tabla `events` de `panel.db`.

Contrato de línea (formato abierto: los tipos desconocidos se guardan igual):

    {"v": 1, "t": "2026-12-09T18:40:12Z", "type": "member_removed",
     "group": "<groupID>", "uid": "<steam64>", "by": "...", "reason": "..."}

Decisiones de robustez:
- Solo se consumen líneas completas (con `\\n`): una línea a medio escribir se
  queda pendiente hasta que se completa.
- Fichero más corto que el offset guardado = truncado/reescrito: se borran sus
  filas (los offsets ya no significan lo mismo) y se relee desde el principio.
- Línea corrupta o con campos inválidos: se salta, se cuenta en `skipped` y la
  ingesta sigue. `skipped` es acumulado y se guarda en `kv`.
- Rotación diaria del mod: se conservan todos los `events-*.jsonl` de los
  últimos 30 días (por la fecha del nombre) y se borran los más antiguos con
  sus offsets. Las filas de `events` no se borran (historial).
- Sin carpeta `events/`: estado `missing`, sin error.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import audit

EVENTS_SUBDIR = "events"
FILE_PREFIX = "events-"
FILE_SUFFIX = ".jsonl"
FILE_DATE_FORMAT = "%Y%m%d"
RETENTION_DAYS = 30

SKIPPED_KEY = "events_skipped"

OFFSET_KEY = "events_offset:{}"


@dataclass
class EventRow:
    """Línea ya validada, lista para la tabla `events`."""

    t: str
    at: float  # epoch UTC
    kind: str
    uid: str = ""
    grp: str = ""
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class EventsState:
    status: str  # ok | missing | error
    directory: Path | None = None
    files: list[dict[str, Any]] = field(default_factory=list)  # [{file, offset}]
    skipped: int = 0
    last_event: float | None = None
    error: str = ""


def events_dir(profile_dir: str | Path | None) -> Path | None:
    """`<profile>/SimpleGroup/events`, con caída a `<profile>/events` (tests/planos)."""
    if profile_dir is None:
        return None
    base = Path(profile_dir)
    nested = base / "SimpleGroup" / EVENTS_SUBDIR
    if nested.is_dir():
        return nested
    return base / EVENTS_SUBDIR


def file_date(name: str) -> dt.date | None:
    """Fecha del nombre `events-AAAAMMDD.jsonl`; None si no encaja."""
    if not (name.startswith(FILE_PREFIX) and name.endswith(FILE_SUFFIX)):
        return None
    stamp = name[len(FILE_PREFIX) : -len(FILE_SUFFIX)]
    try:
        return dt.datetime.strptime(stamp, FILE_DATE_FORMAT).date()
    except ValueError:
        return None


def _parse_time(value: Any) -> float | None:
    """ISO-8601 -> epoch UTC. Acepta `Z` y horas con desplazamiento."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp.timestamp()


def _clean_str(doc: dict[str, Any], key: str) -> str | None:
    """Campo opcional de texto; None si está presente con un tipo inválido."""
    if key not in doc or doc[key] is None:
        return ""
    value = doc[key]
    if not isinstance(value, str):
        return None
    return value


def parse_event_line(raw: str) -> EventRow | None:
    """Valida una línea. None = corrupta o con campos inválidos (se cuenta)."""
    text = raw.strip()
    if not text:
        return None
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    version = doc.get("v")
    if isinstance(version, bool) or version != 1:
        return None
    kind = doc.get("type")
    if not isinstance(kind, str) or not kind.strip():
        return None
    at = _parse_time(doc.get("t"))
    if at is None:
        return None
    uid = _clean_str(doc, "uid")
    grp = _clean_str(doc, "group")
    if uid is None or grp is None:
        return None
    return EventRow(t=str(doc.get("t")), at=at, kind=kind.strip(), uid=uid, grp=grp, payload=doc)


def _kv_int(db_path: str | Path, key: str) -> int:
    try:
        return int(audit.get_state(db_path, key, "0") or 0)
    except ValueError:
        return 0


class EventsTailer:
    """Sigue todos los `events-*.jsonl` de la carpeta del mod, con offset propio."""

    def __init__(
        self,
        profile_dir: str | Path | None,
        state_db: str | Path | None = None,
        *,
        retention_days: int = RETENTION_DAYS,
        now_fn: Any = None,
    ):
        self.profile_dir = Path(profile_dir) if profile_dir else None
        self.state_db = Path(state_db) if state_db else None
        self.retention_days = max(1, int(retention_days))
        self._now = now_fn or time.time
        self._offsets: dict[str, int] = {}
        if self.state_db:
            try:  # idempotente: permite usarlo sin un `Panel` delante
                audit.init_db(self.state_db)
            except Exception:  # noqa: BLE001 - sin BD se sigue ingresando en memoria
                pass
        self.skipped = _kv_int(self.state_db, SKIPPED_KEY) if self.state_db else 0
        self.last_event: float | None = None
        if self.state_db:
            self.last_event = audit.event_stats(self.state_db)["last_at"]

    # -- offsets ----------------------------------------------------------
    def _offset(self, name: str) -> int:
        if name in self._offsets:
            return self._offsets[name]
        offset = 0
        if self.state_db:
            try:
                offset = int(audit.get_state(self.state_db, OFFSET_KEY.format(name), "0") or 0)
            except ValueError:
                offset = 0
        self._offsets[name] = max(0, offset)
        return self._offsets[name]

    def _set_offset(self, name: str, offset: int) -> None:
        self._offsets[name] = max(0, int(offset))
        if self.state_db:
            try:
                audit.set_state(self.state_db, OFFSET_KEY.format(name), str(self._offsets[name]))
            except Exception:  # noqa: BLE001 - la BD caída no para la ingesta
                pass

    def _forget_offset(self, name: str) -> None:
        self._offsets.pop(name, None)
        if self.state_db:
            try:
                audit.set_state(self.state_db, OFFSET_KEY.format(name), "0")
            except Exception:  # noqa: BLE001
                pass

    def _bump_skipped(self, count: int = 1) -> None:
        if count <= 0:
            return
        self.skipped += count
        if self.state_db:
            try:
                audit.set_state(self.state_db, SKIPPED_KEY, str(self.skipped))
            except Exception:  # noqa: BLE001
                pass

    # -- limpieza ---------------------------------------------------------
    def cleanup(self, today: dt.date | None = None) -> list[str]:
        """Borra los `events-*.jsonl` de más de 30 días (por fecha del nombre)."""
        directory = events_dir(self.profile_dir)
        if directory is None or not directory.is_dir():
            return []
        today = today or dt.datetime.now(dt.timezone.utc).date()
        cutoff = today - dt.timedelta(days=self.retention_days)
        removed: list[str] = []
        for path in sorted(directory.glob(FILE_PREFIX + "*" + FILE_SUFFIX)):
            day = file_date(path.name)
            if day is None or day >= cutoff:
                continue
            try:
                path.unlink()
            except OSError:
                continue
            removed.append(path.name)
            self._forget_offset(path.name)
        return removed

    # -- tail -------------------------------------------------------------
    def poll(self, now: float | None = None) -> EventsState:
        now = self._now() if now is None else now
        directory = events_dir(self.profile_dir)
        if directory is None or not directory.is_dir():
            state = EventsState(status="missing", directory=directory, skipped=self.skipped)
            state.last_event = self._last_event()
            return state

        self.cleanup(today=dt.datetime.fromtimestamp(now, dt.timezone.utc).date())
        files: list[dict[str, Any]] = []
        errors: list[str] = []
        try:
            paths = sorted(directory.glob(FILE_PREFIX + "*" + FILE_SUFFIX))
        except OSError as exc:
            return EventsState(status="error", directory=directory, error=str(exc))

        for path in paths:
            try:
                self._ingest_file(path)
            except OSError as exc:
                errors.append(f"{path.name}: {exc}")
                continue
            files.append({"file": path.name, "offset": self._offset(path.name)})

        last = self._last_event()
        if errors:
            return EventsState(
                status="error",
                directory=directory,
                files=files,
                skipped=self.skipped,
                last_event=last,
                error="; ".join(errors),
            )
        return EventsState(status="ok", directory=directory, files=files, skipped=self.skipped, last_event=last)

    def _ingest_file(self, path: Path) -> None:
        name = path.name
        data = path.read_bytes()
        offset = self._offset(name)
        if len(data) < offset:
            # Truncado o reescrito: los offsets antiguos ya no valen.
            if self.state_db:
                try:
                    audit.delete_events_for_file(self.state_db, name)
                except Exception:  # noqa: BLE001
                    pass
            offset = 0
            self._set_offset(name, 0)

        chunk_start = offset
        chunk = data[offset:]
        cut = chunk.rfind(b"\n")
        if cut < 0:
            return  # nada completo todavía (línea a medio escribir)
        complete = chunk[: cut + 1]

        skipped = 0
        position = 0
        for raw_line in complete.split(b"\n")[:-1]:
            line_len = len(raw_line) + 1
            text = raw_line.decode("utf-8", errors="replace").rstrip("\r")
            if text.strip():
                event = parse_event_line(text)
                if event is None:
                    skipped += 1
                elif self.state_db:
                    try:
                        audit.add_event(
                            self.state_db,
                            file=name,
                            pos=chunk_start + position,
                            at=event.at,
                            t=event.t,
                            kind=event.kind,
                            uid=event.uid,
                            grp=event.grp,
                            payload=json.dumps(
                                event.payload, ensure_ascii=False, separators=(",", ":")
                            ),
                        )
                    except Exception:  # noqa: BLE001 - una BD rota no para el tail
                        pass
            position += line_len

        if skipped:
            self._bump_skipped(skipped)
        self._set_offset(name, chunk_start + len(complete))

    def _last_event(self) -> float | None:
        if not self.state_db:
            return self.last_event
        stats = audit.event_stats(self.state_db)
        self.last_event = stats["last_at"]
        return self.last_event
