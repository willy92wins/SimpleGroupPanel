"""Jugadores e identidades de StorageLogger (schema 1 del contrato del mod).

Dos ficheros en `$profile:StorageLogger/`, escritos solo por el mod:

- `players.json`: los conectados **ahora** (Steam64, UID, nombre, vivo, posición
  y hora de conexión). Se reescribe en cada latido.
- `identities.json`: quién es quién, persistente (UID ↔ Steam64 ↔ nombre). Se
  escribe de forma atómica (`identities.json.tmp` + renombrado), así que no se
  lee a medias; aun así se trata como cualquier fichero del mod: nunca lanza.

`players.json` **no** es atómico: puede leerse a medias. El contrato pide
reintentar una vez tras `RETRY_DELAY_S` y, si sigue ilegible, conservar la última
lectura buena (el siguiente sondeo vuelve a intentarlo). La frescura sale de
`ts_utc` (o del mtime si no vale): más de `STALE_FACTOR × interval_s` es viejo y
entonces se ignora (el panel vuelve a RCon).

Ninguna función de este módulo lanza excepciones hacia la ruta: la salud del
panel no puede romperse por un fichero del mod.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

#: `[StorageLogger] INTERVAL_S` por defecto; el llamador pasa el del latido.
DEFAULT_INTERVAL_S = 10
#: Un `players.json` es viejo si supera este múltiplo de `interval_s` (contrato).
STALE_FACTOR = 3
#: Un `players.json` a medias se reintenta una vez tras esto (contrato).
RETRY_DELAY_S = 1.0
#: Solo se reintenta si el fichero se acaba de escribir: esperar 1 s por un JSON
#: roto de hace horas solo retrasaría cada sondeo sin arreglar nada.
RETRY_FRESH_S = 5.0

#: Última lectura buena por ruta, para no declarar «sin fichero» por un JSON a medias.
_last_players: dict[str, "SlPlayersState"] = {}
_last_identities: dict[str, list["SlIdentity"]] = {}
_cache_lock = threading.Lock()


@dataclass(frozen=True)
class SlPlayer:
    """Un conectado de `players.json`."""

    steam64: str = ""
    uid: str = ""
    name: str = ""
    alive: bool | None = None
    #: `[x, altura, z]` como en el ADM; `None` si aún no tiene cuerpo.
    pos: tuple[float, float, float] | None = None
    connected_utc: str = ""

    @property
    def position_xz(self) -> tuple[float, float] | None:
        """`(x, z)` para el mapa (la altura es el segundo valor, como en el ADM)."""
        if self.pos is None:
            return None
        return (self.pos[0], self.pos[2])


@dataclass(frozen=True)
class SlIdentity:
    """Una entrada de `identities.json`."""

    uid: str = ""
    steam64: str = ""
    name: str = ""
    first_utc: str = ""
    last_utc: str = ""


@dataclass
class SlPlayersState:
    """Lo que se pudo leer de los dos ficheros, con su salud.

    `status` es `ok` (conectados frescos), `stale` (viejos: se ignoran),
    `missing` (mod viejo, no hay `players.json`) o `error` (ilegible y sin
    lectura anterior). Las identidades son históricas: no caducan.
    """

    #: ok | stale | missing | error
    status: str = "missing"
    players: list[SlPlayer] = field(default_factory=list)
    identities: list[SlIdentity] = field(default_factory=list)
    ts_utc: str = ""
    age_s: float | None = None
    interval_s: int = DEFAULT_INTERVAL_S
    source: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        """¿Los conectados son frescos y se pueden usar como fuente principal?"""
        return self.status == "ok"

    def steam_by_uid(self) -> dict[str, str]:
        """`uid -> steam64` de las identidades (y de los conectados, por si acaso)."""
        out: dict[str, str] = {}
        for item in self.identities:
            if item.uid and item.steam64:
                out.setdefault(item.uid, item.steam64)
        for player in self.players:
            if player.uid and player.steam64:
                out.setdefault(player.uid, player.steam64)
        return out

    def name_by_uid(self) -> dict[str, str]:
        """`uid -> nombre` persistente de `identities.json`."""
        out: dict[str, str] = {}
        for item in self.identities:
            if item.uid and item.name:
                out.setdefault(item.uid, item.name)
        return out

    def uid_by_steam(self) -> dict[str, str]:
        """`steam64 -> uid` de las identidades."""
        return {
            item.steam64: item.uid for item in self.identities if item.steam64 and item.uid
        }

    def connected_steam64(self) -> set[str]:
        return {player.steam64 for player in self.players if player.steam64}

    def connected_uids(self) -> set[str]:
        return {player.uid for player in self.players if player.uid}

    def to_health(self) -> dict[str, Any]:
        """Entrada `health.slplayers` de `/api/state` (de dónde salen los datos).

        La forma es la del contrato: `status`, número de conectados y número de
        identidades. El texto del error queda en `self.error` para diagnóstico.
        """
        return {
            "status": self.status,
            "players": len(self.players),
            "identities": len(self.identities),
        }


def players_path(profile_dir: str | Path | None) -> Path | None:
    """`$profile:StorageLogger/players.json`; None si no hay perfil configurado."""
    if profile_dir is None or str(profile_dir).strip() == "":
        return None
    return Path(profile_dir) / "StorageLogger" / "players.json"


def identities_path(profile_dir: str | Path | None) -> Path | None:
    """`$profile:StorageLogger/identities.json`; None si no hay perfil configurado."""
    if profile_dir is None or str(profile_dir).strip() == "":
        return None
    return Path(profile_dir) / "StorageLogger" / "identities.json"


# -- parseo -----------------------------------------------------------------


def _text(value: Any) -> str:
    """Texto limpio de un campo del mod (nunca lanza)."""
    if not isinstance(value, str):
        return ""
    return value.strip()


def _bool_or_none(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    return None


def _position(value: Any) -> tuple[float, float, float] | None:
    """`[x, altura, z]` de tres números finitos; cualquier otra cosa es `None`."""
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    out: list[float] = []
    for item in value:
        if isinstance(item, bool):
            return None
        try:
            number = float(item)
        except (TypeError, ValueError):
            return None
        if number != number or number in (float("inf"), float("-inf")):
            return None
        out.append(number)
    return (out[0], out[1], out[2])


def _timestamp(value: Any) -> datetime | None:
    """`YYYY-MM-DDTHH:MM:SSZ` (contrato); sin zona se asume UTC."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _age_seconds(ts: datetime | None, mtime: float | None, now: datetime) -> float | None:
    """Frescura por `ts_utc` y, si no vale, por el mtime del fichero."""
    baselines: list[datetime] = []
    if ts is not None:
        baselines.append(ts)
    if mtime is not None:
        baselines.append(datetime.fromtimestamp(mtime, tz=timezone.utc))
    if not baselines:
        return None
    # El reloj del servidor puede ir unos segundos por delante: nunca edad negativa.
    return max(0.0, (now - baselines[0]).total_seconds())


def _schema(doc: Any, name: str) -> int:
    """`schema` del documento; `ValueError` si no es el 1 del contrato."""
    if not isinstance(doc, dict):
        raise ValueError(f"{name}: la raíz no es un objeto JSON")
    try:
        schema = int(doc.get("schema"))
    except (TypeError, ValueError):
        raise ValueError(f"{name}: schema ilegible ({doc.get('schema')!r})") from None
    if schema != 1:
        raise ValueError(f"{name}: schema no soportado: {doc.get('schema')!r}")
    return schema


def parse_players(doc: Any) -> list[SlPlayer]:
    """Lista de conectados de `players.json` (entradas sin identificar se omiten)."""
    _schema(doc, "players.json")
    raw = doc.get("players")
    if not isinstance(raw, list):
        raise ValueError("players.json: falta la lista `players`")
    out: list[SlPlayer] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        steam64 = _text(item.get("steam64"))
        uid = _text(item.get("uid"))
        if not steam64 and not uid:
            continue
        out.append(
            SlPlayer(
                steam64=steam64,
                uid=uid,
                name=_text(item.get("name")),
                alive=_bool_or_none(item.get("alive")),
                pos=_position(item.get("pos")),
                connected_utc=_text(item.get("connected_utc")),
            )
        )
    return out


def parse_identities(doc: Any) -> list[SlIdentity]:
    """Lista de identidades de `identities.json` (las que no tienen UID se omiten)."""
    _schema(doc, "identities.json")
    raw = doc.get("identities")
    if not isinstance(raw, list):
        raise ValueError("identities.json: falta la lista `identities`")
    out: list[SlIdentity] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        uid = _text(item.get("uid"))
        if not uid:
            continue
        out.append(
            SlIdentity(
                uid=uid,
                steam64=_text(item.get("steam64")),
                name=_text(item.get("name")),
                first_utc=_text(item.get("first_utc")),
                last_utc=_text(item.get("last_utc")),
            )
        )
    return out


# -- lectura ----------------------------------------------------------------


def _read_bytes(path: Path, what: str):
    """`(stat, bytes, error)` de un fichero del mod; sin reintentos."""
    try:
        return path.stat(), path.read_bytes(), ""
    except FileNotFoundError:
        return None, None, f"no existe {path} (¿mod sin instalar?)"
    except OSError as exc:
        return None, None, f"no se puede leer {what} {path}: {exc}"


def _load_json(raw: bytes, what: str):
    try:
        return json.loads(raw.decode("utf-8-sig")), ""
    except (UnicodeDecodeError, RecursionError) as exc:
        return None, f"{what} ilegible ({exc})"
    except ValueError as exc:  # JSONDecodeError
        return None, f"{what} ilegible ({exc})"


def _recently_written(stat: object, fresh_s: float = RETRY_FRESH_S) -> bool:
    """¿El fichero se escribió hace menos de `fresh_s`? (para reintentar a medias)."""
    mtime = getattr(stat, "st_mtime", None)
    if mtime is None:
        return False
    return (time.time() - float(mtime)) <= fresh_s


def _read_players(
    path: Path,
    *,
    now: datetime,
    interval_s: int,
    retry_delay: float,
    sleep: Callable[[float], None],
) -> tuple[str, list[SlPlayer], str, float | None, str]:
    """`(status, players, ts_utc, age_s, error)` de `players.json`.

    A medias (JSON truncado) se reintenta una vez tras `retry_delay`, solo si el
    fichero se acaba de escribir; si sigue roto, el llamador conserva la lectura
    anterior.
    """
    attempts = 2 if retry_delay > 0 else 1
    error = ""
    for attempt in range(attempts):
        stat, raw, error = _read_bytes(path, "players.json")
        if raw is None:
            status = "missing" if error.startswith("no existe") else "error"
            return status, [], "", None, error
        doc, error = _load_json(raw, "players.json")
        if not error:
            try:
                players = parse_players(doc)
            except ValueError as exc:
                error = str(exc)
            else:
                ts_text = doc.get("ts_utc") if isinstance(doc, dict) else ""
                ts_text = ts_text if isinstance(ts_text, str) else ""
                age_s = _age_seconds(_timestamp(ts_text), stat.st_mtime, now)
                status = "ok"
                if age_s is None or age_s > STALE_FACTOR * max(1, interval_s):
                    status = "stale"
                return status, players, ts_text, age_s, ""
        if attempt + 1 < attempts and _recently_written(stat):
            sleep(retry_delay)
        else:
            break
    return "error", [], "", None, error


def _read_identities(
    path: Path,
    *,
    retry_delay: float,
    sleep: Callable[[float], None],
) -> tuple[list[SlIdentity], str]:
    """`(identities, error)` de `identities.json`. Sin fichero no es un error."""
    attempts = 2 if retry_delay > 0 else 1
    error = ""
    for attempt in range(attempts):
        stat, raw, error = _read_bytes(path, "identities.json")
        if raw is None:
            # Mod viejo: no hay identidades persistentes. La ausencia no es un fallo.
            return [], "" if error.startswith("no existe") else error
        doc, error = _load_json(raw, "identities.json")
        if not error:
            try:
                return parse_identities(doc), ""
            except ValueError as exc:
                error = str(exc)
        if attempt + 1 < attempts and _recently_written(stat):
            sleep(retry_delay)
        else:
            break
    return [], error


def read_slplayers(
    profile_dir: str | Path | None,
    *,
    interval_s: int = DEFAULT_INTERVAL_S,
    now: datetime | None = None,
    retry_delay: float = RETRY_DELAY_S,
    sleep: Callable[[float], None] = time.sleep,
) -> SlPlayersState:
    """Lee los dos ficheros del mod y deriva el estado. Nunca lanza excepción."""
    p_path = players_path(profile_dir)
    i_path = identities_path(profile_dir)
    if p_path is None or i_path is None:
        return SlPlayersState(
            status="missing", error="dayz.profile_dir no configurado", interval_s=interval_s
        )
    moment = now or datetime.now(timezone.utc)
    interval = max(1, int(interval_s or DEFAULT_INTERVAL_S))

    p_key, i_key = str(p_path), str(i_path)
    status, players, ts_text, age_s, p_error = _read_players(
        p_path, now=moment, interval_s=interval, retry_delay=retry_delay, sleep=sleep
    )
    identities, i_error = _read_identities(i_path, retry_delay=retry_delay, sleep=sleep)

    # Lecturas buenas por fichero: un JSON a medias no borra lo que ya se sabía.
    with _cache_lock:
        previous = _last_players.get(p_key)
        previous_identities = _last_identities.get(i_key)
    if status == "error" and previous is not None:
        # Se conserva la lectura anterior con el error visible (spec F2); si de
        # verdad está roto, la edad acaba marcándola `stale` y se ignora.
        players = previous.players
        ts_text = previous.ts_utc
        age_s = previous.age_s
        status = previous.status
    if i_error and previous_identities is not None:
        identities = previous_identities

    errors = [text for text in (p_error, i_error) if text]
    state = SlPlayersState(
        status=status,
        players=players,
        identities=identities,
        ts_utc=ts_text,
        age_s=age_s,
        interval_s=interval,
        source=p_key,
        error="; ".join(errors),
    )
    with _cache_lock:
        if status in ("ok", "stale"):
            _last_players[p_key] = state
        if not i_error:
            _last_identities[i_key] = identities
    return state


def _reset_cache() -> None:
    """Vacía la caché de lecturas buenas (solo tests)."""
    with _cache_lock:
        _last_players.clear()
        _last_identities.clear()


__all__ = [
    "DEFAULT_INTERVAL_S",
    "RETRY_DELAY_S",
    "STALE_FACTOR",
    "SlIdentity",
    "SlPlayer",
    "SlPlayersState",
    "identities_path",
    "parse_identities",
    "parse_players",
    "players_path",
    "read_slplayers",
]
