"""Eventos del servidor a partir del `.ADM`: parser puro y anillo en memoria.

Qué es (BRIEF h2-events): la lista de lo que pasa en el servidor —conexiones,
muertes con su causa, golpes, construcción, objetos (StorageLogger) e
interacciones— para pintarla a la derecha del mapa.

Este módulo **no lee el fichero**: `ServerLog.feed` recibe las líneas del mismo
sondeo del `.ADM` que ya hace `sources.adm.AdmTailer` (`raw_sink`), de modo que
hay una sola lectura del fichero y un solo offset compartidos con el resto del
panel (incidencias, identidad, `admstore`).

Decisiones de formato:

- `t` es el epoch de `fecha + HH:MM:SS | ` leído en la zona del ADM
  (`[dayz] adm_timezone`, ver `sources/adm.py:to_epoch`): DayZ escribe hora
  local del servidor, así que «local» (el valor por defecto) es lo correcto y
  un nombre IANA permite fijarla aunque el panel corra en otro huso.
- La posición del `.ADM` es `pos=<x, z, altura>` aunque el BRIEF la escriba
  `<x, y, z>`: el tercer valor es la altitud. Se comprueba con el mapa, que usa
  `position[1]` como z (`sources/mapdata.py:130`, y el fixture real
  `tests/fixtures/sample.ADM:6` con `pos=<13387.8, 5864.0, 5.6>`). Aquí `pos`
  sale como `[x, z]`, lo mismo que `AdmEvent.position` pero sin la altura.
- Las líneas con hora que no se reconocen **no se pierden**: salen como `other`
  con su `raw`. Las que no empiezan por `HH:MM:SS | ` (cabecera «AdminLog
  started on ...», basura suelta) no son eventos y devuelven `None`.
- La categoría es una de `CATEGORIES`. `hit` es un golpe sin muerte.
- **Una muerte, un evento.** El golpe mortal (`hit by ... (DEAD)` o `[HP: 0]`)
  y la línea `died. Stats>` del mismo jugador son la misma muerte aunque DayZ
  escriba las dos: el golpe no se publica nunca (ni como `death` ni como
  `hit`) y su causa pasa al `died`. La unión aguanta los dos órdenes y una
  diferencia de hasta `DEATH_WINDOW` segundos; los recuentos de `categories`
  cuentan una sola muerte.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import secrets
import threading
from collections import deque
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from .. import identity
from .adm import to_epoch

#: Categorías que expone la API (`categories` lleva el recuento de todas).
CATEGORIES: tuple[str, ...] = (
    "connection",
    "disconnection",
    "death",
    "hit",
    "build",
    "item",
    "interaction",
    "other",
)

#: Tamaño del anillo por defecto (configurable en el constructor).
DEFAULT_CAPACITY = 5000

TIME_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2}) \| (?P<rest>.*)$")

#: Superset de `adm.LINE_RE`: admite `(DEAD)` y `[HP: ...]`, que hoy se descartan.
PLAYER_RE = re.compile(
    r'^Player "(?P<name>[^"]*)"(?P<dead> \(DEAD\))? \(id=(?P<uid>[A-Za-z0-9_\-=]+)'
    r"(?: pos=<(?P<pos>[^>]*)>)?\)(?P<hp>\[HP:[^\]]*\])?(?P<tail>.*)$"
)

PLAYER_REF_RE = re.compile(r'^Player "(?P<name>[^"]*)"')

STORAGE_RE = re.compile(
    r"^\[StorageLog\]\s+\[(?P<action>[^\]]*)\]\s+\[(?P<steam64>\d+)\]\s+"
    r'"(?P<name>[^"]*)"\s+\[<(?P<pos>[^>]*)>\]\s*(?P<rest>.*)$'
)

#: `... at a distance of [1.55] m.` y la variante de MOVE con dos distancias.
DISTANCE_RE = re.compile(
    r"\s*at a distance of\s*\[[^\]]*\]\s*(?:/\s*\[[^\]]*\]\s*)?m\.?\s*$", re.IGNORECASE
)

ACTION_RE = re.compile(r"^(?P<what>\S+)\s+on\s+(?P<target>.+)$")

#: `WoodenWall on Fence with Hammer` / `WoodenWall from Fence with Hammer`.
BUILT_RE = re.compile(
    r"^(?P<part>.+?)\s+on\s+(?P<base>.+?)\s+with\s+(?P<tool>.+)$", re.IGNORECASE
)
DISMANTLED_RE = re.compile(
    r"^(?P<part>.+?)\s+from\s+(?P<base>.+?)\s+with\s+(?P<tool>.+)$", re.IGNORECASE
)

#: `... with AKM from 45.2 meters` al final de un `killed by`.
KILLED_WEAPON_RE = re.compile(
    r"^(?P<killer>.*?)(?:\s+with\s+(?P<weapon>.+?)\s+from\s+(?P<distance>[0-9.]+)\s+meters?)?\.?\s*$",
    re.IGNORECASE,
)

HIT_WEAPON_RE = re.compile(
    r"with\s+(?P<weapon>.+?)\s+from\s+(?P<distance>[0-9.]+)\s+meters?", re.IGNORECASE
)

#: Tope del resumen de una línea no reconocida (`text` es corto por contrato).
SHORT_TEXT = 300

#: Diferencia máxima entre el golpe mortal y el `died` de la misma muerte.
#: DayZ los escribe en el mismo segundo; el segundo de margen cubre que el
#: `died` caiga justo al cambiar de segundo.
DEATH_WINDOW = 1.0


@dataclass
class ServerEvent:
    """Un evento del registro. `cause` es interno (no sale en `as_dict`).

    `seq` es el número de entrada dentro de este proceso (1, 2, 3…) y forma,
    con el sello de arranque del `ServerLog`, el cursor del agente 2.0
    (`ServerLog.since`). No sale en `as_dict` para no cambiar `/api/server-events`.
    """

    t: float
    kind: str
    category: str
    steam64: str = ""
    uid: str = ""
    name: str = ""
    pos: list[float] | None = None
    text: str = ""
    raw: str = ""
    cause: str = ""
    seq: int = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "t": self.t,
            "kind": self.kind,
            "category": self.category,
            "steam64": self.steam64,
            "uid": self.uid,
            "name": self.name,
            "pos": list(self.pos) if self.pos else None,
            "text": self.text,
            "raw": self.raw,
        }


# -- utilidades de línea ---------------------------------------------------


def _unix(
    date: dt.date, stamp: dt.time, zone: dt.tzinfo | None = None, *, fold: int = 0
) -> float:
    """`fecha + hora` del ADM -> epoch en la zona del ADM (None = local).

    DayZ escribe el `.ADM` en hora local del servidor; `adm.to_epoch` es la
    única conversión del panel (`sources/adm.py:to_epoch`). `fold=1` es la
    segunda vez de la hora repetida del cambio de otoño (NEON-R1 P1 #4).
    """
    return to_epoch(dt.datetime.combine(date, stamp).replace(fold=fold), zone)


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= SHORT_TEXT else text[: SHORT_TEXT - 1] + "…"


def _pos(raw: str | None, *, height_second: bool = False) -> list[float] | None:
    """Posición -> `[x, z]`, sin la altura.

    El `.ADM` escribe `<x, z, altura>` (mapdata.py:130). StorageLogger escribe el
    vector del motor tal cual, `<x, altura, z>` (`FormatPos` del mod), así que sus
    líneas piden `height_second=True`: con el orden del ADM la altura salía como z.
    """
    if not raw:
        return None
    parts = [chunk.strip() for chunk in raw.split(",")]
    if len(parts) < (3 if height_second else 2):
        return None
    try:
        x = float(parts[0])
        z = float(parts[2] if height_second else parts[1])
    except ValueError:
        return None
    if not (math.isfinite(x) and math.isfinite(z)):
        return None
    # Al salir, el motor escribe a veces el mínimo de un float: no es una posición.
    if abs(x) > 1e6 or abs(z) > 1e6:
        return None
    return [x, z]


def _who(raw: str) -> str:
    """Sujeto de un `hit by` / `killed by` en castellano."""
    raw = raw.strip().rstrip(".")
    player = PLAYER_REF_RE.match(raw)
    if player:
        return f'el jugador "{player.group("name")}"'
    if raw.lower().startswith("infected"):
        return "un infectado"
    return raw or "algo"


def _hit_cause(rest: str) -> str:
    """Causa de un `hit by <resto>`: `por FallDamageHealth`, `por el jugador "Ana" con AKM a 45 m`."""
    attacker, _sep, detail = rest.partition(" into ")
    cause = f"por {_who(attacker)}"
    match = HIT_WEAPON_RE.search(detail)
    if match:
        weapon = match.group("weapon").strip()
        distance = match.group("distance").strip()
        if weapon:
            cause += f" con {weapon}"
        if distance:
            cause += f" a {distance} m"
    return cause


def _killed_cause(rest: str) -> str:
    """Causa de un `killed by <resto>` (jugador con arma o clase de infectado)."""
    match = KILLED_WEAPON_RE.match(rest)
    if match is None:
        return f"por {_who(rest)}"
    cause = f"por {_who(match.group('killer'))}"
    weapon = (match.group("weapon") or "").strip()
    distance = (match.group("distance") or "").strip()
    if weapon:
        cause += f" con {weapon}"
    if distance:
        cause += f" a {distance} m"
    return cause


def _clean_place(raw: str) -> str:
    """Lugar de un StorageLog sin posición: `suelo`, `personaje`, `WoodenCrate`.

    De los contenedores se descarta el modo `(cargo)` (el nombre ya lo dice);
    de `CHARACTER` sí importa (`hands` no se pinta, `cargo` se traduce).
    """
    text = re.sub(r"\[<[^>]*>\]", "", raw).strip().rstrip(".")
    mode = ""
    match = re.search(r"\(([^()]*)\)\s*$", text)
    if match:
        candidate = match.group(1).strip()
        if not candidate.lower().startswith("attached:"):
            mode = candidate
        text = text[: match.start()].strip()
    lowered = text.lower()
    if lowered == "ground":
        return "suelo"
    if lowered == "infected":
        return "infectado"
    if lowered == "character":
        if mode and mode.lower() == "cargo":
            return "personaje (carga)"
        return "personaje"
    return text


def _from(label: str) -> str:
    if label == "suelo":
        return "del suelo"
    if label == "personaje":
        return "del personaje"
    return f"de {label}"


def _to(label: str) -> str:
    if label == "suelo":
        return "al suelo"
    if label == "personaje":
        return "al personaje"
    return f"en {label}"


def _clean_item(raw: str) -> str:
    text = re.sub(r"\[<[^>]*>\]", "", raw).strip().rstrip(".")
    return text or "algo"


def _item_text(kind: str, item: str, src: str, dst: str) -> str:
    if kind == "pickup":
        return f"cogió {item} {_from(src)}"
    if kind == "drop":
        return f"tiró {item} {_to(dst)}"
    if kind == "take":
        return f"sacó {item} {_from(src)}"
    if kind == "put":
        return f"guardó {item} {_to(dst)}"
    if kind == "attach":
        return f"enganchó {item} {_to(dst)}"
    if kind == "detach":
        return f"desenganchó {item} {_from(src)}"
    if kind.startswith("move"):
        return f"movió {item} {_from(src)} {_to(dst)}"
    return f"{kind}: {item} {_from(src)} {_to(dst)}"


# -- parser puro -----------------------------------------------------------


def _player_event(t: float, rest: str) -> ServerEvent:
    match = PLAYER_RE.match(rest)
    if match is None:
        # Empieza por `Player ` pero no encaja (línea rota): no se pierde.
        return ServerEvent(t=t, kind="other", category="other", text=_short(rest))

    tail = match.group("tail").strip()
    lowered = tail.lower()
    dead = bool(match.group("dead"))
    event = ServerEvent(
        t=t,
        kind="other",
        category="other",
        uid=match.group("uid"),
        name=match.group("name"),
        pos=_pos(match.group("pos")),
        text=_short(tail) or "sin texto",
    )

    if lowered == "is connected":
        event.kind, event.category, event.text = "connected", "connection", "se conectó"
    elif lowered == "is connecting":
        event.kind, event.category, event.text = "connecting", "connection", "conectando"
    elif lowered == "has been disconnected":
        event.kind, event.category, event.text = "disconnected", "disconnection", "se desconectó"
    elif lowered.startswith("died"):
        event.kind, event.category, event.text = "died", "death", "murió (causa desconocida)"
    elif lowered.startswith("killed by "):
        event.kind, event.category = "killed", "death"
        event.cause = _killed_cause(tail[len("killed by ") :])
        event.text = f"asesinado {event.cause}"
    elif lowered.startswith("committed suicide"):
        event.kind, event.category, event.text = "suicide", "death", "se suicidó"
    elif lowered.startswith("bled out"):
        event.kind, event.category, event.text = "bled_out", "death", "murió desangrado"
    elif lowered.startswith("hit by "):
        cause = _hit_cause(tail[len("hit by ") :])
        if dead:
            event.kind, event.category = "hit_dead", "death"
            event.cause = cause
            event.text = f"murió {cause}"
        else:
            event.kind, event.category, event.text = "hit", "hit", f"golpeado {cause}"
    elif lowered.startswith("is unconscious") or lowered.startswith("unconscious"):
        event.kind, event.category, event.text = "unconscious", "interaction", "quedó inconsciente"
    elif lowered.startswith("regained consciousness"):
        event.kind, event.category, event.text = "conscious", "interaction", "recuperó la consciencia"
    elif lowered.startswith("performed "):
        event.kind, event.category = "emote", "interaction"
        event.text = f"emote {tail[len('performed '):].strip()}"
    elif lowered.startswith("placed "):
        event.kind, event.category = "placed", "item"
        event.text = f"colocó {tail[len('placed '):].strip()}"
    elif lowered.startswith("built "):
        event.kind, event.category = "built", "build"
        built = BUILT_RE.match(tail[len("built ") :])
        event.text = (
            f"construyó {built.group('part')} en {built.group('base')} con {built.group('tool')}"
            if built
            else _short(tail)
        )
    elif lowered.startswith("dismantled "):
        event.kind, event.category = "dismantled", "build"
        dismantled = DISMANTLED_RE.match(tail[len("dismantled ") :])
        event.text = (
            f"desmontó {dismantled.group('part')} de {dismantled.group('base')} "
            f"con {dismantled.group('tool')}"
            if dismantled
            else _short(tail)
        )
    elif lowered.startswith("folded "):
        event.kind, event.category = "folded", "item"
        event.text = f"plegó {tail[len('folded '):].strip()}"
    return event


def _storage_event(t: float, rest: str) -> ServerEvent:
    match = STORAGE_RE.match(rest)
    if match is None:
        return ServerEvent(t=t, kind="other", category="other", text=_short(rest))

    action = match.group("action").strip()
    kind = action.lower().replace("?nearest", "_nearest")
    body = match.group("rest").strip()
    suspicious = body.endswith("[SUSPICIOUS]")
    if suspicious:
        body = body[: -len("[SUSPICIOUS]")].strip()
    body = DISTANCE_RE.sub("", body).strip()

    steam64 = ""
    uid = ""
    raw_steam = match.group("steam64").strip()
    try:
        steam64 = str(identity.normalize_steam64(raw_steam))
        uid = identity.steam64_to_uid(steam64)
    except identity.IdentityError:
        steam64 = raw_steam  # la línea lo trae: se conserva aunque no valide

    event = ServerEvent(
        t=t,
        kind=kind or "storage",
        category="item",
        steam64=steam64,
        uid=uid,
        name=match.group("name"),
        pos=_pos(match.group("pos"), height_second=True),
        text=_short(body),
    )

    if kind == "spawn":
        # `[SPAWN] ... new|respawn`: personaje nuevo en el mundo (README de StorageLogger).
        event.category = "connection"
        how = body.split()[0].lower() if body else ""
        event.text = {"respawn": "reapareció", "new": "apareció con un personaje nuevo"}.get(
            how, "apareció"
        )
    elif kind == "action":
        event.category = "interaction"
        parsed = ACTION_RE.match(body)
        if parsed:
            target = _clean_place(parsed.group("target"))
            event.text = f"interactuó con {target} ({parsed.group('what')})"
        else:
            event.text = _short(body) or "interacción"
    else:
        item_part, sep, remainder = body.partition(" from ")
        source_raw, sep2, target_raw = remainder.partition(" TO ")
        if sep and sep2:
            item = _clean_item(item_part)
            source = _clean_place(source_raw)
            target = _clean_place(target_raw)
            event.text = _item_text(kind, item, source, target)
        else:
            event.text = _short(body) or "objeto"

    if suspicious:
        event.text = f"{event.text} (sospechoso)"
    return event


def parse_line(
    date: dt.date, line: str, zone: dt.tzinfo | None = None, *, fold: int = 0
) -> ServerEvent | None:
    """Una línea del `.ADM` -> `ServerEvent`, o `None` si no es un evento.

    `line` es la línea original tal cual está en el fichero (con `HH:MM:SS | `);
    `date` es la fecha de la cabecera vigente (la resuelve el tailer), `zone`
    la zona en la que leer su hora (None = la del sistema, `adm_timezone =
    "local"`) y `fold` la marca de la hora repetida que trae el tailer.
    """
    if not isinstance(line, str):
        return None
    match = TIME_RE.match(line.rstrip("\r"))
    if match is None:
        return None
    try:
        stamp = dt.time(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None  # hora imposible: línea rota
    rest = match.group("rest").strip()
    if not rest:
        return None

    t = _unix(date, stamp, zone, fold=fold)
    if rest.startswith("Player "):
        event = _player_event(t, rest)
    elif rest.startswith("[StorageLog]"):
        event = _storage_event(t, rest)
    else:
        event = ServerEvent(t=t, kind="other", category="other", text=_short(rest))
    event.raw = line
    return event


# -- registro en memoria ---------------------------------------------------


class ServerLog:
    """Anillo de los últimos `capacity` eventos, alimentado por el tailer del ADM.

    `feed` recibe `(datetime, línea)` del sondeo de `AdmTailer` y resuelve el
    Steam64 de las líneas vanilla con el mismo mapa UID -> Steam64 que usa el
    panel (`resolve`, de `app.Panel._feed_serverlog`). Es idempotente por
    `(t, raw)`: la rotación/relectura del `.ADM` no duplica filas.

    Cursor (Panel 2.0, `docs/AGENT-PROTOCOL.md`): cada entrada recibe un `seq`
    que crece de uno en uno mientras vive el proceso. El cursor que publica el
    agente es `"<sello>:<seq>"`, con un sello aleatorio por `ServerLog`: dentro
    del proceso es monotónico y, tras un reinicio, un cursor viejo no puede
    coincidir con una entrada nueva del anillo. `since()` devuelve las entradas
    posteriores a un cursor; un cursor de otro arranque (o ilegible) se trata
    como «desde el principio del anillo», que es lo único que el agente puede
    reenviar.
    """

    def __init__(self, capacity: int = DEFAULT_CAPACITY, zone: dt.tzinfo | None = None) -> None:
        if int(capacity) <= 0:
            raise ValueError("capacity debe ser > 0")
        self.capacity = int(capacity)
        # Zona del ADM (None = la del sistema): las líneas llegan con la fecha
        # de la cabecera y la hora de pared del fichero.
        self.zone = zone
        self._events: deque[ServerEvent] = deque()
        self._keys: set[tuple[float, str]] = set()
        self._steam_by_uid: dict[str, str] = {}
        # Sello de este arranque y contador de entradas (cursor).
        self._boot = secrets.token_hex(4)
        self._next_seq = 1
        # Golpes mortales sin su `died` todavía: uid -> (t, causa). El `died`
        # puede llegar antes (entonces la muerte ya está en el anillo y el
        # golpe la corrige) o después (aquí se guarda la causa hasta que llega).
        self._lethal: dict[str, tuple[float, str]] = {}
        self._lock = threading.RLock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)

    # -- ingesta ----------------------------------------------------------

    def _resolve_steam64(self, event: ServerEvent, resolve: Callable[[str], str | None] | None) -> str:
        if event.steam64:
            if event.uid:
                self._steam_by_uid.setdefault(event.uid, event.steam64)
            return event.steam64
        if not event.uid:
            return ""
        cached = self._steam_by_uid.get(event.uid)
        if cached is not None:
            return cached
        if resolve is None:
            return ""
        try:
            value = resolve(event.uid)
        except Exception:  # noqa: BLE001 - una fuente de identidad rota no pierde el evento
            return ""
        if value:
            self._steam_by_uid[event.uid] = value
            return value
        return ""

    def _died_event_for(self, event: ServerEvent) -> ServerEvent | None:
        """El `died` del mismo jugador dentro de `DEATH_WINDOW`, si ya salió."""
        # El anillo está en orden de llegada; se mira una cola corta por si el
        # fichero rotó y se releyó, sin recorrer las 5000 entradas por muerte.
        for offset, other in enumerate(reversed(self._events)):
            if offset >= 200:
                break
            if other.uid == event.uid and other.kind == "died" and abs(other.t - event.t) <= DEATH_WINDOW:
                return other
        return None

    def _absorb_death(self, event: ServerEvent) -> bool:
        """Une el golpe mortal con su `died`. True = el evento no se publica.

        DayZ escribe la muerte de una caída en dos líneas:
        `hit by ... (DEAD)` + `died. Stats>` (mismo segundo, cualquier orden).
        El golpe solo aporta la causa: no sale como evento propio, así que
        `/api/server-events` y `categories` cuentan una muerte, no dos.
        Un `hit by` sin `(DEAD)` no entra aquí: sigue siendo un `hit`.
        """
        if event.kind == "hit_dead":
            died = self._died_event_for(event)
            if died is not None:
                died.cause = event.cause
                died.text = f"murió {event.cause}"
            elif event.uid:
                self._lethal[event.uid] = (event.t, event.cause)
            return True
        if event.kind == "died" and event.uid:
            pending = self._lethal.pop(event.uid, None)
            if pending is not None and abs(pending[0] - event.t) <= DEATH_WINDOW:
                event.cause = pending[1]
                event.text = f"murió {pending[1]}"
        return False

    def _prune_deaths(self) -> None:
        if len(self._lethal) <= 512:
            return
        newest = max(event.t for event in self._events) if self._events else 0.0
        self._lethal = {
            uid: pending
            for uid, pending in self._lethal.items()
            if newest - pending[0] <= DEATH_WINDOW
        }

    def feed(
        self,
        lines: Iterable[tuple[dt.datetime, str]],
        *,
        resolve: Callable[[str], str | None] | None = None,
    ) -> int:
        """Añade líneas al anillo. Devuelve cuántas entraron (sin duplicados)."""
        added = 0
        with self._lock:
            for at, line in lines:
                event = parse_line(at.date(), line, self.zone, fold=at.fold)
                if event is None:
                    continue
                if not event.steam64:
                    event.steam64 = self._resolve_steam64(event, resolve)
                if self._absorb_death(event):
                    continue
                key = (event.t, event.raw)
                if key in self._keys:
                    continue
                if len(self._events) >= self.capacity:
                    oldest = self._events.popleft()
                    self._keys.discard((oldest.t, oldest.raw))
                self._events.append(event)
                self._keys.add(key)
                event.seq = self._next_seq
                self._next_seq += 1
                added += 1
            self._prune_deaths()
        return added

    # -- consulta ---------------------------------------------------------

    def cursor(self) -> str:
        """Cursor de la última entrada del anillo (`"<sello>:<seq>"`)."""
        with self._lock:
            return f"{self._boot}:{self._next_seq - 1}"

    def _cursor_start(self, cursor: object) -> int:
        """`seq` desde el que continuar: 0 si el cursor falta o es de otro arranque."""
        if cursor is None:
            return 0
        text = str(cursor).strip()
        if not text:
            return 0
        boot, sep, seq = text.partition(":")
        if not sep or boot != self._boot:
            return 0
        try:
            return max(0, int(seq))
        except ValueError:
            return 0

    def since(self, cursor: object = None, *, limit: int = 500) -> tuple[list[dict[str, object]], str]:
        """Entradas posteriores a `cursor`, de la más vieja a la más nueva.

        Devuelve `(items, cursor_nuevo)`: como mucho `limit` eventos (>= 1) y el
        cursor del último que entra. Si no hay nada nuevo, el cursor no
        retrocede (un cursor viejo del mismo arranque se queda donde estaba).
        """
        start = self._cursor_start(cursor)
        size = max(1, int(limit))
        with self._lock:
            rows: list[dict[str, object]] = []
            last = start
            for event in self._events:
                if event.seq <= start:
                    continue
                if len(rows) >= size:
                    break
                row = event.as_dict()
                # Contrato v1: cada entrada lleva su propio cursor (deduplicación por entrada).
                row["cursor"] = f"{self._boot}:{event.seq}"
                rows.append(row)
                last = event.seq
            if not rows and self._events:
                # Nada nuevo: el cursor sigue siendo al menos el de la última
                # entrada que ya se publicó (monotónico aunque el anillo poda).
                last = max(start, self._events[-1].seq)
            return rows, f"{self._boot}:{last}"

    def counts(self) -> dict[str, int]:
        """Recuento por categoría sobre todo el anillo (no sobre lo filtrado)."""
        with self._lock:
            result = {category: 0 for category in CATEGORIES}
            for event in self._events:
                result[event.category] = result.get(event.category, 0) + 1
        return result

    def snapshot(
        self,
        *,
        since: float | None = None,
        limit: int = 200,
        category: str | None = None,
    ) -> dict[str, object]:
        """JSON de `GET /api/server-events`: más nuevos primero, filtrado."""
        try:
            size = max(0, int(limit))
        except (TypeError, ValueError):
            size = 200
        counts = self.counts()
        with self._lock:
            selected = list(self._events)
            if category is not None:
                selected = [event for event in selected if event.category == category]
            if since is not None:
                selected = [event for event in selected if event.t >= float(since)]
            newest_first = selected[::-1][:size]
            rows: Sequence[dict[str, object]] = [event.as_dict() for event in newest_first]
        return {"events": list(rows), "categories": counts}
