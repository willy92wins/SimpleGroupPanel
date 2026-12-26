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
URL solo se acepta si **entera** encaja con ``AVATAR_URL_RE``: ``https``, host
real bajo ``*.steamstatic.com``, sin credenciales, puerto ni ``\`` y de como
mucho 512 caracteres (``clean_avatar_url``). Se guarda en
``users.avatar_url`` junto al nombre y, desde el BRIEF v2.2, también en
``steam_profiles`` para **cualquier** Steam64 (tenga o no cuenta en el panel):
es lo que da nombre y foto a un jugador que solo aparece en una foto.

El GET va solo a ``https://steamcommunity.com`` y **no sigue redirecciones**
(NEON-R1 P1 #1). Un intento que **falla** (red, XML sin nombre) se reintenta a
la hora; uno que **acierta**, dentro de 24 h (y así se refresca también la
foto). Un ``429`` no es un fallo de la cuenta: corta el lote y abre un
enfriamiento global (``Retry-After`` o 15 min) sin marcar a nadie (NEON-R1 P1
#3). El resultado del último intento vive en ``steam_name_attempts.ok``.

Los **nombres anteriores** (``used_names``) salen de lo que el panel ha ido
apuntando y de la lista que Steam enseña en el perfil, con sus diez últimos
cambios. Esa lista se pide al abrir una ficha y se guarda una hora, en memoria.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import logging
import re
import sqlite3
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

from . import users

#: Mismo patrón que `[auth] owner_steam64` (SPEC-V3 §2): el Steam64 se valida
#: **antes** de montar la URL del perfil. Sin `$`: se usa `fullmatch`, que no
#: acepta el salto de línea final que `$` sí toleraba (NEON-R1 P2).
STEAM64_PATTERN = re.compile(r"7656119[0-9]{10}")

#: Perfil público en XML: ``<steamID>`` (CDATA) es el nombre visible.
PROFILE_URL = "https://steamcommunity.com/profiles/{steam64}/?xml=1"

#: Los diez últimos cambios de nombre, en JSON y con las fechas en inglés.
ALIASES_URL = "https://steamcommunity.com/profiles/{steam64}/ajaxaliases/?l=english"

#: Con esta cookie Steam da esas horas en UTC. Sin ella, en la suya: la del Pacífico, con cambio de verano.
UTC_COOKIE = "timezoneOffset=0,0"

#: «27 Dec, 2013 @ 5:38am». Las de este año llegan sin año: «1 Dec @ 4:50pm».
ALIAS_TIME = re.compile(r"([0-9]{1,2}) ([A-Z][a-z]{2})(?:, ([0-9]{4}))? @ ([0-9]{1,2}):([0-9]{2})(am|pm)")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

#: Lo leído vale una hora: abrir la misma ficha varias veces no pregunta otra vez.
ALIASES_SECONDS = 3600.0

#: Sitios donde alguien tiene nombre, en el orden en que se enseñan.
NAME_SOURCES = ("dayz", "steam", "cftools")

#: Único host al que se pide un perfil (NEON-R1 P1 #1).
STEAMCOMMUNITY_HOST = "steamcommunity.com"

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

#: La URL entera tiene que encajar (NEON-R1 P1 #2): `https`, etiquetas de host
#: no vacías y un subdominio real antes de `.steamstatic.com`, sin credenciales,
#: sin puerto, sin `\`, sin espacios ni controles y sin `" ' < >`. Se valida la
#: cadena completa y no lo que `urlsplit` cree que es el host: para WHATWG
#: (`https:`) la barra invertida es separador de ruta y `\\evil` acaba fuera.
AVATAR_URL_RE = re.compile(
    r"https://[a-z0-9-]+(?:\.[a-z0-9-]+)*\.steamstatic\.com/[^\s\\\"'<>\x00-\x1f\x7f]+",
    re.IGNORECASE,
)

#: Plazo de la lectura del perfil (BRIEF H1: ``timeout=5.0``).
DEFAULT_TIMEOUT = 5.0

#: No se repite el intento de un usuario después de un **éxito** antes de 24 h
#: (BRIEF H3 §2): así se refresca también la foto una vez al día.
ATTEMPT_INTERVAL_SECONDS = 24 * 3600.0

#: Tras un **fallo** (red, 429, XML sin nombre) el siguiente intento toca a la
#: hora, no a las 24 h (BRIEF H3 §2).
FAILED_ATTEMPT_INTERVAL_SECONDS = 3600.0

#: Enfriamiento global tras un 429 si Steam no manda `Retry-After` utilizable
#: (NEON-R1 P1 #3): 15 min sin ninguna petición a Steam, tampoco desde el login.
RATE_LIMIT_COOLDOWN_SECONDS = 15 * 60.0

#: Un `Retry-After` de más de 6 h no es «razonable»: se usa el de 15 min.
MAX_RETRY_AFTER_SECONDS = 6 * 3600.0

#: Tope de perfiles pedidos por lote (BRIEF v2.2 §2): una foto con mucha gente
#: no dispara decenas de peticiones seguidas a Steam y come un 429. Lo que no
#: entra se queda en el siguiente lote (los intentos ya hechos lo descartan).
BATCH_LIMIT = 20

USER_AGENT = "sgpanel/1.0 (+names)"

#: GET inyectable: ``http_get(url, timeout=...) -> bytes`` (también vale ``str``).
HttpGet = Callable[..., object]

# Caracteres de control (incluye tabulador y saltos) fuera del nombre: un ADM o
# un CDATA pueden traerlos y no deben acabar en una respuesta JSON ni en la BD.
_CONTROL_CHARS = {code: None for code in range(0x20)}
_CONTROL_CHARS[0x7F] = None
_CONTROL_CHARS.update({code: None for code in range(0x80, 0xA0)})


def is_steam64(value: object) -> bool:
    """¿Es un Steam64 con la forma que usa el panel (``7656119`` + 10 dígitos)?

    ``fullmatch`` y no ``match`` con ``$``: un salto de línea final no cuela
    (NEON-R1 P2).
    """
    return isinstance(value, str) and STEAM64_PATTERN.fullmatch(value) is not None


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


class SteamRateLimited(Exception):
    """Steam contestó 429: no se sigue el lote y se abre un enfriamiento global.

    ``retry_after`` son los segundos que pidió Steam en ``Retry-After`` (solo
    si eran razonables) o ``None`` para usar ``RATE_LIMIT_COOLDOWN_SECONDS``.
    """

    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__(f"Steam rate limited (Retry-After={retry_after})")
        self.retry_after = retry_after


def _retry_after_seconds(error: urllib.error.HTTPError) -> float | None:
    """``Retry-After`` de un 429 en segundos, solo si es razonable; si no, ``None``."""
    headers = getattr(error, "headers", None)
    raw = headers.get("Retry-After") if headers is not None else None
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):  # también HTTP-date: no se interpreta
        return None
    if not 0 < value <= MAX_RETRY_AFTER_SECONDS:
        return None
    return value


def _validate_profile_url(url: str) -> None:
    """Solo ``https`` a ``steamcommunity.com`` (sin credenciales ni puerto raro).

    La URL la monta ``profile_url`` con un Steam64 ya validado; esto es la
    defensa para cualquier otro llamador (NEON-R1 P1 #1).
    """
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise ValueError(f"URL de Steam inválida: {url!r}") from exc
    if parsed.scheme.lower() != "https":
        raise ValueError(f"URL de Steam sin https: {url!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"URL de Steam con credenciales: {url!r}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"URL de Steam con puerto inválido: {url!r}") from exc
    if port not in (None, 443):
        raise ValueError(f"URL de Steam con puerto no estándar: {url!r}")
    if (parsed.hostname or "").lower() != STEAMCOMMUNITY_HOST:
        raise ValueError(f"URL de Steam con host ajeno: {url!r}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Nunca sigue un 3xx (mismo criterio que ``steam_openid._NoRedirect``).

    Al devolver ``None`` de ``redirect_request``, ``urllib`` no sigue la
    redirección y lanza ``HTTPError`` con el código 3xx, que
    ``fetch_steam_profile`` cuenta como intento fallido (NEON-R1 P1 #1).
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_opener() -> urllib.request.OpenerDirector:
    """Opener con TLS verificado (contexto por defecto) y sin redirecciones."""
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _NoRedirect(),
    )


def http_get(url: str, timeout: float = DEFAULT_TIMEOUT, *, cookie: str = "") -> bytes:
    """GET a Steam con TLS verificado, sin redirecciones y con tope de tamaño.

    Antes de abrir nada se exige ``https`` y host ``steamcommunity.com``: un
    3xx no se sigue y se propaga como ``HTTPError`` (fallo del intento).
    """
    _validate_profile_url(url)
    # Sin `Accept`, Steam contesta 429 a menudo (medido: 4 de 7 sin él, 0 de 5 con él).
    headers = {"User-Agent": USER_AGENT, "Accept": "text/xml, */*"}
    if cookie:
        headers["Cookie"] = cookie
    request = urllib.request.Request(url, headers=headers)
    with _build_opener().open(request, timeout=timeout) as response:
        status = int(getattr(response, "status", 200) or 200)
        if 300 <= status < 400:  # defensa si un handler no lanzara el HTTPError
            raise ValueError(f"Steam devolvió una redirección ({status})")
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

    Se leen **solo los hijos directos de ``<profile>``** (NEON-R1 P2): un
    ``<avatarMedium>`` vacío del perfil no debe capturar el de
    ``<groups><group>``. Y se rechaza ``<!DOCTYPE`` antes de parsear: libexpat
    no admite entidades externas pero sí expande las internas (Billion Laughs).
    """
    empty: dict[str, str | None] = {tag: None for tag in tags}
    if b"<!doctype" in bytes(body).lower():
        return empty
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError):
        return empty
    if not isinstance(root.tag, str) or root.tag.rsplit("}", 1)[-1] != "profile":
        return empty
    found: dict[str, str | None] = {tag: None for tag in tags}
    for element in root:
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
    raise_on_rate_limit: bool = False,
) -> SteamProfile | None:
    """Nombre y foto del perfil público, con **una** petición.

    ``None`` en todos los casos que no dan un nombre utilizable —que es lo que
    el BRIEF H3 §2 cuenta como intento fallido—: Steam64 inválido (sin llegar a
    llamar a ``http_get``), respuesta de más de 256 KB, XML roto, ``<steamID>``
    ausente o vacío, error de red y plazo agotado.

    El 429 se distingue (NEON-R1 P1 #3): con ``raise_on_rate_limit`` se lanza
    ``SteamRateLimited`` (lo usa el refresco para parar el lote y abrir el
    enfriamiento global); sin él sigue siendo ``None``, como cualquier fallo.

    Un perfil con nombre pero sin foto (o con una URL que no pasa
    ``clean_avatar_url``) sí es éxito: ``avatar_url`` viene ``""``.
    """
    if not is_steam64(steam64):
        return None
    body = _steam_body(profile_url(steam64), http_get, timeout, raise_on_rate_limit)
    if body is None:
        return None
    fields = _profile_elements(body, "steamID", AVATAR_TAG)
    name = clean_name(fields.get("steamID"))
    if not name:
        return None
    return SteamProfile(name=name, avatar_url=clean_avatar_url(fields.get(AVATAR_TAG)))


def _steam_body(url: str, http_get: HttpGet, timeout: float, raise_on_rate_limit: bool) -> bytes | None:
    """Lo que contesta Steam; ``None`` si falla o si es demasiado grande para ser lo que se pide."""
    try:
        body = http_get(url, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if int(getattr(exc, "code", 0) or 0) == 429 and raise_on_rate_limit:
            raise SteamRateLimited(_retry_after_seconds(exc)) from exc
        logger.warning("Steam respondió HTTP %s al pedir un perfil", getattr(exc, "code", "?"))
        return None
    except Exception as exc:  # noqa: BLE001 - red, TLS, plazo: todo es «sin nombre»
        logger.warning("No se pudo pedir un perfil a Steam: %s", type(exc).__name__)
        return None
    if isinstance(body, str):
        body = body.encode("utf-8", "replace")
    if not isinstance(body, (bytes, bytearray)) or len(body) > MAX_RESPONSE_BYTES:
        return None
    return bytes(body)


@dataclass(frozen=True)
class SteamAlias:
    """Un nombre que se puso en Steam y cuándo (epoch), si se entiende la fecha."""

    name: str
    since: float | None = None


def _alias_time(text: object, now: float) -> float | None:
    """La hora de un cambio de nombre. Sin año es de este, o del pasado si cayera en el futuro."""
    match = ALIAS_TIME.fullmatch(str(text or "").strip())
    if match is None or match[2] not in MONTHS:
        return None
    this_year = dt.datetime.fromtimestamp(now, dt.timezone.utc).year
    hour = int(match[4]) % 12 + 12 * (match[6] == "pm")
    for year in [int(match[3])] if match[3] else [this_year, this_year - 1]:
        try:
            moment = dt.datetime(year, MONTHS.index(match[2]) + 1, int(match[1]), hour, int(match[5]), tzinfo=dt.timezone.utc)
        except ValueError:  # el 29 de febrero de un año que no lo tiene, por ejemplo
            continue
        # Un día de margen: el reloj de este equipo puede ir atrasado.
        if match[3] or moment.timestamp() <= now + 86400.0:
            return moment.timestamp()
    return None


def fetch_steam_aliases(steam64: str, *, http_get: HttpGet, timeout: float = DEFAULT_TIMEOUT, now: float) -> list[SteamAlias] | None:
    """Los últimos cambios de nombre en Steam, de más nuevo a más viejo; ``None`` si no se han podido leer.

    El primero es el nombre de ahora. Un ``429`` lanza ``SteamRateLimited``.
    """
    if not is_steam64(steam64):
        return None
    body = _steam_body(ALIASES_URL.format(steam64=steam64), http_get, timeout, True)
    try:
        rows = json.loads(body or b"")
    except (ValueError, RecursionError):  # una página de error, no la lista
        return None
    if not isinstance(rows, list):
        return None
    changes = [row for row in rows if isinstance(row, dict)]
    aliases = [SteamAlias(clean_name(row.get("newname")), _alias_time(row.get("timechanged"), now)) for row in changes]
    return [alias for alias in aliases if alias.name]


def used_names(
    history: Iterable[Mapping[str, Any]], aliases: Sequence[SteamAlias], *, dayz_name: object = "", steam_name: object = ""
) -> list[dict[str, Any]]:
    """Los nombres que ha usado, primero los de ahora y luego hacia atrás: ``{"name", "seen": [{"source", "now", "since", "last"}]}``.

    ``history`` es lo que ha ido viendo el panel (``source``, ``name``, ``last_seen``) y ``aliases``, los cambios que da
    Steam. De un nombre que está en los dos mandan las horas de Steam: el panel solo sabe cuándo lo vio.
    """
    seen: dict[str, dict[str, dict[str, Any]]] = {}

    def place(name: object, source: str) -> dict[str, Any]:
        return seen.setdefault(clean_name(name), {}).setdefault(source, {"source": source, "now": False, "since": None, "last": None})

    for row in history:
        if row["source"] in NAME_SOURCES:
            kept = place(row["name"], row["source"])
            kept["last"] = max(kept["last"] or 0.0, float(row["last_seen"]))
    told: set[str] = set()
    for index, alias in enumerate(aliases):
        kept = place(alias.name, "steam")
        if alias.name not in told:  # la última vez que lo tuvo
            told.add(alias.name)
            until = aliases[index - 1].since if index else None
            if until is not None or not index:
                kept["last"] = until
        if alias.since is not None:
            kept["since"] = alias.since
    for name, source in ((dayz_name, "dayz"), (aliases[0].name if aliases else steam_name, "steam")):
        place(name, source)["now"] = True
    seen.pop("", None)

    def order(name: str) -> tuple[Any, ...]:
        rows = seen[name].values()
        current = [NAME_SOURCES.index(row["source"]) for row in rows if row["now"]]
        latest = max(row["last"] or row["since"] or 0.0 for row in rows)
        return (not current, min(current, default=0), -latest, name)

    return [
        {"name": name, "seen": sorted(seen[name].values(), key=lambda row: NAME_SOURCES.index(row["source"]))}
        for name in sorted(seen, key=order)
    ]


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
    """URL de la foto lista para guardarse y servirse, o "" (BRIEF H3 §1).

    Solo pasa una URL completa que encaje con ``AVATAR_URL_RE``: ``https``, host
    de verdad bajo ``.steamstatic.com`` (con al menos un subdominio y sin
    etiquetas vacías), sin credenciales, sin puerto, sin barra invertida, sin
    espacios ni controles y sin ``" ' < >``; y de como mucho 512 caracteres.

    Se valida la cadena **entera** y no lo que ``urlsplit`` cree que es el host
    (NEON-R1 P1 #2): en WHATWG ``\`` separa ruta en ``https:``, así que
    ``https://evil.example\.steamstatic.com/a.jpg`` acabaría en el host
    ``evil.example`` aunque ``urlsplit`` diga otra cosa, y ``\r\n`` se
    persistían tal cual en ``users.avatar_url``.
    """
    if not value:
        return ""
    text = str(value).strip()
    if not text or len(text) > MAX_AVATAR_CHARS:
        return ""
    if AVATAR_URL_RE.fullmatch(text) is None:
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


def due_steam64s(
    steam64s: Iterable[str],
    attempts: dict[str, tuple[float, bool]],
    now: float,
    *,
    interval: float = ATTEMPT_INTERVAL_SECONDS,
    failed_interval: float = FAILED_ATTEMPT_INTERVAL_SECONDS,
) -> list[str]:
    """Steam64 (sin repetidos, válidos) de los que toca preguntar, en su orden.

    ``attempts`` es ``users.name_attempt_states``. Vale para **cualquier**
    Steam64, tenga o no cuenta en el panel (BRIEF v2.2 §2: cuentas del panel,
    jugadores de las fotos y el Steam64 de una ficha). Ya no importa si la ficha
    tiene nombre: un éxito se refresca cada 24 h para que la foto no se quede
    vieja (BRIEF H3 §2). El tope por lote lo pone ``SteamNameRefresher.refresh``.
    """
    out: list[str] = []
    for steam64 in dict.fromkeys(str(value or "") for value in steam64s):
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
    return due_steam64s(
        (str(record.get("steam64") or "") for record in records),
        attempts,
        now,
        interval=interval,
        failed_interval=failed_interval,
    )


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

    Un ``429`` no se traga como un fallo más (NEON-R1 P1 #3): el lote se corta
    en esa petición y se abre un **enfriamiento global** (``Retry-After`` si es
    razonable, si no 15 min) durante el que ``refresh`` no lanza nada, tampoco
    desde el login. Las cuentas que no llegaron a consultarse no se marcan como
    fallidas: se reintentarán al acabar el enfriamiento.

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
        self._cooldown_until = 0.0
        self._aliases: dict[str, tuple[list[SteamAlias], float]] = {}
        self._threads: list[threading.Thread] = []

    @property
    def busy(self) -> bool:
        """¿Hay un lote en curso?"""
        with self._lock:
            return self._busy

    @property
    def cooldown_until(self) -> float:
        """Epoch hasta el que no se pregunta a Steam tras un 429 (0 = sin espera)."""
        with self._lock:
            return self._cooldown_until

    def refresh(self, steam64s: Sequence[str], now: float) -> list[str]:
        """Lanza (sin esperar) un intento por cada Steam64. Devuelve los lanzados.

        Como mucho ``BATCH_LIMIT`` por pasada (BRIEF v2.2 §2): una foto con
        mucha gente no dispara decenas de peticiones seguidas. Lo que no entra
        se queda para el siguiente lote, porque estos intentos ya quedan
        anotados en ``steam_name_attempts``.
        """
        wanted = [steam for steam in dict.fromkeys(steam64s) if is_steam64(steam)]
        wanted = wanted[:BATCH_LIMIT]
        if not wanted:
            return []
        with self._lock:
            if self._busy or float(now) < self._cooldown_until:
                return []
            self._busy = True
        try:
            self._spawn(lambda: self._run(wanted, float(now)))
        except Exception:  # noqa: BLE001 - no poder lanzar el hilo no rompe la petición
            with self._lock:
                self._busy = False
            return []
        return wanted

    def aliases(self, steam64: str, now: float) -> tuple[list[SteamAlias], float] | None:
        """Sus cambios de nombre en Steam y cuándo se leyeron; ``None`` si aún no se han podido leer.

        **Espera a Steam** si lo guardado tiene más de una hora. Si Steam falla, vale lo guardado.
        """
        now = float(now)
        with self._lock:
            kept = self._aliases.get(steam64)
            if now < self._cooldown_until or (kept is not None and abs(now - kept[1]) < ALIASES_SECONDS):
                return kept
        get = http_getter(self._state)
        if get is http_get:
            get = functools.partial(http_get, cookie=UTC_COOKIE)
        try:
            aliases = fetch_steam_aliases(steam64, http_get=get, timeout=self._timeout, now=now)
        except SteamRateLimited as exc:
            self._start_cooldown(now, exc.retry_after)
            return kept
        if aliases is None:
            return kept
        with self._lock:
            for old in [key for key, (_names, at) in self._aliases.items() if abs(now - at) > ATTEMPT_INTERVAL_SECONDS]:
                del self._aliases[old]
            self._aliases[steam64] = (aliases, now)
        return aliases, now

    def wait(self, timeout: float | None = None) -> None:
        """Espera a los hilos lanzados (solo tests y cierre limpio)."""
        for thread in list(self._threads):
            thread.join(timeout)

    # -- interno ----------------------------------------------------------

    def _fetch(self, steam64: str) -> SteamProfile | None:
        return fetch_steam_profile(
            steam64,
            http_get=http_getter(self._state),
            timeout=self._timeout,
            raise_on_rate_limit=True,
        )

    def _start_cooldown(self, now: float, retry_after: float | None) -> None:
        """Fija el fin del enfriamiento global (nunca lo acorta)."""
        delay = retry_after if retry_after and retry_after > 0 else RATE_LIMIT_COOLDOWN_SECONDS
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, float(now) + float(delay))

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
                except SteamRateLimited as exc:
                    # El lote se detiene aquí: ni una petición más a Steam y
                    # ninguna cuenta se marca (tampoco esta) como fallida.
                    self._start_cooldown(now, exc.retry_after)
                    break
                except Exception as exc:  # noqa: BLE001 - un fallo en uno no para el lote
                    logger.warning("Fallo al pedir el nombre de Steam: %s", type(exc).__name__)
                    continue
                try:
                    users.record_name_attempt(
                        self._db,
                        steam64,
                        "" if profile is None else profile.name,
                        now,
                        avatar_url="" if profile is None else profile.avatar_url,
                        ok=profile is not None,
                    )
                except Exception as exc:  # noqa: BLE001 - un fallo en uno no para el lote
                    logger.warning("Fallo al guardar el nombre de Steam: %s", type(exc).__name__)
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


def attempt_states_of(db: Path) -> dict[str, tuple[float, bool]]:
    """``steam64 -> (hora del último intento, acertó)``; ``{}`` sin las tablas.

    Envoltorio tolerante de ``users.name_attempt_states`` para las rutas: una
    BD sin ``steam_name_attempts`` (modo `password` o anterior a ``init``) no
    es un error, es «no se sabe» (BRIEF v2.2 §2).
    """
    try:
        return users.name_attempt_states(db)
    except sqlite3.OperationalError:
        return {}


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
    "ALIASES_SECONDS",
    "ALIASES_URL",
    "ATTEMPT_INTERVAL_SECONDS",
    "AVATAR_HOST_SUFFIX",
    "AVATAR_TAG",
    "BATCH_LIMIT",
    "DEFAULT_TIMEOUT",
    "FAILED_ATTEMPT_INTERVAL_SECONDS",
    "MAX_AVATAR_CHARS",
    "MAX_NAME_CHARS",
    "MAX_RESPONSE_BYTES",
    "MAX_RETRY_AFTER_SECONDS",
    "PROFILE_URL",
    "RATE_LIMIT_COOLDOWN_SECONDS",
    "STEAM64_PATTERN",
    "STEAMCOMMUNITY_HOST",
    "SteamAlias",
    "SteamNameRefresher",
    "SteamProfile",
    "SteamRateLimited",
    "avatars_of",
    "attempt_states_of",
    "clean_avatar_url",
    "clean_name",
    "dayz_names_of",
    "due_for_attempt",
    "due_records",
    "due_steam64s",
    "fetch_steam_aliases",
    "fetch_steam_name",
    "fetch_steam_profile",
    "http_get",
    "http_getter",
    "is_steam64",
    "profile_url",
    "refresher_for",
    "resolve",
    "steam_names_of",
    "used_names",
]
