"""Tail del `.ADM` (admin log) del servidor (SPEC §4.4).

Formato verificado (fixtures de DayZDiag reales):
  cabecera:  `AdminLog started on YYYY-MM-DD at HH:MM:SS`
  evento:    `HH:MM:SS | Player "<nombre>" (id=<id44> pos=<x, y, z>) <texto>`

Solo connect/disconnect están verificados; el resto se guarda como evento
genérico con el texto tras el paréntesis (no se inventan formatos de muerte).
La hora de cada línea se combina con la fecha de la cabecera; si retrocede,
se suma un día.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .. import audit

HEADER_RE = re.compile(
    r"AdminLog started on (\d{4})-(\d{2})-(\d{2}) at (\d{2}):(\d{2}):(\d{2})"
)
LINE_RE = re.compile(
    r'^(\d{2}):(\d{2}):(\d{2}) \| Player "(?P<name>[^"]*)" '
    r"\(id=(?P<uid>[A-Za-z0-9_\-=]+)(?: pos=<(?P<pos>[^>]*)>)?\)(?P<tail>.*)$"
)

#: Prefijo de cualquier línea fechada, encaje o no con `LINE_RE` (por ejemplo
#: las de StorageLogger `[StorageLog] ...` o las de otros mods). Solo se usa para
#: entregar al `raw_sink` las líneas que el parser de eventos descarta.
TIME_PREFIX_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2}) \| ")

#: Línea fechada tal cual: (momento del ADM, texto original completo).
RawLine = tuple[dt.datetime, str]

KINDS = {
    "is connected": "connected",
    "has been disconnected": "disconnected",
    "is connecting": "connecting",
}

# Únicos formatos que se persisten (SPEC-V3 §9): el lote nuevo que expone
# `poll()` se limita a ellos, igual que hace `admstore.ingest`.
PERSISTED_KINDS = ("connected", "disconnected")


@dataclass(frozen=True)
class AdmEvent:
    at: dt.datetime
    name: str
    uid: str
    kind: str  # connected | disconnected | connecting | action | other
    text: str
    position: tuple[float, float, float] | None = None


@dataclass
class AdmState:
    status: str  # ok | missing | error
    path: Path | None = None
    events: list[AdmEvent] = field(default_factory=list)
    latest: dict[str, AdmEvent] = field(default_factory=dict)
    last_event: dt.datetime | None = None
    age_seconds: float | None = None
    error: str = ""
    # V3 §9: lo que necesita el productor persistente para cada sondeo.
    # `events` sigue siendo el acumulado (reset/reglas lo usan); `new_events`
    # es solo el lote de este sondeo, limitado a connected/disconnected.
    file: str = ""
    header: str = ""
    new_events: list[AdmEvent] = field(default_factory=list)


def _position(raw: str | None) -> tuple[float, float, float] | None:
    if not raw:
        return None
    parts = [chunk.strip() for chunk in raw.split(",")]
    if len(parts) < 3:
        return None
    try:
        return (float(parts[0]), float(parts[1]), float(parts[2]))
    except ValueError:
        return None


class _AdmParser:
    def __init__(self) -> None:
        self.date: dt.date | None = None
        self.prev_time: dt.time | None = None
        self.header = ""
        # Fechado de TODAS las líneas con hora (no solo las de `Player`), para el
        # `raw_sink`. Va aparte para que la recolección de líneas crudas no cambie
        # ni un ápice lo que `parse_adm`/`AdmTailer` devuelven hoy.
        self._raw_date: dt.date | None = None
        self._raw_prev: dt.time | None = None

    def _collect_raw(self, line: str, raw: list[RawLine]) -> None:
        match = TIME_PREFIX_RE.match(line)
        if match is None or self._raw_date is None:
            return
        hour, minute, second = (int(match.group(i)) for i in (1, 2, 3))
        try:
            stamp = dt.time(hour, minute, second)
        except ValueError:
            return  # hora imposible: línea rota, sin fecha
        if self._raw_prev is not None and stamp < self._raw_prev:
            self._raw_date = self._raw_date + dt.timedelta(days=1)
        self._raw_prev = stamp
        raw.append((dt.datetime.combine(self._raw_date, stamp), line))

    def feed(self, text: str, raw: list[RawLine] | None = None) -> list[AdmEvent]:
        events: list[AdmEvent] = []
        for raw_line in text.splitlines():
            line = raw_line.rstrip("\r")
            if not line.strip():
                continue
            header = HEADER_RE.search(line)
            if header:
                year, month, day = (int(header.group(i)) for i in (1, 2, 3))
                try:
                    self.date = dt.date(year, month, day)
                except ValueError:
                    self.date = None
                self.prev_time = None
                self.header = header.group(0).strip()
                self._raw_date = self.date
                self._raw_prev = None
                continue
            if raw is not None:
                self._collect_raw(line, raw)
            match = LINE_RE.match(line)
            if not match:
                continue
            hour, minute, second = (int(match.group(i)) for i in (1, 2, 3))
            if self.date is None:
                continue  # sin fecha de cabecera no se puede fechar la línea
            try:
                stamp = dt.time(hour, minute, second)
            except ValueError:
                continue  # hora imposible (fichero corrupto): no es un evento
            if self.prev_time is not None and stamp < self.prev_time:
                self.date = self.date + dt.timedelta(days=1)
            self.prev_time = stamp
            tail = match.group("tail").strip()
            kind = KINDS.get(tail)
            if kind is None:
                kind = "action" if tail.startswith("performed ") else "other"
            events.append(
                AdmEvent(
                    at=dt.datetime.combine(self.date, stamp),
                    name=match.group("name"),
                    uid=match.group("uid"),
                    kind=kind,
                    text=tail,
                    position=_position(match.group("pos")),
                )
            )
        return events


def parse_adm(text: str) -> list[AdmEvent]:
    return _AdmParser().feed(text)


class AdmTailer:
    """Sigue el `.ADM` más reciente y acumula el resumen por jugador."""

    def __init__(
        self,
        profile_dir: str | Path | None,
        pattern: str = "*.ADM",
        state_db: str | Path | None = None,
        raw_sink: Callable[[list[RawLine]], object] | None = None,
    ):
        self.profile_dir = Path(profile_dir) if profile_dir else None
        self.pattern = pattern or "*.ADM"
        self.state_db = Path(state_db) if state_db else None
        # Recibe las líneas fechadas del lote nuevo, incluidas las que el parser de
        # eventos descarta (StorageLogger, otros mods): el registro de
        # `sources/serverlog.py` se alimenta de este mismo sondeo, sin releer nada.
        self.raw_sink = raw_sink
        self._path: Path | None = None
        self._offset = 0
        self._parser = _AdmParser()
        self.events: deque[AdmEvent] = deque(maxlen=2000)
        self.latest: dict[str, AdmEvent] = {}
        self.last_event: dt.datetime | None = None
        self.error = ""

    @property
    def header(self) -> str:
        """Cabecera «AdminLog started on ...» del fichero que se está siguiendo."""
        return self._parser.header

    def _reset(self, path: Path) -> None:
        self._path = path
        self._offset = 0
        self._parser = _AdmParser()
        self.events.clear()
        self.latest.clear()
        self.last_event = None

    def _persist_offset(self) -> None:
        if not (self.state_db and self._path):
            return
        try:
            audit.set_state(self.state_db, f"adm_offset:{self._path.name}", str(self._offset))
        except Exception:
            pass

    def poll(self, now: float | None = None) -> AdmState:
        now = time.time() if now is None else now
        if self.profile_dir is None or not self.profile_dir.is_dir():
            return AdmState(status="missing", error="dayz.profile_dir no disponible")

        try:
            files = sorted(
                self.profile_dir.glob(self.pattern),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except OSError as exc:
            return AdmState(status="error", error=str(exc))

        if not files:
            return AdmState(status="missing", error=f"sin ficheros {self.pattern}")

        path = files[0]
        if self._path is None:
            self._reset(path)
        elif path != self._path:
            self._reset(path)  # el servidor rotó: empezar el nuevo desde cero

        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self.error = str(exc)
            return AdmState(
                status="error",
                path=path,
                error=str(exc),
                latest=dict(self.latest),
                file=path.name,
                header=self.header,
            )

        if len(text) < self._offset:  # truncado: releer desde el principio
            self._reset(path)
            text = path.read_text(encoding="utf-8", errors="replace")

        if self._offset == 0:
            chunk = text
        else:
            chunk = text[self._offset:]
            cut = chunk.rfind("\n")
            chunk = chunk[: cut + 1] if cut >= 0 else ""

        raw: list[RawLine] | None = [] if self.raw_sink is not None else None
        new_events = self._parser.feed(chunk, raw) if chunk else []
        self._offset += len(chunk)
        for event in new_events:
            self.events.append(event)
            self.latest[event.uid] = event
            if self.last_event is None or event.at > self.last_event:
                self.last_event = event.at
        self._persist_offset()
        if raw and self.raw_sink is not None:
            try:
                self.raw_sink(raw)
            except Exception:  # noqa: BLE001 - un consumidor roto no tumba el sondeo
                pass

        age = None
        if self.last_event is not None:
            age = max(0.0, now - self.last_event.timestamp())
        return AdmState(
            status="ok",
            path=path,
            events=list(self.events),
            latest=dict(self.latest),
            last_event=self.last_event,
            age_seconds=age,
            file=path.name,
            header=self.header,
            new_events=[e for e in new_events if e.kind in PERSISTED_KINDS],
        )
