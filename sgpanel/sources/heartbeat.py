"""Latido de StorageLogger (`$profile:StorageLogger/status.json`, SPEC-F2).

El mod reescribe el fichero cada `interval_s` segundos. El panel solo lee:

- `online`: `state == "running"` y el latido no es más viejo que `3 × interval_s`;
- `stopped`: `state == "stopping"` (parada ordenada);
- `stale`: `running` pero viejo (posible caída o cuelgue);
- `unknown`: no hay fichero (mod sin instalar) o no se pudo leer.

La escritura del mod no es atómica, así que el JSON puede llegar a medias. En
ese caso se conserva la última lectura buena y el error se deja visible; el
siguiente sondeo vuelve a intentarlo. Ninguna función de este módulo lanza
excepciones hacia la ruta: la salud del panel no puede romperse por un fichero
del mod.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

#: `[StorageLogger] INTERVAL_S` por defecto; solo se usa si el fichero no lo trae.
DEFAULT_INTERVAL_S = 10
#: Un latido es viejo si supera este múltiplo de `interval_s` (spec F2).
STALE_FACTOR = 3
#: Arranque: el 2.º latido puede tardar más que el intervalo (27 s con 10 s, run 316b3341).
#: Mientras el servidor lleve menos de BOOT_UPTIME_S encendido, se espera hasta BOOT_GRACE_S.
BOOT_UPTIME_S = 120
BOOT_GRACE_S = 90

#: Última lectura buena por ruta, para no declarar caída por un JSON a medias.
_last_good: dict[str, "HeartbeatState"] = {}
_cache_lock = threading.Lock()


@dataclass
class HeartbeatState:
    #: online | stopped | stale | unknown
    status: str
    state: str = ""
    seq: int | None = None
    ts_utc: str = ""
    age_s: float | None = None
    uptime_s: int | None = None
    fps_avg: float | None = None
    fps_min: float | None = None
    #: «En línea»: sale de `identities`, no de `players` (spec F2).
    players: int | None = None
    identities: int | None = None
    world: str = ""
    interval_s: int = DEFAULT_INTERVAL_S
    source: str = ""
    error: str = ""

    @property
    def online(self) -> bool:
        return self.status == "online"

    def to_json(self) -> dict[str, Any]:
        """Forma que viaja en `health.server` de `/api/state`."""
        return {
            "status": self.status,
            "state": self.state,
            "seq": self.seq,
            "ts_utc": self.ts_utc,
            "age_s": round(self.age_s, 1) if self.age_s is not None else None,
            "uptime_s": self.uptime_s,
            "fps_avg": self.fps_avg,
            "fps_min": self.fps_min,
            "players": self.players,
            "identities": self.identities,
            "world": self.world,
            "interval_s": self.interval_s,
            "error": self.error,
        }


def status_path(profile_dir: str | Path | None) -> Path | None:
    """`$profile:StorageLogger/status.json`; None si no hay perfil configurado."""
    if profile_dir is None or str(profile_dir).strip() == "":
        return None
    return Path(profile_dir) / "StorageLogger" / "status.json"


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _fps(value: Any) -> float | None:
    """`fps_*` con -1 (y cualquier negativo) = desconocido → None."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _timestamp(value: Any) -> datetime | None:
    """`YYYY-MM-DDTHH:MM:SSZ` (contrato F2); sin zona se asume UTC."""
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


def _age_seconds(
    ts: datetime | None, mtime: float | None, now: datetime
) -> float | None:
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


def _derive_status(
    state: str, age_s: float | None, interval_s: int, uptime_s: int | None = None
) -> str:
    if state == "stopping":
        return "stopped"
    if state == "running":
        if age_s is None:
            return "unknown"
        limit = STALE_FACTOR * interval_s
        if uptime_s is not None and 0 <= uptime_s < BOOT_UPTIME_S:
            limit = max(limit, BOOT_GRACE_S)
        return "online" if age_s <= limit else "stale"
    return "unknown"


def _build_state(
    doc: Any, mtime: float | None, now: datetime, source: Path
) -> HeartbeatState:
    if not isinstance(doc, dict):
        raise ValueError("la raíz no es un objeto JSON")
    schema = _int(doc.get("schema"))
    if schema != 1:
        raise ValueError(f"schema no soportado: {doc.get('schema')!r}")
    raw_state = doc.get("state")
    if not isinstance(raw_state, str) or raw_state.strip().lower() not in (
        "running",
        "stopping",
    ):
        raise ValueError(f"state desconocido: {raw_state!r}")
    state = raw_state.strip().lower()

    interval = _int(doc.get("interval_s"))
    if interval is None or interval <= 0:
        interval = DEFAULT_INTERVAL_S

    ts_text = doc.get("ts_utc")
    ts_text = ts_text if isinstance(ts_text, str) else ""
    age_s = _age_seconds(_timestamp(ts_text), mtime, now)
    status = _derive_status(state, age_s, interval, _int(doc.get("uptime_s")))

    identities = _int(doc.get("identities"))
    players_raw = _int(doc.get("players"))
    # «En línea» sale de `identities` (contrato de StorageLogger).
    players = identities if identities is not None and identities >= 0 else players_raw

    world = doc.get("world")
    return HeartbeatState(
        status=status,
        state=state,
        seq=_int(doc.get("seq")),
        ts_utc=ts_text,
        age_s=age_s,
        uptime_s=_int(doc.get("uptime_s")),
        # En `stopping` el FPS incluye el cierre del servidor: no es representativo.
        fps_avg=None if state == "stopping" else _fps(doc.get("fps_avg")),
        fps_min=None if state == "stopping" else _fps(doc.get("fps_min")),
        players=players,
        identities=identities,
        world=world if isinstance(world, str) else "",
        interval_s=interval,
        source=str(source),
    )


def read_heartbeat(
    profile_dir: str | Path | None, *, now: datetime | None = None
) -> HeartbeatState:
    """Lee el latido y deriva el estado. Nunca lanza excepción."""
    path = status_path(profile_dir)
    if path is None:
        return HeartbeatState(status="unknown", error="dayz.profile_dir no configurado")
    now = now or datetime.now(timezone.utc)
    key = str(path)

    try:
        stat = path.stat()
        raw = path.read_bytes()
    except FileNotFoundError:
        with _cache_lock:
            _last_good.pop(key, None)
        return HeartbeatState(
            status="unknown", source=key, error=f"no existe {path} (¿mod sin instalar?)"
        )
    except OSError as exc:
        return _fallback(key, f"no se puede leer {path}: {exc}")

    try:
        doc = json.loads(raw.decode("utf-8-sig"))
        heartbeat = _build_state(doc, stat.st_mtime, now, path)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        # A medio escribir: se conserva la lectura anterior y se reintenta en el
        # siguiente sondeo (spec F2). Sin lectura anterior, sigue siendo unknown.
        return _fallback(key, f"status.json ilegible ({exc})")

    with _cache_lock:
        _last_good[key] = heartbeat
    return heartbeat


def _fallback(key: str, error: str) -> HeartbeatState:
    with _cache_lock:
        previous = _last_good.get(key)
    if previous is None:
        return HeartbeatState(status="unknown", source=key, error=error)
    # La lectura anterior, tal cual, con el error visible: un JSON a medias no
    # convierte un servidor vivo en caído.
    return replace(previous, error=error)
