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
tests recorren esto sin red y sin esperas. ``fetch_steam_profile`` **nunca
lanza**: cualquier fallo es ``None`` y el panel sigue funcionando sin nombre.

La **foto** (BRIEF H3) sale de la misma respuesta: ``<avatarMedium>`` del XML
del perfil. Una sola petición da nombre y foto (``fetch_steam_profile``); la
URL solo se acepta si es ``https`` en ``*.steamstatic.com`` (``urlsplit``, no
un ``startswith`` sobre el texto), sin credenciales ni puerto raro y de como
mucho 512 caracteres (``clean_avatar_url``), y se guarda en
``users.avatar_url`` junto al nombre.

Un intento que **falla** (red, 429, XML sin nombre) se reintenta a la hora; uno
que **acierta**, dentro de 24 h (y así se refresca también la foto). El
resultado del último intento vive en ``steam_name_attempts.ok``.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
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

#: La URL de la foto que se acepta no pasa de aquí (una URL real ronda los 90).
MAX_AVATAR_CHARS = 512

#: Etiqueta del XML del perfil con la foto cuadrada de 64 px (BRIEF H3): la
#: bastante grande para una lista o una ficha y la bastante pequeña para que no
#: pese. `avatarIcon` (32 px) se ve pixelada y `avatarFull` (184 px) pesa de más
#: para una lista.
AVATAR_TAG = "avatarMedium"

#: Hosts de la foto: `https` y el host **acaba** en `.steamstatic.com`
#: (`avatars.akamai.steamstatic.com`, `avatars.fastly.steamstatic.com`, ...).
AVATAR_HOST_SUFFIX = ".steamstatic.com"

#: Plazo de la lectura del perfil (BRIEF H1: ``timeout=5.0``).
DEFAULT_TIMEOUT = 5.0

#: No se repite el intento de un usuario después de un **éxito** antes de 24 h
#: (BRIEF H3 §2): así se refresca también la foto una vez al día.
ATTEMPT_INTERVAL_SECONDS = 24 * 3600.0

#: Tras un **fallo** (red, 429, XML sin nombre) el siguiente intento toca a la
#: hora, no a las 24 h (BRIEF H3 §2).
FAILED_ATTEMPT_INTERVAL_SECONDS = 3600.0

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


@dataclass(frozen=True)
class SteamProfile:
    """Lo que el XML del perfil da de una persona: nombre y foto (BRIEF H3).

    ``name`` es el ``<steamID>`` ya limpio (nunca vacío: sin nombre no hay
    perfil) y ``avatar_url`` la ``<avatarMedium>`` ya validada (``""`` si no
    hay o no pasa ``clean_avatar_url``).
    """

    name: str
    avatar_url: str = ""


def _profile_elements(body: bytes, *tags: str) -> dict[str, str | None]:
    """Texto de cada ``tag`` en el XML del perfil; ``None`` si el XML no se lee.

    Una sola pasada por el árbol para todas las etiquetas que se pidan: el
    nombre y la foto salen de la **misma** respuesta (BRIEF H3 §1), sin una
    segunda petición a Steam. Tolerante a namespaces: compara el nombre local.
    """
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError):
        return {tag: None for tag in tags}
    found: dict[str, str | None] = {tag: None for tag in tags}
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        local = element.tag.rsplit("}", 1)[-1]
        if local in found and found[local] is None:
            found[local] = element.text
        if all(value is not None for value in found.values()):
            break
    return found


def fetch_steam_profile(
    steam64: str,
    *,
    http_get: HttpGet,
    timeout: float = DEFAULT_TIMEOUT,
) -> SteamProfile | None:
    """Nombre y foto del perfil público, con **una** petición. **Nunca lanza.**

    ``None`` en todos los casos que no dan un nombre utilizable —que es lo que
    el BRIEF H3 §2 cuenta como intento fallido—: Steam64 inválido (sin llegar a
    llamar a ``http_get``), respuesta de más de 256 KB, XML roto, ``<steamID>``
    ausente o vacío, error de red (incluido el 429 de Steam) y plazo agotado.

    Un perfil con nombre pero sin foto (o con una URL que no pasa
    ``clean_avatar_url``) sí es éxito: ``avatar_url`` viene ``""``.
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
    fields = _profile_elements(bytes(body), "steamID", AVATAR_TAG)
    name = clean_name(fields.get("steamID"))
    if not name:
        return None
    return SteamProfile(name=name, avatar_url=clean_avatar_url(fields.get(AVATAR_TAG)))


def fetch_steam_name(
    steam64: str,
    *,
    http_get: HttpGet,
    timeout: float = DEFAULT_TIMEOUT,
) -> str | None:
    """Solo el nombre de Steam del perfil; ``None`` si no hay. **Nunca lanza.**

    Envoltorio de ``fetch_steam_profile`` para quien no necesita la foto; el
    refresco del panel usa el perfil entero.
    """
    profile = fetch_steam_profile(steam64, http_get=http_get, timeout=timeout)
    return None if profile is None else profile.name


def clean_avatar_url(value: object) -> str:
    """URL de la foto lista para guardarse y servirse, o ``""`` (BRIEF H3 §1).

    Solo pasa una URL ``https`` cuyo **host** acabe en ``.steamstatic.com``, sin
    credenciales y sin puerto (o con el 443 implícito) y de como mucho 512
    caracteres. Se mira el resultado de ``urlsplit`` y no el texto: es lo único
    que distingue ``https://avatars.akamai.steamstatic.com/a.jpg`` de
    ``https://steamstatic.com.evil.example/a.jpg`` (que acaba igual en
    ``.jpg``) o de ``https://evil.example/?r=.steamstatic.com``.
    """
    if not value:
        return ""
    text = str(value).strip()
    if not text or len(text) > MAX_AVATAR_CHARS:
        return ""
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:  # URL que urlsplit no sabe ni partir
        return ""
    if parsed.scheme.lower() != "https":
        return ""
    if parsed.username is not None or parsed.password is not None:
        return ""
    try:
        port = parsed.port
    except ValueError:  # puerto no numérico o fuera de rango
        return ""
    if port not in (None, 443):
        return ""
    host = (parsed.hostname or "").lower()
    if not host.endswith(AVATAR_HOST_SUFFIX):
        return ""
    return text


def resolve(dayz_name: object = "", steam_name: object = "", avatar_url: object = "") -> dict[str, str]:
    """Los campos de identidad de una persona: los tres nombres y la foto.

    Es el único sitio donde se decide la prioridad del BRIEF H1, para que
    ``/api/users``, ``/api/me``, ``/api/sessions`` y ``/api/state`` no puedan
    discrepar. ``avatar_url`` va siempre (``""`` si no hay) y se vuelve a
    validar aquí: lo guardado en la base ya pasó ``clean_avatar_url``, pero una
    respuesta nunca puede colar una URL que la CSP no admitiría.
    """
    dayz = clean_name(dayz_name)
    steam = clean_name(steam_name)
    return {
        "name": dayz or steam,
        "dayz_name": dayz,
        "steam_name": steam,
        "avatar_url": clean_avatar_url(avatar_url),
    }


def due_for_attempt(
    attempted_at: float | None,
    now: float,
    *,
    ok: bool = False,
    interval: float = ATTEMPT_INTERVAL_SECONDS,
    failed_interval: float = FAILED_ATTEMPT_INTERVAL_SECONDS,
) -> bool:
    """¿Toca preguntar a Steam por este usuario? (BRIEF H3 §2)

    Sin intento previo, sí. Con uno, cuando ha pasado su plazo: ``interval``
    si acertó (24 h: así se refresca también la foto) y ``failed_interval`` si
    falló (1 h: un 429 o una caída de red no dejan la foto sin nombre un día
    entero). Un ``attempted_at`` que no es número se trata como «sin intento».
    """
    if attempted_at is None:
        return True
    try:
        elapsed = float(now) - float(attempted_at)
    except (TypeError, ValueError):
        return True
    return elapsed > (interval if ok else failed_interval)


def due_records(
    records: Iterable[dict],
    attempts: dict[str, tuple[float, bool]],
    now: float,
    *,
    interval: float = ATTEMPT_INTERVAL_SECONDS,
    failed_interval: float = FAILED_ATTEMPT_INTERVAL_SECONDS,
) -> list[str]:
    """Steam64 de las fichas de ``users.list_users`` que toca intentar.

    ``attempts`` es ``users.name_attempt_states``: ``steam64 -> (hora, ok)``.
    Ya no importa si la ficha tiene nombre: un éxito se refresca cada 24 h para
    que la foto no se quede vieja (BRIEF H3 §2).
    """
    out: list[str] = []
    for record in records:
        steam64 = str(record.get("steam64") or "")
        if not is_steam64(steam64):
            continue
        attempted_at, ok = attempts.get(steam64, (None, False))
        if due_for_attempt(
            attempted_at,
            now,
            ok=ok,
            interval=interval,
            failed_interval=failed_interval,
        ):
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

    def _fetch(self, steam64: str) -> SteamProfile | None:
        return fetch_steam_profile(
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
                    profile = self._fetch(steam64)
                    users.record_name_attempt(
                        self._db,
                        steam64,
                        "" if profile is None else profile.name,
                        now,
                        avatar_url="" if profile is None else profile.avatar_url,
                        ok=profile is not None,
                    )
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


def avatars_of(db: Path) -> dict[str, str]:
    """``steam64 -> foto`` guardada por el refresco (``users.avatar_url``).

    ``""`` en quien no tiene foto o no tiene ficha; en modo `password` la tabla
    `users` no existe y el mapa sale vacío.
    """
    try:
        records = users.list_users(db)
    except sqlite3.OperationalError:
        return {}
    return {
        str(record["steam64"]): clean_avatar_url(record.get("avatar_url"))
        for record in records
    }


__all__ = [
    "ATTEMPT_INTERVAL_SECONDS",
    "AVATAR_HOST_SUFFIX",
    "AVATAR_TAG",
    "DEFAULT_TIMEOUT",
    "FAILED_ATTEMPT_INTERVAL_SECONDS",
    "MAX_AVATAR_CHARS",
    "MAX_NAME_CHARS",
    "MAX_RESPONSE_BYTES",
    "PROFILE_URL",
    "STEAM64_PATTERN",
    "SteamNameRefresher",
    "SteamProfile",
    "avatars_of",
    "clean_avatar_url",
    "clean_name",
    "dayz_names_of",
    "due_for_attempt",
    "due_records",
    "fetch_steam_name",
    "fetch_steam_profile",
    "http_get",
    "http_getter",
    "is_steam64",
    "profile_url",
    "refresher_for",
    "resolve",
    "steam_names_of",
]
