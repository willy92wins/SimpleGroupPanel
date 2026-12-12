"""Enlace a CFTools del central (BRIEF v2.1 §2 y §4).

El central pregunta a la API de datos de CFTools, la que usa el dueño:

- ``POST https://data.cftools.cloud/v1/auth/register`` con
  ``{"application_id": …, "secret": …}`` → ``{"token": …}``;
- ``GET https://data.cftools.cloud/v1/users/lookup?identifier=<steam64>`` con
  ``Authorization: Bearer <token>`` → ``{"cftools_id": …}`` (404 si CFTools no
  conoce la cuenta).

y, desde el BRIEF v2.1 §4, también las rutas del servidor: estadísticas del
jugador, ranking, información del servidor, whitelist, cola de prioridad y
baneos. Todas cuelgan de :class:`CftoolsClient`, el **único** cliente de CFTools
del central; las rutas de ``sgpanel/central/routes.py`` no hablan HTTP por su
cuenta.

**Credenciales.** Salen **solo** de las variables de entorno que nombra
``[central.cftools]`` (``application_id_env`` / ``secret_env``): no se leen del
TOML, no se escriben en el log, no viajan en ninguna respuesta y no aparecen en
el texto de ningún error. Lo único que se registra es el código HTTP.

**Caché en memoria**, protegida por un ``threading.Lock``:

- el token se reutiliza hasta que una consulta devuelve 401 o
  ``403 expired-token``; entonces se renueva **una vez** y la consulta se repite;
- ``steam64 -> cftools_id`` se guarda 24 h si se encontró y 1 h si dio 404 (un
  429 y un fallo no se cachean: se vuelven a preguntar);
- las peticiones simultáneas del **mismo** Steam64 comparten una sola consulta:
  el bloqueo global guarda un bloqueo por clave, y el que llega después espera
  a ese y lee el resultado de la caché;
- whitelist y cola de prioridad, 60 s (se invalidan al escribir); ranking, 5 min
  por ``(servidor, stat, order, limit)``; información del servidor, 60 s.

**Cliente HTTP.** ``urllib`` con TLS verificado, sin proxies del sistema y sin
seguir redirecciones (el mismo opener que NexoBot: un 3xx no reenvía el Bearer),
``timeout`` de 10 s. Toda petición lleva ``User-Agent: <application_id>``, que
es lo que exige la API real. El cuerpo máximo es de 64 KiB, salvo en las listas,
que admiten hasta 2 MiB y 5000 entradas: por encima se corta y se marca
``truncated``. Un 429 no se reintenta: se apunta el ``Retry-After`` (o 60 s,
con tope de 600 s) para esa ruta y se responde 503 mientras dure la espera. El
registro de la aplicación va por su propia espera (``register``), con bloqueo:
una petición con varias consultas no puede disparar una ráfaga de registros.

**Formato de la URL del perfil.** ``CFTOOLS_PROFILE_URL`` es una **hipótesis**
(la API de datos no publica la de la web): vive en una sola constante para
cambiarla en un sitio cuando el dueño la compruebe.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ..config import STEAM64_RE
from .config import CftoolsConfig
from .nexobot import _build_opener

logger = logging.getLogger("sgpanel.cftools")

#: URL pública del perfil de CFTools. **Hipótesis a comprobar por el dueño**: la
#: única constante que hay que tocar si el formato real es otro.
CFTOOLS_PROFILE_URL = "https://app.cftools.cloud/profile/{cftools_id}"

#: API de datos de CFTools (registro de la aplicación, consulta de cuentas y
#: rutas del servidor). ``CFTOOLS_API_BASE`` es la raíz; el cliente acepta otra
#: (`base_url`) para los tests con un servidor HTTP falso.
CFTOOLS_API_BASE = "https://data.cftools.cloud"
CFTOOLS_REGISTER_URL = "https://data.cftools.cloud/v1/auth/register"
CFTOOLS_LOOKUP_URL = "https://data.cftools.cloud/v1/users/lookup"

#: `cftools_id`: 24 caracteres hexadecimales en minúsculas (ObjectId de Mongo).
CFTOOLS_ID_RE = re.compile(r"^[0-9a-f]{24}$")

#: `ban_id` de la banlist: alfanumérico (y `-`/`_`), sin `/` ni `..` (BRIEF §5).
BAN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

#: Plazo de cada llamada a CFTools (BRIEF §2).
CFTOOLS_TIMEOUT_SECONDS = 10.0

#: Tope del cuerpo de una respuesta de CFTools (BRIEF §2).
CFTOOLS_MAX_BODY_BYTES = 64 * 1024

#: Tope de las listas (`whitelist`, `queuepriority`, `bans`), BRIEF § Robustez.
CFTOOLS_MAX_LIST_BYTES = 2 * 1024 * 1024
CFTOOLS_MAX_LIST_ENTRIES = 5000

#: Cuánto se recuerda un acierto y un «no lo conoce» (BRIEF §2).
FOUND_TTL_SECONDS = 24 * 3600.0
MISSING_TTL_SECONDS = 3600.0

#: Caché de las listas y de la información del servidor (BRIEF §3 y §4).
LIST_TTL_SECONDS = 60.0
INFO_TTL_SECONDS = 60.0
LEADERBOARD_TTL_SECONDS = 300.0

#: Espera por defecto tras un 429 si CFTools no manda `Retry-After`.
RATE_LIMIT_SECONDS = 60.0

#: Tope de un `Retry-After` aceptado: una cabecera anómala no puede bloquear
#: una ruta durante horas (revisión de Neon, P2).
RETRY_AFTER_MAX_SECONDS = 600.0

#: Etiqueta de backoff del registro de la aplicación: una ráfaga de consultas
#: solo puede dejar una espera, no una tormenta de `POST /v1/auth/register`.
REGISTER_TAG = "register"

#: Tope de entradas de las cachés en memoria (revisión de Neon, P2): por encima
#: se purgan las caducadas y, si aún sobra, las más antiguas.
CACHE_MAX_ENTRIES = 5000

#: Textos de `detail` (seguros: no llevan datos internos).
DETAIL_UNKNOWN = "CFTools no conoce esta cuenta"
DETAIL_DISABLED = "CFTools no está configurado"
DETAIL_FAILED = "CFTools no respondió como se esperaba"
#: 429 (BRIEF § Robustez): 503 mientras dura la espera de esa ruta.
DETAIL_WAIT = "CFTools pide esperar"

#: Códigos de error de CFTools que se pueden repetir en un `detail` (no son
#: secretos ni datos de nadie).
_SAFE_ERROR_CODES = frozenset(
    {"rate-limited", "no-grant", "expired-token", "unexpected-error"}
)


class CftoolsError(Exception):
    """Fallo controlado con su código HTTP y un `detail` sin datos internos.

    ``retryable`` distingue un fallo de disponibilidad —red, plazo agotado,
    5xx— de un rechazo explícito de CFTools (4xx). Solo el baneo lo usa: con un
    fallo de disponibilidad cae al agente, con un rechazo no (BRIEF §5).
    """

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        retryable: bool = True,
        too_large: bool = False,
    ) -> None:
        super().__init__(detail)
        self.status_code = int(status_code)
        self.detail = str(detail)
        self.retryable = bool(retryable)
        #: El cuerpo pasó del tope: en una lista es «cortada», no un fallo.
        self.too_large = bool(too_large)


@dataclass(frozen=True)
class Response:
    """Respuesta de CFTools ya interpretada: código y JSON (``{}`` si no lo hay)."""

    status: int
    body: dict[str, Any]
    #: `Retry-After` de la respuesta, en segundos (solo tras un 429).
    retry_after: float | None = None


def _json_of(raw: bytes) -> dict[str, Any]:
    """Cuerpo JSON como tabla; ``{}`` si está vacío, roto o no es un objeto.

    ``NaN``/``Infinity`` no son JSON: se descartan en el parseo (quedan como
    ``None``) para que no puedan llegar a una respuesta ni a la caché
    (revisión de Neon, P1-5).
    """
    if not raw:
        return {}
    try:
        value = json.loads(raw.decode("utf-8"), parse_constant=lambda _name: None)
    except (UnicodeDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


class UrllibCftoolsTransport:
    """HTTP JSON a CFTools con `urllib`: sin proxies, sin redirecciones, TLS verificado."""

    def __init__(self, application_id: Callable[[], str] | None = None) -> None:
        # Mismo opener que NexoBot (`sgpanel/central/nexobot.py`): el Bearer no
        # se reenvía a otro origen y los proxies del sistema no entran.
        self._opener = _build_opener()
        #: La API real exige `User-Agent: <application_id>`: se lee al enviar
        #: (el cliente sabe de qué variable de entorno sale).
        self._application_id = application_id

    def _user_agent(self) -> str:
        """`application_id` de la aplicación; si no hay, un nombre propio."""
        value = ""
        if self._application_id is not None:
            try:
                value = str(self._application_id() or "").strip()
            except Exception:  # noqa: BLE001 - un entorno raro no rompe el envío
                value = ""
        return value or "sgpanel-cftools"

    def post(
        self,
        url: str,
        payload: Mapping[str, Any],
        *,
        token: str = "",
        timeout: float = CFTOOLS_TIMEOUT_SECONDS,
    ) -> Response:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self._send(
            url,
            data=data,
            headers={"Content-Type": "application/json", **_auth_headers(token)},
            timeout=timeout,
            method="POST",
        )

    def get(
        self,
        url: str,
        *,
        token: str = "",
        timeout: float = CFTOOLS_TIMEOUT_SECONDS,
        max_bytes: int = CFTOOLS_MAX_BODY_BYTES,
    ) -> Response:
        return self._send(
            url,
            data=None,
            headers=_auth_headers(token),
            timeout=timeout,
            method="GET",
            max_bytes=max_bytes,
        )

    def delete(
        self,
        url: str,
        *,
        token: str = "",
        timeout: float = CFTOOLS_TIMEOUT_SECONDS,
        max_bytes: int = CFTOOLS_MAX_BODY_BYTES,
    ) -> Response:
        return self._send(
            url,
            data=None,
            headers=_auth_headers(token),
            timeout=timeout,
            method="DELETE",
            max_bytes=max_bytes,
        )

    def _send(
        self,
        url: str,
        *,
        data: bytes | None,
        headers: Mapping[str, str],
        timeout: float,
        method: str,
        max_bytes: int = CFTOOLS_MAX_BODY_BYTES,
    ) -> Response:
        """Una petición; un 4xx/3xx vuelve como `Response`, un fallo de red lanza 502."""
        request = urllib.request.Request(
            url,
            data=data,
            headers={"User-Agent": self._user_agent(), **headers},
            method=method,
        )
        try:
            with self._opener.open(request, timeout=float(timeout)) as response:
                status = int(getattr(response, "status", 200) or 200)
                raw = response.read(int(max_bytes) + 1)
                retry_after = _retry_after(getattr(response, "headers", None))
        except urllib.error.HTTPError as exc:
            # Un 3xx también cae aquí (`_NoRedirect`): no se sigue ni se reenvía el Bearer.
            try:
                raw = exc.read(int(max_bytes) + 1)
            except Exception:  # noqa: BLE001 - sin cuerpo legible no hay nada que mirar
                raw = b""
            return Response(
                int(getattr(exc, "code", 0) or 0),
                _json_of(raw),
                _retry_after(getattr(exc, "headers", None)),
            )
        except (urllib.error.URLError, OSError, TimeoutError):
            raise CftoolsError(502, DETAIL_FAILED) from None
        if 300 <= status < 400:  # defensa si un handler no lanzara el HTTPError
            raise CftoolsError(502, DETAIL_FAILED)
        if len(raw) > int(max_bytes):
            raise CftoolsError(502, DETAIL_FAILED, too_large=True)
        return Response(status, _json_of(raw), retry_after)


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


def _retry_after(headers: Any) -> float | None:
    """`Retry-After` en segundos (solo el formato numérico); `None` si no vale.

    Un valor `<= 0` no desactiva la espera: se devuelve `None` y el cliente usa
    :data:`RATE_LIMIT_SECONDS` (revisión de Neon, P1-4). Por arriba se acota a
    :data:`RETRY_AFTER_MAX_SECONDS` (P2).
    """
    try:
        value = headers.get("Retry-After") if headers is not None else None
    except Exception:  # noqa: BLE001 - unas cabeceras raras no rompen nada
        return None
    if value is None:
        return None
    try:
        seconds = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not (seconds > 0) or not math.isfinite(seconds):
        return None
    return min(float(seconds), RETRY_AFTER_MAX_SECONDS)


#: Centinela de «no está en la caché» (distinto de «cacheado: no lo conoce»).
_MISSING = object()


class CftoolsClient:
    """Cliente único de CFTools: cuenta, rutas del servidor y token reutilizado."""

    def __init__(
        self,
        config: CftoolsConfig,
        *,
        transport: Any | None = None,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], float] | None = None,
        base_url: str = CFTOOLS_API_BASE,
    ) -> None:
        self.config = config
        self._env = env
        self._clock = clock or time.monotonic
        #: Inyectable en tests (mismo patrón que `NexoBot.transport`). El de
        #: producción manda `User-Agent: <application_id>` en cada petición.
        self.transport = (
            transport
            if transport is not None
            else UrllibCftoolsTransport(self._application_id)
        )
        self._lock = threading.Lock()
        #: Un solo registro a la vez: si otro hilo ya trae token, se reutiliza
        #: y no se vuelve a llamar a `/v1/auth/register` (P1-4).
        self._register_lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._token = ""
        self._cache: dict[str, tuple[float, str | None]] = {}
        #: Raíz de la API. Los tests la apuntan a un servidor HTTP falso; en
        #: producción es siempre `CFTOOLS_API_BASE` (el TOML no la puede tocar).
        self.base_url = (base_url or CFTOOLS_API_BASE).rstrip("/")
        #: `cftools_id -> steam64` aprendido en los `lookup` (sin caducar): la
        #: lista de whitelist lo usa para no pedir un lookup inverso por entrada.
        self._reverse: dict[str, str] = {}
        #: 429: ruta -> instante (del reloj) hasta el que no se vuelve a llamar.
        self._backoff: dict[str, float] = {}
        #: Cachés de listas, ranking e información del servidor: `clave ->
        #: (caducidad, valor)`, todas acotadas por `_remember`.
        self._lists: dict[str, tuple[float, tuple[list[dict[str, Any]], bool]]] = {}
        self._boards: dict[str, tuple[float, tuple[list[dict[str, Any]], str]]] = {}
        self._infos: dict[str, tuple[float, dict[str, Any]]] = {}

    # -- configuración -----------------------------------------------------
    def _variable(self, name: str) -> str:
        """Valor de la variable de entorno, sin espacios; `""` si no está."""
        env = self._env if self._env is not None else os.environ
        try:
            return str(env.get(name, "") or "").strip()
        except Exception:  # noqa: BLE001 - un entorno raro no rompe la ruta
            return ""

    def _application_id(self) -> str:
        """`application_id` de la aplicación: el `User-Agent` de cada petición."""
        return self._variable(self.config.application_id_env)

    @property
    def configured(self) -> bool:
        """¿Está activado en el TOML **y** tiene las dos variables de entorno?"""
        return bool(self.config.enabled) and bool(
            self._variable(self.config.application_id_env)
        ) and bool(self._variable(self.config.secret_env))

    def knows_server(self, server_api_id: str) -> bool:
        """¿Se puede hablar con CFTools para ese servidor (activado y con UUID)?"""
        return self.configured and bool(str(server_api_id or "").strip())

    def knows_banlist(self) -> bool:
        """¿Hay `banlist_id` y credenciales? Sin él no hay baneos por CFTools."""
        return self.configured and bool(str(self.config.banlist_id or "").strip())

    # -- consulta ----------------------------------------------------------
    def lookup(self, steam64: str, *, refresh: bool = False) -> str:
        """`cftools_id` de ese Steam64 (caché de 24 h). Lanza `CftoolsError`.

        Con `refresh=True` se pregunta a CFTools aunque la caché tenga un
        valor (incluido un 404 recordado): lo usa el baneo antes de darse por
        vencido con una cuenta «desconocida» de hace una hora (BRIEF §5).

        Errores: 400 Steam64 inválido, 404 CFTools no lo conoce, 502 CFTools
        falló o devolvió algo raro, 503 desactivado / sin credenciales / 429.
        """
        steam = str(steam64 or "").strip()
        if not STEAM64_RE.fullmatch(steam):
            raise CftoolsError(400, "Steam64 inválido")
        if not self.configured:
            raise CftoolsError(503, DETAIL_DISABLED)

        cached = self._cached(steam)
        if cached is not _MISSING and not refresh:
            return _found(cached)

        key_lock = self._key_lock(steam)
        with key_lock:
            # Otra petición del mismo Steam64 pudo resolverlo mientras esperábamos.
            cached = self._cached(steam)
            if cached is not _MISSING and not refresh:
                self._forget(steam, key_lock)
                return _found(cached)
            try:
                cftools_id = self._fetch(steam)
            except BaseException:
                self._forget(steam, key_lock)
                raise
            with self._lock:
                ttl = FOUND_TTL_SECONDS if cftools_id else MISSING_TTL_SECONDS
                moment = float(self._clock())
                _remember(self._cache, steam, cftools_id, moment, moment + ttl)
            self._forget(steam, key_lock)
            return _found(cftools_id)

    # -- caché -------------------------------------------------------------
    def _cached(self, steam: str) -> Any:
        """Valor cacheado (``str`` o ``None``) o ``_MISSING`` si toca preguntar."""
        now = float(self._clock())
        with self._lock:
            item = self._cache.get(steam)
            if item is None or item[0] <= now:
                return _MISSING
            return item[1]

    def _key_lock(self, steam: str) -> threading.Lock:
        """Bloqueo de esa clave, creado bajo el bloqueo global (uno por consulta)."""
        with self._lock:
            lock = self._key_locks.get(steam)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[steam] = lock
            return lock

    def _forget(self, steam: str, key_lock: threading.Lock) -> None:
        """Suelta el bloqueo por clave cuando ya nadie lo necesita."""
        with self._lock:
            if self._key_locks.get(steam) is key_lock:
                self._key_locks.pop(steam, None)

    # -- HTTP --------------------------------------------------------------
    def _fetch(self, steam: str) -> str | None:
        """Consulta de verdad: token cacheado, 401/`expired-token` → renovar **una** vez."""
        response = self._request(
            "GET",
            f"{self.base_url}/v1/users/lookup?identifier={urllib.parse.quote(steam, safe='')}",
            tag="lookup",
        )
        status, body = response.status, response.body
        if status == 200:
            value = body.get("cftools_id")
            # `fullmatch`: con `match`, una regex anclada con `$` casa antes de
            # un salto de línea final (revisión de Neon, P2).
            if not isinstance(value, str) or not CFTOOLS_ID_RE.fullmatch(value):
                logger.warning("CFTools devolvió un cftools_id con una forma inesperada")
                raise CftoolsError(502, DETAIL_FAILED)
            with self._lock:
                _remember(self._reverse, value, steam, float(self._clock()))
            return value
        if status == 404:
            return None
        logger.warning("CFTools respondió HTTP %s en la consulta de una cuenta", status)
        raise CftoolsError(502, DETAIL_FAILED, retryable=status >= 500)

    # -- peticiones autenticadas ------------------------------------------
    def _request(
        self,
        method: str,
        url: str,
        *,
        payload: Mapping[str, Any] | None = None,
        tag: str = "",
        max_bytes: int = CFTOOLS_MAX_BODY_BYTES,
    ) -> Response:
        """Una petición con Bearer: renueva el token **una** vez y no reintenta un 429.

        Un 429 apunta la espera de esa ruta (`Retry-After` o 60 s) y lanza 503
        con :data:`DETAIL_WAIT`; mientras dure, esa ruta ni sale a la red.
        """
        self._check_backoff(tag)
        status, body, retry_after = self._attempt(method, url, payload, max_bytes)
        if _token_expired(status, body):
            logger.info("CFTools dio por vencido el token: se renueva una vez")
            self._renew_token()
            status, body, retry_after = self._attempt(method, url, payload, max_bytes)
            if _token_expired(status, body):
                raise CftoolsError(
                    502, DETAIL_FAILED, retryable=False
                )
        if status == 429:
            wait = RATE_LIMIT_SECONDS if retry_after is None else float(retry_after)
            with self._lock:
                self._backoff[tag] = float(self._clock()) + wait
            logger.warning("CFTools respondió 429 en %s: se espera %.0f s", tag or method, wait)
            raise CftoolsError(503, DETAIL_WAIT)
        return Response(status, body, retry_after)

    def _attempt(
        self,
        method: str,
        url: str,
        payload: Mapping[str, Any] | None,
        max_bytes: int,
    ) -> tuple[int, dict[str, Any], float | None]:
        """Una llamada al transporte con el token de ahora (sin renovar)."""
        token = self._token_now()
        try:
            if method == "GET":
                response = self.transport.get(
                    url, token=token, timeout=CFTOOLS_TIMEOUT_SECONDS, max_bytes=max_bytes
                )
            elif method == "DELETE":
                response = self.transport.delete(
                    url, token=token, timeout=CFTOOLS_TIMEOUT_SECONDS, max_bytes=max_bytes
                )
            elif method == "POST":
                response = self.transport.post(
                    url, payload or {}, token=token, timeout=CFTOOLS_TIMEOUT_SECONDS
                )
            else:  # pragma: no cover - los métodos son una lista cerrada
                raise CftoolsError(502, DETAIL_FAILED)
        except CftoolsError:
            raise
        except TypeError:
            # Un transporte inyectado sin `max_bytes`/`delete` no puede tumbar el
            # central: es un fallo de CFTools, con su detalle seguro.
            logger.warning("el transporte de CFTools no admite esta llamada (%s)", method)
            raise CftoolsError(502, DETAIL_FAILED) from None
        except Exception:  # noqa: BLE001 - un transporte raro no filtra nada
            logger.warning("CFTools falló en una petición (%s)", method)
            raise CftoolsError(502, DETAIL_FAILED) from None
        status = int(getattr(response, "status", 0) or 0)
        body = getattr(response, "body", None)
        retry_after = getattr(response, "retry_after", None)
        return (
            status,
            body if isinstance(body, dict) else {},
            None if retry_after is None else float(retry_after),
        )

    def _check_backoff(self, tag: str) -> None:
        """503 si esa ruta está en la espera de un 429 reciente."""
        if not tag:
            return
        with self._lock:
            until = self._backoff.get(tag)
            if until is None:
                return
            if until <= float(self._clock()):
                self._backoff.pop(tag, None)
                return
        raise CftoolsError(503, DETAIL_WAIT)

    def _token_now(self) -> str:
        with self._lock:
            if self._token:
                return self._token
        return self._renew_token(adopt=True)

    def _renew_token(self, *, adopt: bool = False) -> str:
        """Registra la aplicación y guarda el token. Nunca registra las credenciales.

        - un 429 anota la espera de `register` (su `Retry-After`, con tope) y
          sale como 503 **sin** reintentar: una petición con cuatro consultas no
          puede disparar cuatro `POST /v1/auth/register` (revisión de Neon, P1-4);
        - un 4xx es un rechazo explícito: 502 `retryable=False`, para que el
          baneo no caiga al agente ante unas credenciales revocadas (P1-3);
        - el bloqueo hace que dos hilos no registren a la vez; con `adopt` se
          reutiliza el token que otro hilo acaba de traer.
        """
        application_id = self._variable(self.config.application_id_env)
        secret = self._variable(self.config.secret_env)
        if not application_id or not secret:
            raise CftoolsError(503, DETAIL_DISABLED)
        with self._register_lock:
            if adopt:
                with self._lock:
                    if self._token:
                        return self._token
            self._check_backoff(REGISTER_TAG)
            try:
                response = self.transport.post(
                    f"{self.base_url}/v1/auth/register",
                    {"application_id": application_id, "secret": secret},
                )
            except CftoolsError:
                raise
            except Exception:  # noqa: BLE001 - un transporte raro no filtra nada
                logger.warning("CFTools falló al registrar la aplicación")
                raise CftoolsError(502, DETAIL_FAILED) from None
            status = int(getattr(response, "status", 0) or 0)
            body = getattr(response, "body", None)
            table = body if isinstance(body, dict) else {}
            if status == 429:
                retry_after = getattr(response, "retry_after", None)
                wait = RATE_LIMIT_SECONDS if retry_after is None else float(retry_after)
                with self._lock:
                    self._backoff[REGISTER_TAG] = float(self._clock()) + min(
                        wait, RETRY_AFTER_MAX_SECONDS
                    )
                logger.warning(
                    "CFTools respondió 429 al registrar la aplicación: se espera %.0f s",
                    min(wait, RETRY_AFTER_MAX_SECONDS),
                )
                # `retryable`: un 429 es «espera», no un rechazo; el baneo puede
                # caer al agente (mejor en local que sin banear, BRIEF §5).
                raise CftoolsError(503, DETAIL_WAIT, retryable=True)
            token = table.get("token") if status == 200 else None
            if not isinstance(token, str) or not token.strip():
                logger.warning(
                    "CFTools no dio token al registrar la aplicación (HTTP %s)", status
                )
                code = _error_code(table)
                detail = f"CFTools rechazó el registro ({code})" if code else DETAIL_FAILED
                # Solo un 5xx (o un código 0) es un fallo de disponibilidad.
                raise CftoolsError(
                    502, detail, retryable=status >= 500 or status == 0
                )
            with self._lock:
                self._token = token.strip()
                return self._token

    # -- rutas del servidor (BRIEF v2.1 §4) --------------------------------
    def player_stats(self, server_api_id: str, cftools_id: str) -> dict[str, Any] | None:
        """Estadísticas del jugador en ese servidor; `None` si CFTools no lo tiene."""
        server = _quote(server_api_id)
        response = self._request(
            "GET",
            f"{self.base_url}/v2/server/{server}/player?cftools_id={_quote(cftools_id)}",
            tag=f"player:{server_api_id}",
        )
        if response.status == 200:
            return stats_of(response.body, cftools_id)
        if response.status == 404:
            return None
        raise _rejected("las estadísticas del jugador", response)

    def leaderboard(
        self, server_api_id: str, stat: str, order: int, limit: int
    ) -> tuple[list[dict[str, Any]], str]:
        """Ranking del servidor y su `cached_at` (caché de 5 min por consulta)."""
        key = f"{server_api_id}|{stat}|{int(order)}|{int(limit)}"
        with self._lock:
            hit = self._boards.get(key)
            if hit is not None and hit[0] > float(self._clock()):
                rows, cached_at = hit[1]
                return copy_rows(rows), cached_at
        url = (
            f"{self.base_url}/v1/server/{_quote(server_api_id)}/leaderboard"
            f"?stat={_quote(stat)}&order={int(order)}&limit={int(limit)}"
        )
        response = self._request("GET", url, tag=f"leaderboard:{server_api_id}")
        if response.status != 200:
            raise _rejected("el ranking", response)
        rows = leaderboard_rows(response.body, int(limit))
        cached_at = _now_iso()
        with self._lock:
            moment = float(self._clock())
            _remember(
                self._boards,
                key,
                (rows, cached_at),
                moment,
                moment + LEADERBOARD_TTL_SECONDS,
            )
        return copy_rows(rows), cached_at

    def server_info(self, server_api_id: str) -> dict[str, Any]:
        """`uptime`, `gametime` y próximo reinicio del servidor (caché de 60 s)."""
        with self._lock:
            hit = self._infos.get(server_api_id)
            if hit is not None and hit[0] > float(self._clock()):
                return dict(hit[1])
        response = self._request(
            "GET",
            f"{self.base_url}/v1/server/{_quote(server_api_id)}/info",
            tag=f"info:{server_api_id}",
        )
        if response.status != 200:
            raise _rejected("la información del servidor", response)
        info = info_of(response.body)
        with self._lock:
            moment = float(self._clock())
            _remember(self._infos, server_api_id, info, moment, moment + INFO_TTL_SECONDS)
        return dict(info)

    # -- whitelist y cola de prioridad ------------------------------------
    def list_whitelist(self, server_api_id: str) -> tuple[list[dict[str, Any]], bool]:
        return self._list(server_api_id, "whitelist")

    def list_priority(self, server_api_id: str) -> tuple[list[dict[str, Any]], bool]:
        return self._list(server_api_id, "priority")

    def _list(self, server_api_id: str, kind: str) -> tuple[list[dict[str, Any]], bool]:
        """Entradas normalizadas y `truncated` (caché de 60 s por servidor y lista)."""
        key = f"{kind}:{server_api_id}"
        with self._lock:
            hit = self._lists.get(key)
            if hit is not None and hit[0] > float(self._clock()):
                entries, truncated = hit[1]
                return copy_rows(entries), truncated
        path = "whitelist" if kind == "whitelist" else "queuepriority"
        url = f"{self.base_url}/v1/server/{_quote(server_api_id)}/{path}"
        try:
            response = self._request(
                "GET", url, tag=key, max_bytes=CFTOOLS_MAX_LIST_BYTES
            )
        except CftoolsError as exc:
            # Un cuerpo de más de 2 MiB se corta y la lista sale vacía marcada:
            # no hay forma de partir el JSON sin haberlo leído entero.
            if exc.too_large:
                return [], True
            raise
        if response.status != 200:
            raise _rejected(f"la lista de {kind}", response)
        raw, truncated = _items(response.body, "entries")
        entries = [entry for item in raw if (entry := entry_of(item)) is not None]
        with self._lock:
            moment = float(self._clock())
            _remember(
                self._lists,
                key,
                (entries, truncated),
                moment,
                moment + LIST_TTL_SECONDS,
            )
        return copy_rows(entries), truncated

    def add_whitelist(
        self, server_api_id: str, cftools_id: str, expires_at: str | None, comment: str
    ) -> None:
        self._write_list(
            server_api_id,
            "whitelist",
            "POST",
            {"cftools_id": cftools_id, "expires_at": expires_at, "comment": comment},
        )

    def remove_whitelist(self, server_api_id: str, cftools_id: str) -> None:
        self._write_list(
            server_api_id, "whitelist", "DELETE", cftools_id=cftools_id
        )

    def add_priority(
        self, server_api_id: str, cftools_id: str, expires_at: str | None, comment: str
    ) -> None:
        self._write_list(
            server_api_id,
            "priority",
            "POST",
            {"cftools_id": cftools_id, "expires_at": expires_at, "comment": comment},
        )

    def remove_priority(self, server_api_id: str, cftools_id: str) -> None:
        self._write_list(server_api_id, "priority", "DELETE", cftools_id=cftools_id)

    def _write_list(
        self,
        server_api_id: str,
        kind: str,
        method: str,
        payload: Mapping[str, Any] | None = None,
        *,
        cftools_id: str = "",
    ) -> None:
        """Alta o baja en una lista del servidor y su caché invalidada."""
        path = "whitelist" if kind == "whitelist" else "queuepriority"
        url = f"{self.base_url}/v1/server/{_quote(server_api_id)}/{path}"
        if method == "DELETE":
            url = f"{url}?cftools_id={_quote(cftools_id)}"
        response = self._request(
            method, url, payload=payload, tag=f"{kind}:{server_api_id}"
        )
        _check_written(f"la escritura en la lista de {kind}", response)
        with self._lock:
            self._lists.pop(f"{kind}:{server_api_id}", None)

    # -- baneos (banlist) ---------------------------------------------------
    def list_bans(
        self, banlist_id: str, identifier: str = ""
    ) -> tuple[list[dict[str, Any]], bool]:
        """Baneos de la lista (cada uno con su `identifier` interno) y `truncated`.

        La forma real de un ban **no está medida** (el GET da 500 hoy): el lector
        es tolerante y acepta `ban_id`/`id`/`uuid`, `expires_at`/`expiration`…

        La espera de un 429 va en su propia etiqueta (`bans_get`), separada de
        la de las escrituras: una lectura de un jugador sin permisos no puede
        bloquear un baneo ni un desbaneo de un admin (revisión de Neon, P1-7).

        Sin lista legible **no se sabe** nada: un cuerpo cortado o un 200 sin
        `bans`/`entries` es 502, nunca «no hay baneos» (P1-1).
        """
        url = f"{self.base_url}/v1/banlist/{_quote(banlist_id)}/bans"
        if identifier:
            url = f"{url}?filter={_quote(identifier)}"
        try:
            response = self._request(
                "GET", url, tag=f"bans_get:{banlist_id}", max_bytes=CFTOOLS_MAX_LIST_BYTES
            )
        except CftoolsError as exc:
            # > 2 MiB y no se parseó ni un ban: no hay forma de saber nada.
            if exc.too_large:
                raise CftoolsError(
                    502, DETAIL_FAILED, retryable=False, too_large=True
                ) from None
            raise
        if response.status != 200:
            raise _rejected("la lista de baneos", response)
        if response.body.get("status") is False:
            logger.warning("CFTools devolvió `status: false` en la lista de baneos")
            raise CftoolsError(502, DETAIL_FAILED, retryable=False)
        raw, truncated = _bans_items(response.body)
        rows = [row for item in raw if (row := ban_row(item)) is not None]
        return rows, truncated

    def add_ban(
        self,
        banlist_id: str,
        cftools_id: str,
        expires_at: str | None,
        reason: str,
    ) -> None:
        """POST a la banlist: expulsa al jugador en el juego."""
        response = self._request(
            "POST",
            f"{self.base_url}/v1/banlist/{_quote(banlist_id)}/bans",
            payload={
                "format": "cftools_id",
                "identifier": cftools_id,
                "expires_at": expires_at,
                "reason": reason,
            },
            tag=f"bans_write:{banlist_id}",
        )
        _check_written("el baneo", response)

    def remove_ban(self, banlist_id: str, ban_id: str) -> None:
        """DELETE de un ban por su `ban_id`."""
        response = self._request(
            "DELETE",
            f"{self.base_url}/v1/banlist/{_quote(banlist_id)}/bans?ban_id={_quote(ban_id)}",
            tag=f"bans_write:{banlist_id}",
        )
        _check_written("el desbaneo", response)

    # -- lo que el panel ya sabe de un jugador ------------------------------
    def steam64_of(self, cftools_id: str) -> str:
        """Steam64 de un `cftools_id` **si el panel ya lo aprendió**; si no, `""`.

        No hace ninguna consulta: la lista de whitelist no puede pedir un lookup
        inverso por entrada (BRIEF §4). Se aprende en cada `lookup` correcto.
        """
        with self._lock:
            return str(self._reverse.get(str(cftools_id or ""), "") or "")


def copy_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copia superficial de filas cacheadas: quien las recibe no muta la caché."""
    return [dict(row) for row in rows if isinstance(row, dict)]


def _found(value: Any) -> str:
    """`cftools_id` cacheado; un `None` cacheado es el 404 de CFTools."""
    if value is None:
        raise CftoolsError(404, DETAIL_UNKNOWN)
    return str(value)


def profile_url(cftools_id: str) -> str:
    """URL pública del perfil. El formato es la hipótesis de `CFTOOLS_PROFILE_URL`."""
    return CFTOOLS_PROFILE_URL.format(cftools_id=cftools_id)


# -- piezas de las respuestas (tolerantes: CFTools puede cambiar) -------------


def _quote(value: Any) -> str:
    """Trozo de URL seguro (`quote(..., safe='')`)."""
    return urllib.parse.quote(str(value or ""), safe="")


def _token_expired(status: int, body: Mapping[str, Any]) -> bool:
    """¿El token ya no vale? 401 o `403 expired-token` (BRIEF § Robustez)."""
    if status == 401:
        return True
    return status == 403 and str(body.get("error") or "") == "expired-token"


def _error_code(body: Mapping[str, Any]) -> str:
    """Código de error de CFTools si es de la lista segura; si no, `\"\"`."""
    code = str(body.get("error") or "").strip()
    return code if code in _SAFE_ERROR_CODES else ""


def _rejected(action: str, response: Response) -> CftoolsError:
    """CFTools rechazó una petición: 502 con un `detail` seguro (sin eco libre).

    Un 5xx (o un código inesperado) es un fallo de disponibilidad y el baneo
    puede caer al agente; un 4xx es un rechazo explícito y no cae (BRIEF §5).
    """
    status = int(response.status or 0)
    logger.warning("CFTools respondió HTTP %s en %s", status, action)
    code = _error_code(response.body)
    detail = f"CFTools rechazó {action}"
    if code:
        detail = f"{detail} ({code})"
    return CftoolsError(502, detail, retryable=status >= 500 or status == 0)


def _check_written(action: str, response: Response) -> None:
    """Una escritura vale con 200/204 y un 200 sin `status: false`.

    Un 200 con `{"status": false}` es un rechazo, no una escritura hecha
    (revisión de Neon, P2).
    """
    if response.status not in (200, 204):
        raise _rejected(action, response)
    if response.status == 200 and response.body.get("status") is False:
        raise _rejected(action, response)


def _remember(
    store: dict[Any, Any],
    key: Any,
    value: Any,
    now: float,
    expires: float | None = None,
) -> None:
    """Guarda `value` en una caché acotada a :data:`CACHE_MAX_ENTRIES`.

    Con `expires` la entrada es `(caducidad, valor)`: se purgan primero las
    caducadas y, si aún sobra, las que caducan antes. Sin `expires` (el
    `cftools_id -> steam64`) se descartan las más antiguas.
    """
    store[key] = value if expires is None else (expires, value)
    if len(store) <= CACHE_MAX_ENTRIES:
        return
    if expires is not None:
        for stale in [k for k, item in store.items() if item[0] <= now]:
            store.pop(stale, None)
    while len(store) > CACHE_MAX_ENTRIES:
        store.pop(next(iter(store)), None)


def _as_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def _as_float(value: Any) -> float:
    """Número finito; `NaN`, `Infinity` y lo que no es número valen `0.0` (P1-5)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _as_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _now_iso() -> str:
    """Instante actual en ISO 8601 UTC con `Z` (el `cached_at` del contrato)."""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_iso(value: Any) -> str | None:
    """Marca de tiempo tal cual si es texto con contenido; si no, `None`."""
    text = _as_text(value)
    return text or None


def _table_of(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _items(body: Mapping[str, Any], key: str) -> tuple[list[Any], bool]:
    """Lista de una respuesta y si se cortó por el tope de entradas."""
    raw = body.get(key)
    if not isinstance(raw, list):
        return [], False
    if len(raw) > CFTOOLS_MAX_LIST_ENTRIES:
        return raw[:CFTOOLS_MAX_LIST_ENTRIES], True
    return raw, False


def _bans_items(body: Mapping[str, Any]) -> tuple[list[Any], bool]:
    """Lista de baneos de una respuesta, bajo `bans` o bajo `entries`.

    Un 200 sin lista (o con otra cosa) **no** significa «no hay baneos»: no se
    sabe nada y es un 502 (revisión de Neon, P1-1).
    """
    for key in ("bans", "entries"):
        raw = body.get(key)
        if isinstance(raw, list):
            if len(raw) > CFTOOLS_MAX_LIST_ENTRIES:
                return raw[:CFTOOLS_MAX_LIST_ENTRIES], True
            return raw, False
    logger.warning("CFTools devolvió una lista de baneos sin `bans` ni `entries`")
    raise CftoolsError(502, DETAIL_FAILED, retryable=False)


def _epoch_of(value: Any) -> float | None:
    """Instante de un ISO 8601 (con o sin `Z`); `None` si no se puede leer."""
    text = _as_text(value)
    if not text:
        return None
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        moment = dt.datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)
    try:
        return moment.timestamp()
    except (OSError, OverflowError, ValueError):
        return None


# -- jugador -----------------------------------------------------------------


def stats_of(body: Mapping[str, Any], cftools_id: str) -> dict[str, Any] | None:
    """Estadísticas del jugador con la forma del contrato (BRIEF §1).

    La respuesta de `player_v2` trae el jugador **bajo su `cftools_id`**; si esa
    clave no está, no hay jugador: otra clave (un objeto de error, las
    estadísticas de otro `cftools_id`) no son las de este jugador (revisión de
    Neon, P2).
    """
    node = body.get(cftools_id)
    if not isinstance(node, dict):
        return None
    omega = _table_of(node.get("omega"))
    dayz = _table_of(_table_of(node.get("game")).get("dayz"))
    kills = _table_of(dayz.get("kills"))
    shots = _table_of(dayz.get("shots"))
    weapons: list[dict[str, Any]] = []
    zones: dict[str, int] = {}
    for name, raw in _table_of(dayz.get("weapons")).items():
        weapon = _table_of(raw)
        if not weapon or not isinstance(name, str):
            continue
        weapons.append(
            {
                "name": name,
                "kills": _as_int(weapon.get("kills")),
                "hits": _as_int(weapon.get("hits")),
                "damage": _as_float(weapon.get("damage")),
                "longest_kill_m": _as_float(weapon.get("longest_kill")),
            }
        )
        for zone, hits in _table_of(weapon.get("zones")).items():
            key = str(zone or "").strip()
            if key:
                zones[key] = zones.get(key, 0) + _as_int(hits)
    if not zones:
        # Sin zonas por arma se usa el agregado que ya calcula CFTools.
        for zone, hits in _table_of(dayz.get("zones")).items():
            key = str(zone or "").strip()
            if key:
                zones[key] = _as_int(hits)
    weapons.sort(key=lambda item: (-int(item["kills"]), str(item["name"])))
    names = omega.get("name_history")
    return {
        "playtime_s": _as_int(omega.get("playtime")),
        "sessions": _as_int(omega.get("sessions")),
        "first_seen": _as_iso(node.get("created_at")),
        "last_seen": _as_iso(node.get("updated_at")),
        "names": [_as_text(item) for item in names if _as_text(item)]
        if isinstance(names, list)
        else [],
        "kills": {
            "players": _as_int(kills.get("players")),
            "infected": _as_int(kills.get("infected")),
            "animals": _as_int(kills.get("animals")),
            "ai": _as_int(kills.get("ai")),
        },
        "deaths": {
            "total": _as_int(dayz.get("deaths")),
            "environment": _as_int(dayz.get("environment_deaths")),
            "explosion": _as_int(dayz.get("explosion_deaths")),
            "infected": _as_int(dayz.get("infected_deaths")),
        },
        "suicides": _as_int(dayz.get("suicides")),
        "kdratio": _as_float(dayz.get("kdratio")),
        "longest_kill_m": _as_float(dayz.get("longest_kill")),
        "longest_shot_m": _as_float(dayz.get("longest_shot")),
        "shots": {
            "fired": _as_int(shots.get("fired")),
            "hit": _as_int(shots.get("hit")),
            "hit_players": _as_int(shots.get("hit_players")),
            "hit_infected": _as_int(shots.get("hit_infected")),
            "hit_animals": _as_int(shots.get("hit_animals")),
            "hit_vehicles": _as_int(shots.get("hit_vehicles")),
        },
        "distance_m": _as_float(dayz.get("distance_traveled")),
        "weapons": weapons[:15],
        "zones": dict(sorted(zones.items())),
    }


def leaderboard_rows(body: Mapping[str, Any], limit: int) -> list[dict[str, Any]]:
    """Filas del ranking sin `cftools_id` ni Steam64 (BRIEF §2)."""
    raw = body.get("leaderboard")
    if not isinstance(raw, list):
        return []
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(raw[: max(0, int(limit))], start=1):
        entry = _table_of(item)
        if not entry:
            continue
        rows.append(
            {
                "rank": _as_int(entry.get("rank")) or index,
                "name": _as_text(entry.get("latest_name")),
                "kills": _as_int(entry.get("kills")),
                "deaths": _as_int(entry.get("deaths")),
                "kdratio": _as_float(entry.get("kdratio")),
                "playtime_s": _as_int(entry.get("playtime")),
                "longest_kill_m": _as_float(entry.get("longest_kill")),
                "longest_shot_m": _as_float(entry.get("longest_shot")),
                "suicides": _as_int(entry.get("suicides")),
            }
        )
    return rows


def _gametime(value: Any) -> str | None:
    """`gametime` como HH:MM; acepta `HH:MM[:SS]` o segundos."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            # `Infinity`/`NaN` no son una hora: `int()` lanzaría (P1-5).
            return None
        total = max(0, int(value)) % 86400
        return f"{total // 3600:02d}:{(total % 3600) // 60:02d}"
    text = _as_text(value)
    if not text:
        return None
    if re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", text):
        hours, minutes = text.split(":")[:2]
        return f"{int(hours):02d}:{int(minutes):02d}"
    return text


def info_of(body: Mapping[str, Any]) -> dict[str, Any]:
    """`uptime_s`, `gametime` y `next_restart_utc` de `GET /v1/server/{id}/info`."""
    runtime = _table_of(
        _table_of(_table_of(body.get("server")).get("gameserver")).get("runtime")
    )
    schedule = _table_of(runtime.get("restart_schedule"))
    upcoming = _table_of(schedule.get("next"))
    uptime = runtime.get("uptime")
    return {
        "uptime_s": _as_int(uptime) if uptime is not None else None,
        "gametime": _gametime(runtime.get("gametime")),
        "next_restart_utc": _as_iso(upcoming.get("utc")),
    }


# -- listas ------------------------------------------------------------------


def entry_of(raw: Any) -> dict[str, Any] | None:
    """Entrada de whitelist/cola con la forma del contrato; `None` si no vale."""
    item = _table_of(raw)
    if not item:
        return None
    user = _table_of(item.get("user"))
    cftools_id = _as_text(user.get("cftools_id"))
    if not cftools_id:
        return None
    meta = _table_of(item.get("meta"))
    return {
        "cftools_id": cftools_id,
        "comment": _as_text(meta.get("comment")),
        "expires_at": _as_iso(meta.get("expiration")),
        "created_at": _as_iso(item.get("created_at")),
        "from_api": meta.get("from_api") is True,
    }


def ban_row(raw: Any) -> dict[str, Any] | None:
    """Un ban normalizado e **interno** (lleva `identifier` para poder filtrar).

    Forma real sin medir (el GET da 500 hoy): por eso se aceptan
    `ban_id`/`id`/`uuid`, `expires_at`/`expiration` y `identifier`/`cftools_id`
    —este último también bajo `user`, que es donde lo pone CFTools en las
    listas—. Sin identificador de ban válido (`BAN_ID_RE`) no hay fila: sin él
    no se puede desbanear, y uno con `?`, `#` o `..` alteraría la URL del
    cliente (revisión de Neon, P1-6).
    """
    item = _table_of(raw)
    if not item:
        return None
    ban_id = (
        _as_text(item.get("ban_id"))
        or _as_text(item.get("id"))
        or _as_text(item.get("uuid"))
    )
    if not BAN_ID_RE.fullmatch(ban_id):
        return None
    expires_at = _as_iso(item.get("expires_at")) or _as_iso(item.get("expiration"))
    active = _row_active(item, expires_at)
    user = _table_of(item.get("user"))
    return {
        "ban_id": ban_id,
        "identifier": (
            _as_text(item.get("identifier"))
            or _as_text(item.get("cftools_id"))
            or _as_text(user.get("cftools_id"))
        ),
        "reason": _as_text(item.get("reason")),
        "expires_at": expires_at,
        "created_at": _as_iso(item.get("created_at")),
        "active": active,
    }


def _row_active(item: Mapping[str, Any], expires_at: Any) -> bool:
    """¿Sigue vivo el ban? Un `status` revocado o caducado manda sobre las fechas.

    `active` explícito de CFTools se respeta; si no viene, se mira `status`
    (`Ban.REVOKED`/`REVOKED`/`EXPIRED`) y, por último, la caducidad (P1-6).
    """
    status = _as_text(item.get("status")).lower()
    if "revok" in status or "expir" in status:
        return False
    active = item.get("active")
    if isinstance(active, bool):
        return active
    if "active" in status or status in ("valid", "on"):
        return True
    return _active(expires_at)


def _active(expires_at: Any) -> bool:
    """¿Sigue vivo? Sin fecha es permanente; una fecha ilegible no niega el ban."""
    if expires_at is None:
        return True
    moment = _epoch_of(expires_at)
    if moment is None:
        return True
    return moment > dt.datetime.now(dt.timezone.utc).timestamp()
