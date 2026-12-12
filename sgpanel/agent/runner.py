"""Bucles del agente: publicación de snapshots y long-poll de órdenes.

Contrato (`docs/AGENT-PROTOCOL.md` §Agent behaviour):

- Dos bucles: publicar cada `publish_seconds` y sondear órdenes.
- Errores de red y 5xx: backoff exponencial de 1 s hasta 60 s, reintentando
  siempre.
- 401/403: un error en el log y reintento cada 60 s (un token malo no machaca
  el central).
- El token va en `Authorization: Bearer …` y nunca se escribe en el log.

La red se hace con `urllib` de la stdlib (`httpx` es solo una dependencia de
test en `pyproject.toml`; aquí no se añade ninguna). El transporte es
inyectable: los tests sustituyen `UrllibTransport` por un central falso y
también el `sleep`, sin abrir sockets ni esperar de verdad.
"""

from __future__ import annotations

import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .commands import CommandExecutor
from .config import AgentConfig
from .snapshot import SnapshotBuilder, iso_z

logger = logging.getLogger("sgpanel.agent")

#: `wait` del long poll: el máximo que admite el contrato (25 s).
COMMAND_WAIT_SECONDS = 25

#: Holgura sobre `wait` para el timeout del socket.
COMMAND_HTTP_TIMEOUT = float(COMMAND_WAIT_SECONDS) + 15.0

#: Timeout de los envíos (snapshot y resultados).
POST_HTTP_TIMEOUT = 30.0

#: Reintento fijo cuando el central rechaza el token.
UNAUTHORIZED_RETRY_SECONDS = 60.0

#: Backoff máximo.
MAX_BACKOFF_SECONDS = 60.0

#: Suelo tras una respuesta de long-poll vacía (solo protege de un central que
#: ignore `wait` y conteste al instante; con un central correcto no se aplica).
EMPTY_POLL_FLOOR_SECONDS = 0.5


def backoff_seconds(failures: int) -> float:
    """Backoff exponencial: 1, 2, 4, 8, 16, 32, 60, 60… (segundos)."""
    return min(MAX_BACKOFF_SECONDS, float(2 ** max(0, int(failures))))


class TransportError(Exception):
    """Fallo de red al hablar con el central (sin token en el mensaje)."""


@dataclass
class HttpResponse:
    """Respuesta HTTP mínima: estado y cuerpo."""

    status: int
    body: bytes

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8")) if self.body else None
        except (UnicodeDecodeError, ValueError):
            return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """No sigue **ningún** 3xx (mismo criterio que `names._NoRedirect`).

    Devolver ``None`` de ``redirect_request`` hace que ``urllib`` no siga la
    redirección y lance ``HTTPError`` con el código 3xx: el `Authorization` con
    el token del agente jamás se reenvía a otro origen ni a `http://`, y el
    cuerpo de un destino redirigido nunca se ejecuta como órdenes.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_opener() -> urllib.request.OpenerDirector:
    """Opener con TLS verificado, sin redirecciones y sin proxy del sistema."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _NoRedirect(),
    )


class UrllibTransport:
    """Transporte HTTP con `urllib` (TLS verificado, sin dependencias)."""

    def __init__(self) -> None:
        self._opener = _build_opener()

    def request(
        self,
        method: str,
        url: str,
        *,
        token: str,
        body: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        timeout: float = POST_HTTP_TIMEOUT,
    ) -> HttpResponse:
        target = url
        if params:
            target = f"{url}?{urllib.parse.urlencode(params)}"
        data = None
        headers = {"Authorization": f"Bearer {token}", "User-Agent": "sgpanel-agent"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(target, data=data, headers=headers, method=method)
        try:
            # Opener propio: 3xx = error (no se sigue ni se reenvía el token) y
            # sin proxy del sistema (`ProxyHandler({})`).
            with self._opener.open(request, timeout=timeout) as response:
                return HttpResponse(int(response.status), response.read())
        except urllib.error.HTTPError as exc:
            # El central respondió con 4xx/5xx: es una respuesta, no un corte.
            try:
                payload = exc.read()
            except Exception:  # noqa: BLE001 - el estado es lo que importa
                payload = b""
            return HttpResponse(int(exc.code), payload)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            reason = getattr(exc, "reason", exc)
            raise TransportError(str(reason)) from exc


class AgentStatus:
    """Estado que sirve `GET /healthz`: última publicación y último error."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock if clock is not None else time.time
        self._lock = threading.Lock()
        self._last_publish: str | None = None
        self._last_error: str | None = None

    def published(self) -> None:
        with self._lock:
            self._last_publish = iso_z(self._clock())
            self._last_error = None

    def failed(self, text: str) -> None:
        with self._lock:
            self._last_error = text

    def as_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "last_publish": self._last_publish,
                "last_error": self._last_error,
            }


class AgentRunner:
    """Los dos bucles del agente, con estado y backoff inyectables."""

    def __init__(
        self,
        cfg,
        agent: AgentConfig,
        panel,
        *,
        transport: Any | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        builder: SnapshotBuilder | None = None,
        executor: CommandExecutor | None = None,
    ) -> None:
        self.cfg = cfg
        self.agent = agent
        self.panel = panel
        self.transport = transport if transport is not None else UrllibTransport()
        self.clock = clock if clock is not None else time.time
        self.status = AgentStatus(self.clock)
        self.builder = builder if builder is not None else SnapshotBuilder(clock=self.clock)
        self.executor = executor if executor is not None else CommandExecutor(cfg, clock=self.clock)
        # Cursor de eventos que el central confirmó (o el local si no dijo nada).
        self.events_cursor: str | None = None
        self._pending_results: list[dict[str, Any]] = []
        self._failures = 0
        self._unauthorized = False
        self._stop = threading.Event()
        self._sleep = sleep if sleep is not None else self._wait
        self._threads: list[threading.Thread] = []

    # -- utilidades -------------------------------------------------------
    def _wait(self, seconds: float) -> None:
        """Espera interrumpible: `stop()` no espera a que pasen 60 s."""
        self._stop.wait(max(0.0, float(seconds)))

    def _record_error(self, text: str) -> None:
        # Cinturón y tirantes: ningún camino puede dejar el token en el log ni
        # en `/healthz`, aunque el transporte lo arrastrase en un mensaje.
        token = self.agent.token
        if token and token in text:
            text = text.replace(token, "***")
        self.status.failed(text)
        logger.warning("%s", text)

    def _unauthorized_response(self, status: int) -> None:
        self._unauthorized = True
        message = f"central rechazó el token (HTTP {status})"
        self._record_error(message)
        logger.error("%s: reintento cada %.0f s", message, UNAUTHORIZED_RETRY_SECONDS)

    # -- snapshot ---------------------------------------------------------
    def publish_once(self) -> bool:
        """Un snapshot. True si el central lo aceptó (2xx)."""
        body = self.builder.build(self.panel, self.agent, after=self.events_cursor)
        try:
            response = self.transport.request(
                "POST",
                self.agent.snapshot_url,
                token=self.agent.token,
                body=body,
                timeout=POST_HTTP_TIMEOUT,
            )
        except TransportError as exc:
            self._record_error(f"red al publicar: {exc}")
            return False
        if response.status in (401, 403):
            self._unauthorized_response(response.status)
            return False
        if not 200 <= response.status < 300:
            self._record_error(f"central respondió HTTP {response.status} al snapshot")
            return False
        self._unauthorized = False
        self._failures = 0
        data = response.json()
        cursor = data.get("events_cursor") if isinstance(data, dict) else None
        # Contrato: el siguiente `events.after` sale de `events_cursor`; si el
        # central no lo manda, se usa el cursor local del propio snapshot.
        self.events_cursor = cursor if isinstance(cursor, str) and cursor else body["events"]["cursor"]
        self.status.published()
        return True

    def publish_cycle(self) -> float:
        """Un intento de publicación; devuelve la espera antes del siguiente."""
        if self.publish_once():
            return float(self.agent.publish_seconds)
        if self._unauthorized:
            return UNAUTHORIZED_RETRY_SECONDS
        self._failures += 1
        return backoff_seconds(self._failures - 1)

    def publish_forever(self) -> None:
        while not self._stop.is_set():
            try:
                delay = self.publish_cycle()
            except Exception as exc:  # noqa: BLE001 - un fallo local no para el bucle
                self._record_error(f"error inesperado al publicar: {exc}")
                self._failures += 1
                delay = self._failure_delay()
            if self._stop.is_set():
                break
            self._sleep(delay)

    # -- órdenes ----------------------------------------------------------
    def flush_results(self) -> bool:
        """Envía los resultados pendientes. True si el central los aceptó."""
        if not self._pending_results:
            return True
        payload = {"server_id": self.agent.server_id, "results": list(self._pending_results)}
        try:
            response = self.transport.request(
                "POST",
                self.agent.results_url,
                token=self.agent.token,
                body=payload,
                timeout=POST_HTTP_TIMEOUT,
            )
        except TransportError as exc:
            self._record_error(f"red al enviar resultados: {exc}")
            return False
        if response.status in (401, 403):
            self._unauthorized_response(response.status)
            return False
        if not 200 <= response.status < 300:
            self._record_error(f"central respondió HTTP {response.status} a los resultados")
            return False
        self._pending_results.clear()
        return True

    def _fetch_commands(self) -> list[Any] | None:
        """Long poll. None = el central contestó un error ya registrado."""
        response = self.transport.request(
            "GET",
            self.agent.commands_url,
            token=self.agent.token,
            params={"server_id": self.agent.server_id, "wait": str(COMMAND_WAIT_SECONDS)},
            timeout=COMMAND_HTTP_TIMEOUT,
        )
        if response.status in (401, 403):
            self._unauthorized_response(response.status)
            return None
        if not 200 <= response.status < 300:
            self._record_error(f"central respondió HTTP {response.status} a las órdenes")
            return None
        data = response.json()
        commands = data.get("commands") if isinstance(data, dict) else None
        if not isinstance(commands, list):
            self._record_error("respuesta de órdenes mal formada (falta la lista `commands`)")
            return None
        self._unauthorized = False
        return commands

    def _failure_delay(self) -> float:
        if self._unauthorized:
            return UNAUTHORIZED_RETRY_SECONDS
        return backoff_seconds(self._failures - 1)

    def poll_once(self) -> list[dict[str, Any]]:
        """Un long-poll completo: pide, ejecuta y envía los resultados.

        Devuelve los resultados ejecutados (vacío si no hubo órdenes). Los
        resultados que no se puedan enviar quedan pendientes y se reintentan en
        el ciclo siguiente sin volver a ejecutar la orden.
        """
        commands = self._fetch_commands()
        if not commands:
            return []
        results = [self.executor.handle(command) for command in commands]
        self._pending_results.extend(results)
        self.flush_results()
        return results

    def poll_cycle(self) -> float:
        """Un ciclo de órdenes; devuelve la espera antes del siguiente."""
        # 1) Resultados de una entrega anterior que no llegaron al central.
        if self._pending_results:
            if self.flush_results():
                self._failures = 0
            else:
                self._failures += 1
                return self._failure_delay()
        # 2) Long poll.
        try:
            commands = self._fetch_commands()
        except TransportError as exc:
            self._record_error(f"red al sondear órdenes: {exc}")
            commands = None
        if commands is None:
            self._failures += 1
            return self._failure_delay()
        if not commands:
            self._failures = 0
            # El central ha aguantado `wait`; el suelo solo amortigua un
            # central que conteste vacío al instante e ignore el long poll.
            return EMPTY_POLL_FLOOR_SECONDS
        # 3) Ejecutar y enviar; si el envío falla, los resultados quedan
        #    pendientes y el próximo ciclo reintenta el POST (sin reejecutar).
        results = [self.executor.handle(command) for command in commands]
        self._pending_results.extend(results)
        if not self.flush_results():
            self._failures += 1
            return self._failure_delay()
        self._failures = 0
        return 0.0

    def poll_forever(self) -> None:
        while not self._stop.is_set():
            try:
                delay = self.poll_cycle()
            except Exception as exc:  # noqa: BLE001 - un fallo local no para el bucle
                self._record_error(f"error inesperado al sondear órdenes: {exc}")
                self._failures += 1
                delay = self._failure_delay()
            if self._stop.is_set():
                break
            self._sleep(delay)

    # -- ciclo de vida ----------------------------------------------------
    def start(self) -> None:
        """Arranca los dos bucles en hilos demonio (una sola vez)."""
        if self._threads:
            return
        self._stop.clear()
        for target, name in (
            (self.publish_forever, "sgpanel-agent-publish"),
            (self.poll_forever, "sgpanel-agent-poll"),
        ):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        """Señala la parada y espera un poco a los hilos (son demonio)."""
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=2.0)
        self._threads.clear()
