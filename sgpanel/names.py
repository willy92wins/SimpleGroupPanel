"""Nombre visible de una persona a partir de su Steam64 (SPEC-V3 §3, BRIEF H1).

Regla del dueño: en todas las respuestas que identifican a una persona por
Steam64, ``name`` es **el nombre de DayZ** y, si no hay, **el de Steam**; si no
hay ninguno, ``""``. Nunca se inventa nada.

De dónde sale cada uno:

- **DayZ**: ``sgpanel/app.py`` ya los conoce (miembro de grupo primero; si no,
  el último nombre del ADM). ``Panel.dayz_names()`` los expone como
  ``steam64 -> nombre`` con una caché corta; aquí solo se consumen.
- **Steam**: no hay clave de API de Steam (la spec lo dice: «Sin clave de API de
  Steam»). El perfil público ``?xml=1`` trae ``<steamID>`` y eso es lo que lee
  ``fetch_steam_name``. Se pide **en segundo plano** (``SteamNameRefresher`): un
  login y una lectura de ``/api/users`` nunca esperan a Steam.

Todo lo que toca red o reloj se inyecta (``http_get``, ``now``), así que los
tests recorren esto sin red y sin esperas. ``fetch_steam_name`` **nunca lanza**:
cualquier fallo es ``None`` y el panel sigue funcionando sin nombre.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Iterable, Sequence

from . import users

#: Mismo patrón que `[auth] owner_steam64` (SPEC-V3 §2): el Steam64 se valida
#: **antes** de montar la URL del perfil.
STEAM64_PATTERN = re.compile(r"^7656119[0-9]{10}$")

#: Perfil público en XML: ``<steamID>`` (CDATA) es el nombre visible.
PROFILE_URL = "https://steamcommunity.com/profiles/{steam64}/?xml=1"

#: Tope de la respuesta (§11 aplica el mismo orden de magnitud al cuerpo): un
#: perfil real ronda los 10-20 KB; más de esto no es la respuesta que buscamos.
MAX_RESPONSE_BYTES = 256 * 1024

#: El nombre se recorta y no pasa de aquí (cabe en cualquier columna/vista).
MAX_NAME_CHARS = 64

#: Plazo de la lectura del perfil (BRIEF H1: ``timeout=5.0``).
DEFAULT_TIMEOUT = 5.0

#: No se repite el intento de un usuario sin nombre antes de 24 h (BRIEF H1 §3).
ATTEMPT_INTERVAL_SECONDS = 24 * 3600.0

USER_AGENT = "sgpanel/1.0 (+names)"

#: GET inyectable: ``http_get(url, timeout=...) -> bytes`` (también vale ``str``).
HttpGet = Callable[..., object]

# Caracteres de control (incluye tabulador y saltos) fuera del nombre: un ADM o
# un CDATA pueden traerlos y no deben acabar en una respuesta JSON ni en la BD.
_CONTROL_CHARS = {code: None for code in range(0x20)}
_CONTROL_CHARS[0x7F] = None
_CONTROL_CHARS.update({code: None for code in range(0x80, 0xA0)})


def is_steam64(value: object) -> bool:
    """¿Es un Steam64 con la forma que usa el panel (``^7656119[0-9]{10}$``)?"""
    return isinstance(value, str) and STEAM64_PATTERN.match(value) is not None


def clean_name(value: object) -> str:
    """Nombre listo para mostrarse: sin controles, espacios normalizados y ≤ 64 caracteres."""
    if not value:
        return ""
    text = str(value).translate(_CONTROL_CHARS)
    text = " ".join(text.split())
    if len(text) > MAX_NAME_CHARS:
        text = text[:MAX_NAME_CHARS].rstrip()
    return text


def profile_url(steam64: str) -> str:
    """URL del perfil XML. Solo se llama con un Steam64 ya validado."""
    return PROFILE_URL.format(steam64=steam64)


def http_get(url: str, timeout: float = DEFAULT_TIMEOUT) -> bytes:
    """GET real con TLS verificado (``urllib`` por defecto) y tope de tamaño."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - URL fija
        return response.read(MAX_RESPONSE_BYTES + 1)


def _steam_id_element(body: bytes) -> str | None:
    """Texto de ``<steamID>`` del XML del perfil, o ``None`` si no está."""
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError):
        return None
    for element in root.iter():
        # Tolerante a namespaces: compara el nombre local de la etiqueta.
        if isinstance(element.tag, str) and element.tag.rsplit("}", 1)[-1] == "steamID":
            return element.text
    return None


def fetch_steam_name(
    steam64: str,
    *,
    http_get: HttpGet,
    timeout: float = DEFAULT_TIMEOUT,
) -> str | None:
    """Nombre de Steam del perfil público, o ``None``. **Nunca lanza.**

    ``None`` en todos los casos que no dan un nombre utilizable: Steam64
    inválido (sin llegar a llamar a ``http_get``), respuesta de más de 256 KB,
    XML roto, ``<steamID>`` ausente o vacío, error de red y plazo agotado.
    """
    if not is_steam64(steam64):
        return None
    try:
        body = http_get(profile_url(steam64), timeout=timeout)
    except Exception:  # noqa: BLE001 - red, TLS, plazo: todo es «sin nombre»
        return None
    if body is None:
        return None
    if isinstance(body, str):
        body = body.encode("utf-8", "replace")
    if not isinstance(body, (bytes, bytearray)):
        return None
    if len(body) > MAX_RESPONSE_BYTES:
        return None
    return clean_name(_steam_id_element(bytes(body))) or None


def resolve(dayz_name: object = "", steam_name: object = "") -> dict[str, str]:
    """Los tres campos de identidad: ``name`` (DayZ, si no Steam) y las dos fuentes.

    Es el único sitio donde se decide la prioridad del BRIEF H1, para que
    ``/api/users``, ``/api/me``, ``/api/sessions`` y ``/api/state`` no puedan
    discrepar.
    """
    dayz = clean_name(dayz_name)
    steam = clean_name(steam_name)
    return {"name": dayz or steam, "dayz_name": dayz, "steam_name": steam}


def due_for_attempt(
    steam_name: object,
    attempted_at: float | None,
    now: float,
    *,
    interval: float = ATTEMPT_INTERVAL_SECONDS,
) -> bool:
    """¿Toca preguntar a Steam por este usuario?

    Solo a quien **no tiene** nombre de Steam y cuyo último intento (si hubo)
    queda a más de 24 h.
    """
    if clean_name(steam_name):
        return False
    if attempted_at is None:
        return True
    try:
        return float(now) - float(attempted_at) > interval
    except (TypeError, ValueError):
        return True


def due_records(
    records: Iterable[dict],
    attempts: dict[str, float],
    now: float,
    *,
    interval: float = ATTEMPT_INTERVAL_SECONDS,
) -> list[str]:
    """Steam64 de las fichas de ``users.list_users`` que toca reintentar."""
    out: list[str] = []
    for record in records:
        steam64 = str(record.get("steam64") or "")
        if not is_steam64(steam64):
            continue
        if due_for_attempt(record.get("name"), attempts.get(steam64), now, interval=interval):
            out.append(steam64)
    return out


def http_getter(state: object) -> HttpGet:
    """GET inyectable de los tests (``app.state.steam_get``) o el real."""
    injected = getattr(state, "steam_get", None)
    return injected if callable(injected) else http_get


class SteamNameRefresher:
    """Pide a Steam los nombres en segundo plano, **como mucho un lote a la vez**.

    El lote corre en un hilo propio: ni el login ni ``/api/users`` esperan a
    Steam, y un fallo del GET (que ``fetch_steam_name`` ya convierte en ``None``)
    no puede tumbar la respuesta. Mientras un lote está en curso, las peticiones
    nuevas no encolan otro: se reintenta en la siguiente lectura.

    Inyecciones de test: ``app.state.steam_get`` (la función GET) y
    ``app.state.name_spawn`` (ejecuta el trabajo en el hilo del test, para que el
    resultado sea determinista sin esperas). El reloj lo pasa siempre el
    llamador (``now``).
    """

    def __init__(self, db: Path, *, state: object = None, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._db = Path(db)
        self._state = state
        self._timeout = float(timeout)
        self._lock = threading.Lock()
        self._busy = False
        self._threads: list[threading.Thread] = []

    @property
    def busy(self) -> bool:
        """¿Hay un lote en curso?"""
        with self._lock:
            return self._busy

    def refresh(self, steam64s: Sequence[str], now: float) -> list[str]:
        """Lanza (sin esperar) un intento por cada Steam64. Devuelve los lanzados."""
        wanted = [steam for steam in dict.fromkeys(steam64s) if is_steam64(steam)]
        if not wanted:
            return []
        with self._lock:
            if self._busy:
                return []
            self._busy = True
        try:
            self._spawn(lambda: self._run(wanted, float(now)))
        except Exception:  # noqa: BLE001 - no poder lanzar el hilo no rompe la petición
            with self._lock:
                self._busy = False
            return []
        return wanted

    def wait(self, timeout: float | None = None) -> None:
        """Espera a los hilos lanzados (solo tests y cierre limpio)."""
        for thread in list(self._threads):
            thread.join(timeout)

    # -- interno ----------------------------------------------------------

    def _fetch(self, steam64: str) -> str | None:
        return fetch_steam_name(
            steam64, http_get=http_getter(self._state), timeout=self._timeout
        )

    def _spawn(self, job: Callable[[], None]) -> None:
        injected = getattr(self._state, "name_spawn", None)
        if callable(injected):
            injected(job)  # tests: en línea, sin hilo
            return
        thread = threading.Thread(target=job, name="sgpanel-steam-name", daemon=True)
        with self._lock:
            self._threads = [item for item in self._threads if item.is_alive()]
            self._threads.append(thread)
        thread.start()

    def _run(self, steam64s: Sequence[str], now: float) -> None:
        try:
            for steam64 in steam64s:
                try:
                    name = self._fetch(steam64)
                    users.record_name_attempt(self._db, steam64, name or "", now)
                except Exception:  # noqa: BLE001 - un fallo en uno no para el lote
                    continue
        finally:
            with self._lock:
                self._busy = False


#: Serializa la creación perezosa del refresher en `app.state`.
_REFRESHER_LOCK = threading.Lock()


def refresher_for(state: object, db: Path) -> SteamNameRefresher:
    """El refresher del proceso (``app.state.name_refresher``), creado a la primera.

    Vive en el estado de la app y no en cada petición: el «uno a la vez» es por
    proceso. Los tests lo pueden sustituir antes de la primera lectura.
    """
    existing = getattr(state, "name_refresher", None)
    if isinstance(existing, SteamNameRefresher):
        return existing
    with _REFRESHER_LOCK:
        existing = getattr(state, "name_refresher", None)
        if isinstance(existing, SteamNameRefresher):
            return existing
        created = SteamNameRefresher(db, state=state)
        try:
            state.name_refresher = created
        except AttributeError:  # estado de solo lectura (falso de test): sirve igual
            pass
        return created


def dayz_names_of(state: object) -> dict[str, str]:
    """``steam64 -> nombre DayZ`` del panel (`app.state.panel`); ``{}`` si no hay panel.

    Las rutas no leen ``groups.json`` ni el ADM: eso lo hace una sola vez
    ``Panel.dayz_names()`` (``sgpanel/app.py``).
    """
    panel = getattr(state, "panel", None)
    reader = getattr(panel, "dayz_names", None)
    if not callable(reader):
        return {}
    names = reader()
    return names if isinstance(names, dict) else {}


def steam_names_of(db: Path) -> dict[str, str]:
    """``steam64 -> nombre de Steam`` guardado por el login (``users.name``)."""
    try:
        records = users.list_users(db)
    except sqlite3.OperationalError:  # modo password: la tabla `users` no existe
        return {}
    return {str(record["steam64"]): str(record["name"] or "") for record in records}


__all__ = [
    "ATTEMPT_INTERVAL_SECONDS",
    "DEFAULT_TIMEOUT",
    "MAX_NAME_CHARS",
    "MAX_RESPONSE_BYTES",
    "PROFILE_URL",
    "STEAM64_PATTERN",
    "SteamNameRefresher",
    "clean_name",
    "dayz_names_of",
    "due_for_attempt",
    "due_records",
    "fetch_steam_name",
    "http_get",
    "http_getter",
    "is_steam64",
    "profile_url",
    "refresher_for",
    "resolve",
    "steam_names_of",
]
