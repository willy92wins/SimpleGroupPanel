"""Tail del `.ADM` (admin log) del servidor (SPEC §4.4).

Formato verificado (fixtures de DayZDiag reales):
  cabecera:  `AdminLog started on YYYY-MM-DD at HH:MM:SS`
  evento:    `HH:MM:SS | Player "<nombre>" (id=<id44> pos=<x, y, z>) <texto>`

Solo connect/disconnect están verificados; el resto se guarda como evento
genérico con el texto tras el paréntesis (no se inventan formatos de muerte).
La hora de cada línea se combina con la fecha de la cabecera. Con una zona que
tiene cambio de hora, la hora de pared que existe dos veces al retrasar el
reloj queda en la misma fecha y con `fold=1` (la segunda ocurrencia); si el
momento de pared ya pasó, la línea es del día siguiente. Ambos casos salen de
comparar epochs, no de umbrales de reloj (NEON-R1 P1 #4 / NEON-R2).

**La hora del `.ADM` es hora local del servidor**, no UTC (BRIEF h4-admtime:
la cabecera y el nombre del fichero coinciden con la hora local de la máquina,
y la última línea con el `mtime`). Aquí se construye `AdmEvent.at` sin zona
(hora de pared tal cual la escribe DayZ) y la conversión a epoch la hace
`to_epoch` con la zona configurada (`[dayz] adm_timezone`): «local» (la zona
de la máquina que corre el panel, que es la del servidor porque lee sus
ficheros) o un nombre IANA. **Todos** los que convierten horas del ADM usan
esa función: `AdmTailer.age_seconds`, `sources/admstore.py`,
`sources/serverlog.py`, `sources/mapdata.py` y `v3ingest.py`. El único sitio
que conserva la interpretación vieja (UTC) es la clave de idempotencia de
`admstore`: cambiarla reingiriría todo el ADM actual como duplicado.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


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

#: Valor de `[dayz] adm_timezone` que significa «la zona de esta máquina».
LOCAL = "local"


def zone_from_spec(spec: str | None) -> dt.tzinfo | None:
    """`[dayz] adm_timezone` -> tzinfo; `None` = zona local de la máquina.

    `"local"` (y vacío) devuelve `None`: la hora de pared se convierte con la
    zona del sistema operativo, DST incluido, que es la del servidor DayZ
    porque el panel lee sus ficheros. Cualquier otro texto se resuelve con
    `zoneinfo` (base IANA del sistema o el paquete `tzdata` en Windows); un
    nombre desconocido lanza `ValueError` con el nombre en el mensaje —
    `Config.validate()` lo convierte en error de arranque.
    """
    text = (spec or "").strip()
    if not text or text.lower() == LOCAL:
        return None
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(
            f"dayz.adm_timezone desconocida: {text!r} "
            f'(usa "{LOCAL}" o un nombre IANA como "Europe/Madrid")'
        ) from exc


def zone_for(cfg: Any) -> dt.tzinfo | None:
    """Zona del ADM de una `Config` (None = local). Ver `zone_from_spec`."""
    dayz = getattr(cfg, "dayz", None)
    return zone_from_spec(getattr(dayz, "adm_timezone", LOCAL))


def to_epoch(moment: dt.datetime, zone: dt.tzinfo | None = None) -> float:
    """Fecha + hora **sin zona** del `.ADM` -> epoch, leída en `zone`.

    Es la única conversión del panel para horas del ADM (BRIEF h4-admtime):

    - `zone=None` (lo normal, `adm_timezone = "local"`): hora local de la
      máquina, con el DST que aplique el sistema (`mktime` de `datetime`, que
      respeta `fold`). `fold=0` es la primera ocurrencia de la hora repetida
      de octubre y `fold=1` la segunda; en el resto de horas da igual.
    - `zone` IANA: se respeta el `fold` del `datetime` de entrada. El parser
      marca `fold=1` en la hora repetida al retrasar el reloj (NEON-R1 P1 #4),
      así que 02:05 del 25-oct en Madrid se lee como la segunda ocurrencia
      (01:05 UTC) y no colapsa una hora de sesión. `fold=0` sigue siendo la
      primera ocurrencia y la hora que no existe al adelantar el reloj (02:30
      del último domingo de marzo en Madrid) se lee con el desfase previo al
      salto, que es lo que da `zoneinfo` para `fold=0`: 02:30 -> 03:30 local
      (epoch de las 01:30 UTC).
    - Un `datetime` que ya trae zona se respeta tal cual.
    """
    if moment.tzinfo is not None:
        return moment.timestamp()
    if zone is None:
        return moment.timestamp()
    return moment.replace(tzinfo=zone).timestamp()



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


#: Tope de días hacia delante al resolver una hora anterior a la previa (un
#: `.ADM` no salta años; evita un bucle infinito con datos corruptos).
MAX_DAY_SEARCH = 400


class _AdmParser:
    def __init__(self, zone: dt.tzinfo | None = None) -> None:
        self.date: dt.date | None = None
        # 1 mientras la línea cae en la segunda ocurrencia de la hora repetida
        # del cambio de otoño (NEON-R1 P1 #4 / NEON-R2 P1 #1).
        self.fold = 0
        # Epoch del último momento resuelto: decide día y `fold` sin umbrales de
        # reloj, porque un hueco nocturno normal también cambia de día y un
        # retroceso de 11 h no es DST (NEON-R2 P1 #2).
        self._prev_epoch: float | None = None
        # Zona con la que se resuelve la hora ambigua (None = local): la misma
        # que `AdmTailer.zone` y `to_epoch`.
        self.zone = zone
        self.header = ""

    def _epoch(self, date: dt.date, stamp: dt.time, fold: int) -> float:
        return to_epoch(dt.datetime.combine(date, stamp).replace(fold=fold), self.zone)

    def _resolve(self, stamp: dt.time) -> dt.datetime | None:
        """Fecha y `fold` del momento, siempre posterior al anterior.

        Con zona, la hora repetida es la que tiene **dos** epochs distintos: se
        elige el primero que no haya pasado todavía y, si el de `fold=0` ya
        pasó y el de `fold=1` no, se marca `fold=1` (el reloj ha vuelto atrás).
        Si ninguno de los dos ha pasado aún, la línea es del día siguiente: un
        hueco de 11 h entre las 20:00 y las 09:00 es medianoche, no un cambio
        de hora (NEON-R2 P1 #1 y #2).
        """
        if self.date is None:
            return None
        date = self.date
        fold = self.fold
        prev = self._prev_epoch
        chosen = 0.0
        for _ in range(MAX_DAY_SEARCH):
            early = self._epoch(date, stamp, 0)
            late = self._epoch(date, stamp, 1)
            ambiguous = late != early
            if prev is None:
                fold, chosen = 0, early
            elif fold == 1 and ambiguous and late > prev:
                fold, chosen = 1, late
            elif fold == 0 and ambiguous and early <= prev < late:
                fold, chosen = 1, late
            else:
                fold, chosen = 0, early
            if prev is None or chosen >= prev:
                break
            date += dt.timedelta(days=1)
            fold = 0
        self.date, self.fold = date, fold
        self._prev_epoch = chosen
        return dt.datetime.combine(date, stamp).replace(fold=fold)

    def _collect_raw(self, line: str, raw: list[RawLine] | None) -> dt.datetime | None:
        """Avanza la fecha con **cualquier** línea con hora y devuelve su momento.

        La misma línea tiene que dar la misma fecha en `AdmEvent` y en
        `ServerLog`: por eso ambos leen de este único reloj, incluidas las
        líneas que el parser de eventos descarta ([StorageLog], mods...).
        """
        match = TIME_PREFIX_RE.match(line)
        if match is None:
            return None
        hour, minute, second = (int(match.group(i)) for i in (1, 2, 3))
        try:
            stamp = dt.time(hour, minute, second)
        except ValueError:
            return None  # hora imposible: línea rota, sin fecha
        moment = self._resolve(stamp)
        if moment is not None and raw is not None:
            raw.append((moment, line))
        return moment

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
                # La hora de la cabecera es la anterior más cercana: un log que
                # arranca a las 23:55 y sigue a las 00:02 ya cambia de día
                # (NEON-R1 P2). Antes se reiniciaba a None y el primer evento
                # quedaba 24 h atrás.
                header_time: dt.time | None
                try:
                    header_time = dt.time(
                        int(header.group(4)), int(header.group(5)), int(header.group(6))
                    )
                except ValueError:
                    header_time = None
                self.fold = 0
                self._prev_epoch = (
                    self._epoch(self.date, header_time, 0)
                    if header_time is not None and self.date is not None
                    else None
                )
                self.header = header.group(0).strip()
                continue
            moment = self._collect_raw(line, raw)
            match = LINE_RE.match(line)
            if not match or moment is None:
                continue
            tail = match.group("tail").strip()
            kind = KINDS.get(tail)
            if kind is None:
                kind = "action" if tail.startswith("performed ") else "other"
            events.append(
                AdmEvent(
                    at=moment,
                    name=match.group("name"),
                    uid=match.group("uid"),
                    kind=kind,
                    text=tail,
                    position=_position(match.group("pos")),
                )
            )
        return events


def parse_adm(text: str, zone: dt.tzinfo | None = None) -> list[AdmEvent]:
    return _AdmParser(zone).feed(text)


class AdmTailer:
    """Sigue el `.ADM` más reciente y acumula el resumen por jugador."""

    def __init__(
        self,
        profile_dir: str | Path | None,
        pattern: str = "*.ADM",
        raw_sink: Callable[[list[RawLine]], object] | None = None,
        zone: dt.tzinfo | None = None,
    ):
        self.profile_dir = Path(profile_dir) if profile_dir else None
        self.pattern = pattern or "*.ADM"
        # Recibe las líneas fechadas del lote nuevo, incluidas las que el parser de
        # eventos descarta (StorageLogger, otros mods): el registro de
        # `sources/serverlog.py` se alimenta de este mismo sondeo, sin releer nada.
        self.raw_sink = raw_sink
        # Zona con la que se lee la hora sin zona del `.ADM` (None = local);
        # solo la usa `age_seconds` — el resto de consumidores convierten con
        # `to_epoch` y su propia zona (`adm.zone_for(cfg)`).
        self.zone = zone
        self._path: Path | None = None
        self._offset = 0
        self._parser = _AdmParser(zone)
        self.events: deque[AdmEvent] = deque(maxlen=2000)
        self.latest: dict[str, AdmEvent] = {}
        self.last_event: dt.datetime | None = None
        # Epoch del `last_event`: ordena por tiempo real, no por hora de pared
        # (en la hora repetida `fold=1` es posterior a un `fold=0` mayor).
        self._last_event_epoch: float | None = None
        self.error = ""
        self._lock = threading.Lock()

    @property
    def header(self) -> str:
        """Cabecera «AdminLog started on ...» del fichero que se está siguiendo."""
        return self._parser.header

    def _reset(self, path: Path) -> None:
        self._path = path
        self._offset = 0
        self._parser = _AdmParser(self.zone)
        self.events.clear()
        self.latest.clear()
        self.last_event = None
        self._last_event_epoch = None

    def _unread(self, path: Path) -> bytes:
        """Las líneas completas que hay detrás de lo ya leído; la que está a medias, en el siguiente sondeo.

        Solo se lee lo nuevo: el `.ADM` de un día pasa de 30 MB y esto se pide
        varias veces cada pocos segundos, en la máquina del servidor.
        """
        with path.open("rb") as handle:
            handle.seek(self._offset)
            data = handle.read()
        return data[: data.rfind(b"\n") + 1]

    def poll(self, now: float | None = None) -> AdmState:
        """Lee lo nuevo. Lo piden a la vez el bucle (estado, mapa) y el hilo de las acciones (`turns`)."""
        with self._lock:
            return self._poll(time.time() if now is None else now)

    def _poll(self, now: float) -> AdmState:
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

        path, previous, data = files[0], self._path, b""
        try:
            if previous is not None and previous != path:
                # El servidor rotó: antes se acaba el fichero anterior, que al parar
                # escribe las desconexiones. El nuevo espera al siguiente sondeo, y
                # así cada línea sale con el suyo (`admstore` los distingue).
                with contextlib.suppress(OSError):
                    data = self._unread(previous)
            if data and previous is not None:
                path = previous
            else:
                if path != previous or path.stat().st_size < self._offset:
                    self._reset(path)  # nuevo o truncado: desde el principio
                data = self._unread(path)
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

        raw: list[RawLine] | None = [] if self.raw_sink is not None else None
        new_events = self._parser.feed(data.decode("utf-8", errors="replace"), raw)
        self._offset += len(data)
        for event in new_events:
            self.events.append(event)
            self.latest[event.uid] = event
            moment = to_epoch(event.at, self.zone)
            if self._last_event_epoch is None or moment > self._last_event_epoch:
                self.last_event = event.at
                self._last_event_epoch = moment
        if raw and self.raw_sink is not None:
            try:
                self.raw_sink(raw)
            except Exception:  # noqa: BLE001 - un consumidor roto no tumba el sondeo
                pass

        age = None
        if self.last_event is not None:
            # `last_event` es hora de pared del `.ADM`: se convierte con la zona
            # configurada (antes se leía como UTC y `age_seconds` salía con el
            # desfase del huso del servidor).
            age = max(0.0, now - to_epoch(self.last_event, self.zone))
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
