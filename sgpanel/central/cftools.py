"""Enlace al perfil de CFTools de un jugador (BRIEF v2.1 §2).

El central pregunta a la API de datos de CFTools, la que usa el dueño:

- ``POST https://data.cftools.cloud/v1/auth/register`` con
  ``{"application_id": …, "secret": …}`` → ``{"token": …}``;
- ``GET https://data.cftools.cloud/v1/users/lookup?identifier=<steam64>`` con
  ``Authorization: Bearer <token>`` → ``{"cftools_id": …}`` (404 si CFTools no
  conoce la cuenta).

y devuelve la URL pública del perfil de esa cuenta en la web de CFTools.

**Credenciales.** Salen **solo** de las variables de entorno que nombra
``[central.cftools]`` (``application_id_env`` / ``secret_env``): no se leen del
TOML, no se escriben en el log, no viajan en ninguna respuesta y no aparecen en
el texto de ningún error. Lo único que se registra es el código HTTP.

**Caché en memoria**, protegida por un ``threading.Lock``:

- el token se reutiliza hasta que una consulta devuelve 401; entonces se renueva
  **una vez** y la consulta se repite;
- ``steam64 -> cftools_id`` se guarda 24 h si se encontró y 1 h si dio 404 (un
  429 y un fallo no se cachean: se vuelven a preguntar);
- las peticiones simultáneas del **mismo** Steam64 comparten una sola consulta:
  el bloqueo global guarda un bloqueo por clave, y el que llega después espera
  a ese y lee el resultado de la caché.

**Cliente HTTP.** ``urllib`` con TLS verificado, sin proxies del sistema y sin
seguir redirecciones (el mismo opener que NexoBot: un 3xx no reenvía el Bearer),
``timeout`` de 10 s y cuerpo máximo de 64 KiB.

**Formato de la URL del perfil.** ``CFTOOLS_PROFILE_URL`` es una **hipótesis**
(la API de datos no publica la de la web): vive en una sola constante para
cambiarla en un sitio cuando el dueño la compruebe.
"""

from __future__ import annotations

import json
import logging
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

#: API de datos de CFTools (registro de la aplicación y consulta de cuentas).
CFTOOLS_REGISTER_URL = "https://data.cftools.cloud/v1/auth/register"
CFTOOLS_LOOKUP_URL = "https://data.cftools.cloud/v1/users/lookup"

#: `cftools_id`: 24 caracteres hexadecimales en minúsculas (ObjectId de Mongo).
CFTOOLS_ID_RE = re.compile(r"^[0-9a-f]{24}$")

#: Plazo de cada llamada a CFTools (BRIEF §2).
CFTOOLS_TIMEOUT_SECONDS = 10.0

#: Tope del cuerpo de una respuesta de CFTools (BRIEF §2).
CFTOOLS_MAX_BODY_BYTES = 64 * 1024

#: Cuánto se recuerda un acierto y un «no lo conoce» (BRIEF §2).
FOUND_TTL_SECONDS = 24 * 3600.0
MISSING_TTL_SECONDS = 3600.0

#: Textos de `detail` (seguros: no llevan datos internos).
DETAIL_UNKNOWN = "CFTools no conoce esta cuenta"
DETAIL_DISABLED = "CFTools no está configurado"
DETAIL_RATE_LIMITED = "CFTools limita las consultas, prueba en un minuto"
DETAIL_FAILED = "CFTools no respondió como se esperaba"


class CftoolsError(Exception):
    """Fallo controlado con su código HTTP y un `detail` sin datos internos."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = int(status_code)
        self.detail = str(detail)


@dataclass(frozen=True)
class Response:
    """Respuesta de CFTools ya interpretada: código y JSON (``{}`` si no lo hay)."""

    status: int
    body: dict[str, Any]


def _json_of(raw: bytes) -> dict[str, Any]:
    """Cuerpo JSON como tabla; ``{}`` si está vacío, roto o no es un objeto."""
    if not raw:
        return {}
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


class UrllibCftoolsTransport:
    """HTTP JSON a CFTools con `urllib`: sin proxies, sin redirecciones, TLS verificado."""

    def __init__(self) -> None:
        # Mismo opener que NexoBot (`sgpanel/central/nexobot.py`): el Bearer no
        # se reenvía a otro origen y los proxies del sistema no entran.
        self._opener = _build_opener()

    def post(
        self,
        url: str,
        payload: Mapping[str, Any],
        *,
        timeout: float = CFTOOLS_TIMEOUT_SECONDS,
    ) -> Response:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self._send(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            timeout=timeout,
            method="POST",
        )

    def get(
        self, url: str, *, token: str = "", timeout: float = CFTOOLS_TIMEOUT_SECONDS
    ) -> Response:
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return self._send(url, data=None, headers=headers, timeout=timeout, method="GET")

    def _send(
        self,
        url: str,
        *,
        data: bytes | None,
        headers: Mapping[str, str],
        timeout: float,
        method: str,
    ) -> Response:
        """Una petición; un 4xx/3xx vuelve como `Response`, un fallo de red lanza 502."""
        request = urllib.request.Request(
            url,
            data=data,
            headers={"User-Agent": "sgpanel-cftools", **headers},
            method=method,
        )
        try:
            with self._opener.open(request, timeout=float(timeout)) as response:
                status = int(getattr(response, "status", 200) or 200)
                raw = response.read(CFTOOLS_MAX_BODY_BYTES + 1)
        except urllib.error.HTTPError as exc:
            # Un 3xx también cae aquí (`_NoRedirect`): no se sigue ni se reenvía el Bearer.
            try:
                raw = exc.read(CFTOOLS_MAX_BODY_BYTES + 1)
            except Exception:  # noqa: BLE001 - sin cuerpo legible no hay nada que mirar
                raw = b""
            return Response(int(getattr(exc, "code", 0) or 0), _json_of(raw))
        except (urllib.error.URLError, OSError, TimeoutError):
            raise CftoolsError(502, DETAIL_FAILED) from None
        if 300 <= status < 400:  # defensa si un handler no lanzara el HTTPError
            raise CftoolsError(502, DETAIL_FAILED)
        if len(raw) > CFTOOLS_MAX_BODY_BYTES:
            raise CftoolsError(502, DETAIL_FAILED)
        return Response(status, _json_of(raw))


#: Centinela de «no está en la caché» (distinto de «cacheado: no lo conoce»).
_MISSING = object()


class CftoolsClient:
    """Consulta cacheada de `cftools_id` por Steam64, con un token reutilizado."""

    def __init__(
        self,
        config: CftoolsConfig,
        *,
        transport: Any | None = None,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.config = config
        #: Inyectable en tests (mismo patrón que `NexoBot.transport`).
        self.transport = transport if transport is not None else UrllibCftoolsTransport()
        self._env = env
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._token = ""
        self._cache: dict[str, tuple[float, str | None]] = {}

    # -- configuración -----------------------------------------------------
    def _variable(self, name: str) -> str:
        """Valor de la variable de entorno, sin espacios; `""` si no está."""
        env = self._env if self._env is not None else os.environ
        try:
            return str(env.get(name, "") or "").strip()
        except Exception:  # noqa: BLE001 - un entorno raro no rompe la ruta
            return ""

    @property
    def configured(self) -> bool:
        """¿Está activado en el TOML **y** tiene las dos variables de entorno?"""
        return bool(self.config.enabled) and bool(
            self._variable(self.config.application_id_env)
        ) and bool(self._variable(self.config.secret_env))

    # -- consulta ----------------------------------------------------------
    def lookup(self, steam64: str) -> str:
        """`cftools_id` de ese Steam64 (caché de 24 h). Lanza `CftoolsError`.

        Errores: 400 Steam64 inválido, 404 CFTools no lo conoce, 502 CFTools
        falló o devolvió algo raro, 503 desactivado / sin credenciales / 429.
        """
        steam = str(steam64 or "").strip()
        if not STEAM64_RE.fullmatch(steam):
            raise CftoolsError(400, "Steam64 inválido")
        if not self.configured:
            raise CftoolsError(503, DETAIL_DISABLED)

        cached = self._cached(steam)
        if cached is not _MISSING:
            return _found(cached)

        key_lock = self._key_lock(steam)
        with key_lock:
            # Otra petición del mismo Steam64 pudo resolverlo mientras esperábamos.
            cached = self._cached(steam)
            if cached is not _MISSING:
                self._forget(steam, key_lock)
                return _found(cached)
            try:
                cftools_id = self._fetch(steam)
            except BaseException:
                self._forget(steam, key_lock)
                raise
            with self._lock:
                ttl = FOUND_TTL_SECONDS if cftools_id else MISSING_TTL_SECONDS
                self._cache[steam] = (float(self._clock()) + ttl, cftools_id)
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
        """Consulta de verdad: token cacheado, 401 → renovar **una** vez."""
        status, body = self._lookup(steam, self._token_now())
        if status == 401:
            status, body = self._lookup(steam, self._renew_token())
        if status == 200:
            value = body.get("cftools_id")
            if not isinstance(value, str) or not CFTOOLS_ID_RE.match(value):
                logger.warning("CFTools devolvió un cftools_id con una forma inesperada")
                raise CftoolsError(502, DETAIL_FAILED)
            return value
        if status == 404:
            return None
        if status == 429:
            raise CftoolsError(503, DETAIL_RATE_LIMITED)
        logger.warning("CFTools respondió HTTP %s en la consulta de una cuenta", status)
        raise CftoolsError(502, DETAIL_FAILED)

    def _lookup(self, steam: str, token: str) -> tuple[int, dict[str, Any]]:
        url = f"{CFTOOLS_LOOKUP_URL}?identifier={urllib.parse.quote(steam, safe='')}"
        response = self.transport.get(url, token=token)
        status = int(getattr(response, "status", 0) or 0)
        body = getattr(response, "body", None)
        return status, body if isinstance(body, dict) else {}

    def _token_now(self) -> str:
        with self._lock:
            if self._token:
                return self._token
        return self._renew_token()

    def _renew_token(self) -> str:
        """Registra la aplicación y guarda el token. Nunca registra las credenciales."""
        application_id = self._variable(self.config.application_id_env)
        secret = self._variable(self.config.secret_env)
        if not application_id or not secret:
            raise CftoolsError(503, DETAIL_DISABLED)
        try:
            response = self.transport.post(
                CFTOOLS_REGISTER_URL,
                {"application_id": application_id, "secret": secret},
            )
        except CftoolsError:
            raise
        except Exception:  # noqa: BLE001 - un transporte raro no filtra nada
            logger.warning("CFTools falló al registrar la aplicación")
            raise CftoolsError(502, DETAIL_FAILED) from None
        status = int(getattr(response, "status", 0) or 0)
        body = getattr(response, "body", None)
        token = body.get("token") if isinstance(body, dict) and status == 200 else None
        if not isinstance(token, str) or not token.strip():
            logger.warning("CFTools no dio token al registrar la aplicación (HTTP %s)", status)
            raise CftoolsError(502, DETAIL_FAILED)
        with self._lock:
            self._token = token.strip()
            return self._token


def _found(value: Any) -> str:
    """`cftools_id` cacheado; un `None` cacheado es el 404 de CFTools."""
    if value is None:
        raise CftoolsError(404, DETAIL_UNKNOWN)
    return str(value)


def profile_url(cftools_id: str) -> str:
    """URL pública del perfil. El formato es la hipótesis de `CFTOOLS_PROFILE_URL`."""
    return CFTOOLS_PROFILE_URL.format(cftools_id=cftools_id)
