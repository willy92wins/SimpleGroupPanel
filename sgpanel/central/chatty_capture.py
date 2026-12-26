"""Captura de Twitch: IRC (chat y presencia) y Helix (lista completa).

PLAN-BASE §2 y §6, con el arbitraje de PLAN-FINAL:

| modo        | cuándo                                                   | qué da |
|-------------|----------------------------------------------------------|--------|
| `helix`     | hay una cuenta `ok` y es broadcaster o moderadora        | lista completa de logueados con el chat conectado (paginada, con retraso) |
| `irc`       | sin cuenta válida para ese canal (sala ≤ 1000)            | JOIN/PART y la lista 353 al entrar |
| `chat_only` | sala > 1000 (no llegan JOIN/PART ni 353)                  | solo quien escribe |
| `down`      | sin conexión                                              | nada; evento `capture_down` |

**Ninguna lista es «quién ve el directo»**: son cuentas de Twitch con el chat
conectado. Los anónimos y quien tenga el chat cerrado no aparecen, y toda
respuesta de presencia lo marca con `approximate: true`.

Los hilos son dos daemon (`sgpanel-chatty-irc` y `sgpanel-chatty-poll`) y solo
arrancan con `[central.chatty] enabled = true`. Las escrituras se agrupan en
una transacción cada 2 s; la conexión reconecta con backoff y respeta el ritmo
de JOIN de Twitch (≤ 1 cada 0,6 s, ≤ 20 cada 10 s).

Todo lo de red es inyectable (`irc_factory`, el transporte HTTP del cliente de
Twitch y `spawn`) para que los tests corran sin red.
"""

from __future__ import annotations

import logging
import random
import socket
import sqlite3
import ssl
import threading
import time
from collections import deque
from typing import Any, Callable, Iterable

from .. import names as names_mod
from .chatty import ChattyStore, iso, normalize_exact, parse_stamp
from .chatty_match import evaluate_alert
from .chatty_twitch import ChattyAccounts, TwitchError
from .config import ChattyConfig, CentralSpec

logger = logging.getLogger("sgpanel.chatty")

IRC_HOST = "irc.chat.twitch.tv"
IRC_PORT = 6697

#: Pasos de espera entre reconexiones (`[EXACT]` del plan); con jitter ±20 %.
BACKOFF_STEPS: tuple[float, ...] = (1, 2, 4, 8, 16, 32, 64, 128, 300)

#: Con la conexión estable este tiempo, el backoff vuelve al primer paso.
STABLE_RESET_SECONDS = 60.0

#: Un JOIN como mucho cada 0,6 s y 20 por ventana de 10 s (límite de Twitch).
JOIN_MIN_INTERVAL = 0.6
JOIN_WINDOW = 10.0
JOIN_WINDOW_MAX = 20

PING_INTERVAL = 60.0
DEAD_AFTER = 180.0

#: Vaciado de la cola de escrituras.
FLUSH_SECONDS = 2.0

#: Get Streams cada minuto; Get Chatters según `chatters_poll_seconds`.
STREAMS_POLL_SECONDS = 60.0

#: Comprobación de moderador en el servicio y validación de tokens.
ROLE_CHECK_SECONDS = 1800.0
VALIDATE_SECONDS = 3600.0

#: Muestra de espectadores (`kind=viewers`) cada 5 min.
VIEWERS_SAMPLE_SECONDS = 300.0

#: Presencias IRC sin confirmar tras una reconexión: se cierran a los 10 min.
UNCONFIRMED_SECONDS = 600.0

#: Sala grande: tras 366, 5 min sin JOIN/PART y 20 que escriben sin estar en la lista.
ROOM_QUIET_SECONDS = 300.0
ROOM_WRITERS = 20

#: Tope de la cola de escrituras en memoria (PLAN-BASE §6).
MAX_PENDING = 50_000

#: Reintentos tras una degradación en Helix. El primero es también lo máximo que
#: se espacian los sondeos mientras Twitch no contesta.
TOKEN_RETRY_SECONDS = 900.0
MOD_RETRY_SECONDS = 1800.0

#: Sondeos seguidos sin respuesta de Twitch con los que el canal baja a IRC.
HELIX_FAILURES = 3


# -- parser de IRC ----------------------------------------------------------


def _unescape(value: str) -> str:
    """Escapes de los tags de IRC (`\\s`, `\\n`, `\\r`, `\\:`, `\\\\`)."""
    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            nxt = value[index + 1]
            mapping = {"s": " ", "n": "\n", "r": "\r", ":": ";", "\\": "\\"}
            if nxt in mapping:
                out.append(mapping[nxt])
                index += 2
                continue
        out.append(char)
        index += 1
    return "".join(out)


def parse_irc_line(line: str) -> dict[str, Any] | None:
    """Una línea de IRC a `{tags, prefix, command, params, text, channel, login}`.

    Los `tags` llegan sin escapar (`display-name=Sr\\sGato` -> `Sr Gato`); el
    `channel` sale sin `#` y en minúsculas; el `text` es el último parámetro.
    """
    text = str(line or "").rstrip("\r\n")
    if not text:
        return None
    tags: dict[str, str] = {}
    if text.startswith("@"):
        raw, _, text = text.partition(" ")
        for item in raw[1:].split(";"):
            key, _, value = item.partition("=")
            if key:
                tags[key] = _unescape(value)
    prefix = ""
    if text.startswith(":"):
        prefix, _, text = text.partition(" ")
        prefix = prefix[1:]
    trailing: str | None = None
    if " :" in text:
        text, _, trailing = text.partition(" :")
    parts = text.split()
    command = parts[0].upper() if parts else ""
    params = parts[1:]
    if trailing is not None:
        params.append(trailing)
    channel = ""
    for param in params:
        if param.startswith("#"):
            channel = param[1:].lower()
            break
    login = prefix.split("!", 1)[0].split("@", 1)[0].lower() if prefix else ""
    return {
        "tags": tags,
        "prefix": prefix,
        "command": command,
        "params": params,
        "text": trailing or "",
        "channel": channel,
        "login": login,
    }


class IrcConnection:
    """Conexión TLS a `irc.chat.twitch.tv:6697` con lectura por líneas.

    La interfaz (`connect`, `send`, `read(timeout)`, `close`) es lo que inyectan
    los tests con un doble; `read` devuelve una línea o None si no hay nada.
    """

    def __init__(self, host: str = IRC_HOST, port: int = IRC_PORT, *, timeout: float = 10.0):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self._sock: Any = None
        self._buffer = b""

    def connect(self) -> None:
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        context = ssl.create_default_context()
        self._sock = context.wrap_socket(raw, server_hostname=self.host)
        self._sock.settimeout(0.5)
        self._buffer = b""

    def send(self, line: str) -> None:
        if self._sock is None:
            raise OSError("la conexión de IRC no está abierta")
        self._sock.sendall((str(line) + "\r\n").encode("utf-8"))

    def read(self, timeout: float = 0.5) -> str | None:
        if self._sock is None:
            return None
        if b"\r\n" in self._buffer:
            line, _, self._buffer = self._buffer.partition(b"\r\n")
            return line.decode("utf-8", errors="replace")
        self._sock.settimeout(max(0.01, float(timeout)))
        try:
            chunk = self._sock.recv(65536)
        except (socket.timeout, TimeoutError):
            return None
        except OSError:
            raise
        if not chunk:
            raise OSError("Twitch cerró la conexión")
        self._buffer += chunk
        if b"\r\n" in self._buffer:
            line, _, self._buffer = self._buffer.partition(b"\r\n")
            return line.decode("utf-8", errors="replace")
        return None

    def close(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


class ChattyService:
    """Captura de los canales seguidos: IRC siempre, Helix cuando hay cuenta."""

    def __init__(
        self,
        cfg: Any,
        spec: CentralSpec,
        store: ChattyStore,
        accounts: ChattyAccounts,
        *,
        clock: Callable[[], float] | None = None,
        irc_factory: Any | None = None,
        spawn: Callable[[Callable[[], None]], Any] | None = None,
        central: Any | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.cfg = cfg
        self.spec = spec
        self.config: ChattyConfig = spec.chatty
        self.store = store
        self.accounts = accounts
        self.central = central
        self._clock = clock if clock is not None else time.time
        self._irc_factory = irc_factory
        self._spawn = spawn
        self._rng = rng or random.Random()
        self._state: Any = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._started = False
        self._lock = threading.RLock()
        self._runtime: dict[int, dict[str, Any]] = {}
        self._channels: dict[int, dict[str, Any]] = {}
        self._by_login: dict[str, int] = {}
        self._irc: IrcConnection | None = None
        # Generación de credenciales con la que se registró la conexión: si
        # cambia (alta, borrado o rotación de token), toca reconectar.
        self._irc_generation = -1
        self._connected_at = 0.0
        self._last_rx = 0.0
        self._last_ping = 0.0
        self._backoff_index = 0
        self._next_connect = 0.0
        self._join_times: deque[float] = deque()
        self._join_queue: deque[str] = deque()
        self._pending: list[dict[str, Any]] = []
        self._drop_count = 0
        self._unconfirmed: dict[tuple[int, str], float] = {}
        self._last_streams = 0.0
        self._last_validate = 0.0
        self._last_sample: dict[int, float] = {}
        self._last_flush = 0.0
        self._notice = ""
        self.evaluated_at: float | None = None

    # -- ciclo de vida ---------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled)

    @property
    def running(self) -> bool:
        return self._started

    def bind(self, state: Any) -> None:
        """Estado de la app para leer los dobles de los tests (`chatty_*`)."""
        self._state = state
        http = getattr(state, "chatty_http", None)
        if http is not None:
            self.accounts.reconfigure(http=http)

    def _factory(self) -> Any:
        if self._irc_factory is not None:
            return self._irc_factory
        candidate = getattr(self._state, "chatty_irc_factory", None)
        if callable(candidate):
            return candidate
        return IrcConnection

    def _spawner(self) -> Callable[[Callable[[], None]], Any] | None:
        if self._spawn is not None:
            return self._spawn
        candidate = getattr(self._state, "chatty_spawn", None)
        return candidate if callable(candidate) else None

    def start(self) -> bool:
        """Arranca los dos hilos. Sin `enabled=true` no arranca nada."""
        if not self.enabled or self._started:
            return False
        self._stop.clear()
        self._started = True
        closed = self.store.close_dirty_on_startup()
        if closed:
            logger.info("Chatty: %d presencias de un cierre sucio se cierran", closed)
        self.store.seed_names()
        self._refresh_channels()
        self._notice = (
            "Chatty guarda chat y presencia de Twitch: revisa el Developer Agreement "
            "vigente y la retención"
        )
        logger.warning(self._notice)
        spawn = self._spawner()
        jobs: tuple[tuple[str, Callable[[], None]], ...] = (
            ("sgpanel-chatty-irc", self._irc_loop),
            ("sgpanel-chatty-poll", self._poll_loop),
        )
        if spawn is not None:
            for _name, job in jobs:
                spawn(job)
        else:
            for name, job in jobs:
                thread = threading.Thread(target=job, name=name, daemon=True)
                thread.start()
                self._threads.append(thread)
        return True

    def stop(self) -> None:
        """Para los hilos, cierra la conexión y las presencias (apagado limpio)."""
        if not self._started:
            return
        self._stop.set()
        for thread in self._threads:
            thread.join(2.0)
        self._threads.clear()
        self._close_irc()
        now = float(self._clock())
        try:
            self.flush(now)
        except Exception:  # noqa: BLE001 - un apagado no puede fallar
            logger.exception("Chatty: no se pudo vaciar la cola al apagar")
        try:
            self.store.close_all_presences(at=now)
        except Exception:  # noqa: BLE001
            logger.exception("Chatty: no se pudieron cerrar las presencias al apagar")
        self._started = False

    def _irc_loop(self) -> None:
        while not self._stop.wait(0.1):
            try:
                self._irc_step(float(self._clock()))
            except Exception:  # noqa: BLE001 - el hilo no puede morir
                logger.exception("Chatty: fallo en el bucle de IRC")
                try:
                    self._schedule_reconnect(float(self._clock()))
                except Exception:  # noqa: BLE001 - ni al reconectar
                    logger.exception("Chatty: no se pudo programar la reconexión")
                    self._next_connect = float(self._clock())

    def _poll_loop(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.poll_once(float(self._clock()))
            except Exception:  # noqa: BLE001
                logger.exception("Chatty: fallo en el bucle de sondeo")

    # -- estado por canal ------------------------------------------------
    def _refresh_channels(self) -> None:
        """Cache de canales activos (evita una consulta por cada mensaje).

        Se cambia de golpe: quien la mira sin el cerrojo no la ve a medio llenar.
        """
        with self._lock:
            channels = {int(channel["id"]): channel for channel in self.store.channels(enabled_only=True)}
            self._by_login = {str(channel["login"]): channel_id for channel_id, channel in channels.items()}
            self._channels = channels

    def refresh(self) -> None:
        """Relee los canales (lo llaman las rutas al añadir, quitar o cambiar)."""
        before = self._by_login
        self._refresh_channels()
        for login in before.keys() - self._by_login.keys():
            # Si no se sale de la sala, Twitch sigue mandando lo que se dice en ella. Y si el canal vuelve, empieza de cero.
            self._send(f"PART #{login}")
            self._runtime.pop(before[login], None)
        if self._irc is not None:
            for login, channel_id in self._by_login.items():
                self._rt(channel_id)["connected"] = True
                if login not in self._join_queue:
                    self._join_queue.append(login)

    def _rt(self, channel_id: int) -> dict[str, Any]:
        return self._runtime.setdefault(
            int(channel_id),
            {
                "connected": False,
                "live": None,
                "viewer_count": None,
                "error": "",
                "chat_only": False,
                "joined": False,
                "last_join_seen": 0.0,
                "writers": set(),
                "absent": {},
                "last_chatters_poll": 0.0,
                "last_role_check": 0.0,
                "retry_after": 0.0,
                "degraded": "",
                "failures": 0,
                "chatters_complete": True,
            },
        )

    def mode_of(self, channel_id: int) -> str:
        """Modo de captura efectivo de ese canal ahora mismo."""
        channel = self._channels.get(int(channel_id))
        if channel is None:
            channel = self.store.channel(channel_id)
        if channel is None or not channel["enabled"]:
            return "down"
        rt = self._rt(channel_id)
        role = str((channel.get("account") or {}).get("role") or "")
        if (
            self.accounts.enabled
            and role in ("broadcaster", "moderator")
            and not rt["degraded"]
        ):
            # Con una cuenta que es broadcaster o moderadora, Get Chatters da la
            # lista completa aunque el IRC todavía esté reconectando. Mientras
            # el canal esté degradado (token inválido, ya no es moderadora), la
            # insignia y la captura son las de IRC.
            return "helix"
        if rt["chat_only"]:
            return "chat_only"
        if not rt["connected"] and self._started:
            return "down"
        return "irc"

    def live_of(self, channel_id: int) -> bool | None:
        return self._rt(channel_id)["live"]

    def channel_status(self, channel_id: int) -> dict[str, Any] | None:
        """El `status` del contrato (`Channel`) con lo que sabe el servicio."""
        channel = self.store.channel(channel_id)
        if channel is None:
            return None
        status = dict(channel["status"])
        mode = self.mode_of(channel_id)
        status["mode"] = mode
        rt = self._rt(channel_id)
        status["connected"] = bool(rt["connected"]) and channel["enabled"]
        status["live"] = rt["live"]
        status["viewer_count"] = rt["viewer_count"]
        status["error"] = rt["error"] if mode != "helix" else ""
        present = int(status.get("present") or 0)
        status["present"] = present
        count = rt["viewer_count"]
        status["coverage"] = (
            round(present / count, 4) if isinstance(count, int) and count > 0 else None
        )
        if not channel["enabled"]:
            status["mode"] = "down"
        return status

    def present_body(self, channel_id: int, *, q: str | None, limit: int, offset: int) -> dict[str, Any]:
        """`GET /api/chatty/channels/{id}/present` (siempre `approximate: true`)."""
        channel = self.store.channel(channel_id)
        if channel is None:
            return {}
        viewers, total = self.store.present(channel_id, q=q, limit=limit, offset=offset)
        rt = self._rt(channel_id)
        return {
            "channel_id": int(channel_id),
            "mode": self.mode_of(channel_id),
            "approximate": True,
            "live": rt["live"],
            "viewer_count": rt["viewer_count"],
            "as_of": float(self._clock()),
            "total": total,
            "viewers": viewers,
        }

    # -- cola de escrituras ----------------------------------------------
    def _queue_event(self, row: dict[str, Any]) -> None:
        with self._lock:
            if len(self._pending) >= MAX_PENDING:
                # Se tiran antes los JOIN/PART que los mensajes (PLAN-BASE §6).
                for index, item in enumerate(self._pending):
                    if item.get("kind") in ("join", "part"):
                        self._pending.pop(index)
                        break
                else:
                    self._pending.pop(0)
                self._drop_count += 1
            self._pending.append(row)

    def _requeue(self, rows: list[dict[str, Any]]) -> int:
        """Devuelve un lote a la **cabeza** de la cola sin pasar de `MAX_PENDING`.

        Si no cabe, se descartan antes los JOIN/PART (el 353 de la próxima
        entrada los reconstruye) y, si aun así sobra, lo más viejo. Se hace en
        **una** pasada lineal y con el lock tomado el mínimo tiempo posible: con
        la cola llena, el hilo de IRC está esperando para encolar (REVIEW-R2).
        Devuelve cuántas filas se descartaron.
        """
        if not rows:
            return 0
        with self._lock:
            merged = deque(rows)
            merged.extend(self._pending)
            excess = len(merged) - MAX_PENDING
            dropped = max(0, excess)
            if excess > 0:
                kept: deque[dict[str, Any]] = deque()
                removed = 0
                for item in merged:
                    if removed < excess and item.get("kind") in ("join", "part"):
                        removed += 1
                        continue
                    kept.append(item)
                # Lo que no se pudo tirar por JOIN/PART se tira por el principio
                # (lo más viejo del lote devuelto y de la cola).
                for _ in range(excess - removed):
                    kept.popleft()
                merged = kept
            self._pending = list(merged)
            self._drop_count += dropped
        return dropped

    def flush(self, now: float | None = None) -> int:
        """Vuelca la cola en **una** transacción (cada 2 s en el bucle).

        La cola se vacía antes de escribir, así que si la transacción falla el
        lote vuelve a la cola (con el tope de 50 000) y se reintenta en el
        siguiente ciclo: un fallo transitorio de SQLite no pierde mensajes.
        """
        moment = float(self._clock() if now is None else now)
        with self._lock:
            rows = self._pending
            self._pending = []
            drop = self._drop_count
            self._drop_count = 0
        if drop:
            for channel_id in list(self._by_login.values()):
                rows.append(
                    {
                        "channel_id": int(channel_id),
                        "at": moment,
                        "kind": "capture_degraded",
                        "extra": {"reason": "backlog", "dropped": int(drop)},
                        "source": "system",
                        "dedup": f"sys:backlog:{int(moment)}:{channel_id}",
                    }
                )
        if not rows:
            return 0
        try:
            return self.store.add_events(rows, now=moment)
        except sqlite3.Error as exc:
            # Sin commit no se escribió nada: el lote retirado se recupera.
            dropped = self._requeue(rows)
            logger.warning(
                "Chatty: falló el volcado de %d eventos (%s); vuelven a la cola%s",
                len(rows),
                type(exc).__name__,
                f" (descartadas {dropped})" if dropped else "",
            )
            return 0

    # -- conexión de IRC -------------------------------------------------
    def _close_irc(self) -> None:
        conn = self._irc
        self._irc = None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def backoff_delay(self) -> float:
        """Espera del intento actual; avanza al siguiente (jitter ±20 %)."""
        index = min(self._backoff_index, len(BACKOFF_STEPS) - 1)
        base = float(BACKOFF_STEPS[index])
        self._backoff_index = min(self._backoff_index + 1, len(BACKOFF_STEPS) - 1)
        return base * self._rng.uniform(0.8, 1.2)

    def _schedule_reconnect(self, now: float) -> None:
        """Cierra el socket y programa el reintento **antes** de tocar SQLite.

        Un fallo de SQLite al marcar las presencias pendientes no puede saltar
        fuera de `_irc_loop` y dejar el panel sin captura IRC: la reconexión ya
        está programada cuando se lee la lista de presencias, y ese error se
        queda aquí.

        Quedan pendientes de confirmar las presencias de IRC y también las de
        Helix de un canal que ya **no** está en modo `helix`: tras un 403 no hay
        sondeo que las cierre y, si no se marcan, siguen abiertas para siempre
        (REVIEW-R2, sonda g).
        """
        self._close_irc()
        with self._lock:
            for channel_id in list(self._runtime):
                rt = self._rt(channel_id)
                rt["connected"] = False
                rt["joined"] = False
        self._next_connect = float(now) + self.backoff_delay()
        try:
            rows = self.store.open_presence_rows()
        except sqlite3.Error:
            logger.exception("Chatty: no se pudieron marcar las presencias pendientes")
            return
        # Los canales que siguen en modo `helix` no se tocan: su lista es la
        # verdad y la ausencia en dos sondeos ya los cierra.
        helix_kept: set[int] = set()
        for row in rows:
            if "helix" not in str(row.get("sources") or ""):
                continue
            channel_id = int(row["channel_id"])
            if channel_id in helix_kept:
                continue
            if self.mode_of(channel_id) == "helix":
                helix_kept.add(channel_id)
        with self._lock:
            # Las presencias de IRC quedan «pendientes de confirmar»: si el 353
            # nuevo no las trae, se cierran a los 10 min.
            for row in rows:
                if int(row["channel_id"]) in helix_kept:
                    continue
                self._unconfirmed[(int(row["channel_id"]), str(row["user_login"]))] = now

    def _irc_step(self, now: float) -> None:
        if self._stop.is_set():
            return
        if self._irc is None:
            if now < self._next_connect:
                return
            self._connect(now)
            return
        # Las credenciales cambiaron (se autorizó, se borró o se rotó una
        # cuenta): la conexión actual usa otra identidad, así que se reconecta
        # ya, para mandar `PASS` o para dejar de usarla. Lo que ya esté en el
        # socket se procesa antes de cerrarlo: son mensajes recibidos que no
        # pueden perderse por la reconexión.
        if self._accounts_generation() != self._irc_generation:
            logger.info("Chatty: cambió la identidad de IRC, se reconecta")
            self._drain_irc(now)
            self._schedule_reconnect(now)
            self._next_connect = now
            return
        # 60 s de conexión estable devuelven el backoff a cero (PLAN-BASE §6).
        if self._backoff_index and now - self._connected_at >= STABLE_RESET_SECONDS:
            self._backoff_index = 0
        if now - self._last_ping >= PING_INTERVAL:
            self._send("PING :tmi.twitch.tv")
            self._last_ping = now
        for _ in range(200):
            if self._irc is None:
                return  # se ha cerrado al mandar el PING o por un RECONNECT, y ya está programado cuándo volver
            try:
                line = self._irc.read(0.2)
            except OSError as exc:
                logger.info("Chatty: conexión de IRC perdida (%s)", type(exc).__name__)
                self._schedule_reconnect(now)
                return
            if line is None:
                break
            self._last_rx = now
            self.handle_line(line, now)
        if now - self._last_rx > DEAD_AFTER:
            logger.warning("Chatty: 180 s sin datos, se reconecta")
            self._schedule_reconnect(now)
        self._pump_joins(now)

    def _drain_irc(self, now: float) -> None:
        """Procesa lo que ya llegó al socket antes de cerrarlo.

        Se usa al reconectar por un cambio de identidad o porque Twitch lo pide:
        los mensajes que el servidor ya entregó están en el socket y no pueden
        perderse por la reconexión (REVIEW-R2, P1). Si la conexión se rompe a
        mitad, se deja.
        """
        conn = self._irc
        if conn is None:
            return
        for _ in range(2000):
            try:
                line = conn.read(0.0)
            except OSError:
                break
            if line is None:
                break
            self._last_rx = now
            self.handle_line(line, now)
            if self._irc is not conn:
                # Una línea (p. ej. RECONNECT) ya cerró la conexión.
                break

    def _send(self, line: str) -> None:
        conn = self._irc
        if conn is None:
            return
        try:
            conn.send(line)
        except OSError:
            self._schedule_reconnect(float(self._clock()))

    def _connect(self, now: float) -> None:
        factory = self._factory()
        try:
            try:
                conn = factory(IRC_HOST, IRC_PORT)
            except TypeError:
                conn = factory()
            conn.connect()
        except Exception as exc:  # noqa: BLE001 - red: se reintenta con backoff
            logger.info("Chatty: no se pudo conectar (%s)", type(exc).__name__)
            self._next_connect = float(now) + self.backoff_delay()
            return
        self._irc = conn
        self._connected_at = float(now)
        self._last_rx = float(now)
        self._last_ping = float(now)
        self._register()
        with self._lock:
            for channel_id in self._by_login.values():
                rt = self._rt(channel_id)
                rt["connected"] = True
                rt["error"] = ""
                rt["joined"] = False
                rt["absent"].clear()
            for login in self._by_login:
                self._join_queue.append(login)

    def _register(self) -> None:
        """CAP REQ exacto y login: con token de cuenta o `justinfan` anónimo."""
        self._send("CAP REQ :twitch.tv/membership twitch.tv/tags twitch.tv/commands")
        account = None
        try:
            account = self.accounts.token_for_irc()
        except Exception:  # noqa: BLE001
            account = None
        if account is not None:
            login, token = account
            self._send(f"PASS oauth:{token}")
            self._send(f"NICK {login}")
        else:
            suffix = "".join(str(self._rng.randint(0, 9)) for _ in range(5))
            self._send(f"NICK justinfan{suffix}")
        # Con qué generación de credenciales se ha abierto esta conexión: si
        # otra cambia (alta, borrado o token rotado), `_irc_step` reconecta.
        self._irc_generation = self._accounts_generation()

    def _accounts_generation(self) -> int:
        """Generación de credenciales actual (si falla, la que ya había)."""
        try:
            return int(self.accounts.generation)
        except Exception:  # noqa: BLE001 - sin cuentas no hay generación que leer
            return self._irc_generation

    def _pump_joins(self, now: float) -> None:
        """JOIN con el ritmo de Twitch: ≤ 1 cada 0,6 s y ≤ 20 cada 10 s."""
        if self._irc is None:
            return
        while self._join_queue:
            while self._join_times and now - self._join_times[0] >= JOIN_WINDOW:
                self._join_times.popleft()
            if self._join_times and now - self._join_times[-1] < JOIN_MIN_INTERVAL:
                return
            if len(self._join_times) >= JOIN_WINDOW_MAX:
                return
            login = self._join_queue.popleft()
            if login not in self._by_login:
                continue
            self._send(f"JOIN #{login}")
            self._join_times.append(now)

    # -- líneas ----------------------------------------------------------
    def _channel_id(self, login: str) -> int:
        channel_id = self._by_login.get(str(login or "").lower())
        if channel_id is None:
            self._refresh_channels()
            channel_id = self._by_login.get(str(login or "").lower())
        return int(channel_id) if channel_id is not None else 0

    def handle_line(self, line: str, now: float) -> dict[str, Any] | None:
        """Procesa una línea de IRC (público para los tests)."""
        doc = parse_irc_line(line)
        if doc is None:
            return None
        command = doc["command"]
        if command == "PING":
            self._send("PONG :tmi.twitch.tv")
            return doc
        if command == "RECONNECT":
            self._drain_irc(now)
            self._schedule_reconnect(now)
            self._next_connect = now
            return doc
        if command == "001":
            with self._lock:
                for channel_id in self._by_login.values():
                    self._rt(channel_id)["connected"] = True
            return doc
        channel_id = self._channel_id(doc["channel"])
        if not channel_id:
            return doc
        if command == "JOIN":
            self._on_join(channel_id, doc["login"], now)
        elif command == "PART":
            self._on_part(channel_id, doc["login"], now)
        elif command == "353":
            self._on_names(channel_id, doc["params"][-1] if doc["params"] else "")
        elif command == "366":
            self._on_names_end(channel_id, now)
        elif command == "PRIVMSG":
            self._on_message(channel_id, doc, now)
        elif command == "USERNOTICE":
            self._on_usernotice(channel_id, doc, now)
        elif command == "CLEARCHAT":
            self._on_clearchat(channel_id, doc, now)
        return doc

    def _on_join(self, channel_id: int, login: str, now: float) -> None:
        rt = self._rt(channel_id)
        rt["last_join_seen"] = now
        self._emit(
            channel_id,
            "join",
            now,
            user_login=login,
            extra={"source": "irc"},
            source="irc",
            dedup=f"irc-join:{login}:{int(now)}",
        )
        # Un JOIN posterior a una reconexión confirma la presencia: deja de
        # estar pendiente y no se cierra a los 10 min.
        self._unconfirmed.pop((channel_id, login), None)
        mode = self.mode_of(channel_id)
        if mode == "helix":
            self.store.touch_presence(channel_id, login, at=now, source="irc")
        else:
            self.store.open_presence(channel_id, login, at=now, source="irc")

    def _on_part(self, channel_id: int, login: str, now: float) -> None:
        self._rt(channel_id)["last_join_seen"] = now
        self._emit(
            channel_id,
            "part",
            now,
            user_login=login,
            extra={"source": "irc"},
            source="irc",
            dedup=f"irc-part:{login}:{int(now)}",
        )
        self.store.close_presence(channel_id, login, at=now)
        self._unconfirmed.pop((channel_id, login), None)

    def _on_names(self, channel_id: int, payload: str) -> None:
        """353: la lista de la sala al entrar (abre en bloque los que falten)."""
        now = float(self._clock())
        names = [name for item in payload.split() if (name := item.lstrip("@+%&~").lower())]
        mode = self.mode_of(channel_id)
        rt = self._rt(channel_id)
        for login in names:
            rt["absent"].pop(login, None)
            self._unconfirmed.pop((channel_id, login), None)
            if mode == "helix":
                self.store.touch_presence(channel_id, login, at=now, source="irc")
        if mode != "helix":
            self.store.open_room(channel_id, names, at=now, source="irc")

    def _on_names_end(self, channel_id: int, now: float) -> None:
        """366: fin de la lista. Lo que no salió en el 353 sigue pendiente.

        `_on_names` ya quitó de `_unconfirmed` lo que sí apareció; el resto se
        cierra a los 10 min sin señales (`_expire_unconfirmed`), que es la regla
        del plan para una reconexión.
        """
        rt = self._rt(channel_id)
        rt["joined"] = True
        rt["last_join_seen"] = now

    def _on_message(self, channel_id: int, doc: dict[str, Any], now: float) -> None:
        tags = doc["tags"]
        login = str(tags.get("login") or doc["login"]).lower()
        user_id = str(tags.get("user-id") or "")
        display = str(tags.get("display-name") or login)
        text = str(doc["text"] or "")[:500]
        msg_id = str(tags.get("id") or "")
        self._emit(
            channel_id,
            "message",
            now,
            user_login=login,
            user_id=user_id,
            user_name=display,
            text=text,
            extra={"msg_id": msg_id} if msg_id else {},
            source="irc",
            dedup=f"irc:{msg_id}" if msg_id else f"irc-msg:{login}:{int(now * 1000)}:{normalize_exact(text)[:60]}",
        )
        # Escribir después de la reconexión es una señal de presencia: el
        # usuario sale de los pendientes de confirmar (si no, se cerraría su
        # presencia a los 10 min con un `left_at` anterior a este mensaje).
        self._unconfirmed.pop((channel_id, login), None)
        mode = self.mode_of(channel_id)
        if mode == "helix":
            self.store.touch_presence(
                channel_id, login, at=now, source="chat", user_name=display, user_id=user_id
            )
        else:
            # El aviso de sala grande va antes de abrir la presencia: solo cuenta
            # quien escribe sin estar ya en la lista.
            self._maybe_chat_only(channel_id, login, now)
            self.store.open_presence(
                channel_id,
                login,
                at=now,
                source="chat",
                user_id=user_id,
                user_name=display,
                live_at_start=self._rt(channel_id)["live"],
            )

    def _maybe_chat_only(self, channel_id: int, login: str, now: float) -> None:
        """Sala > 1000: 5 min sin JOIN/PART y 20 que escriben sin estar en la lista."""
        rt = self._rt(channel_id)
        if rt["chat_only"] or self.mode_of(channel_id) == "helix":
            return
        if not self.store.has_open_presence(channel_id, login):
            rt["writers"].add(login)
        quiet = now - float(rt["last_join_seen"] or now) >= ROOM_QUIET_SECONDS
        if quiet and len(rt["writers"]) >= ROOM_WRITERS:
            rt["chat_only"] = True
            self._emit(
                channel_id,
                "capture_degraded",
                now,
                extra={"reason": "room_too_big"},
                source="system",
                dedup=f"sys:room:{channel_id}:{int(now)}",
            )

    def _on_usernotice(self, channel_id: int, doc: dict[str, Any], now: float) -> None:
        tags = doc["tags"]
        login = str(tags.get("login") or doc["login"]).lower()
        msg_id = str(tags.get("msg-id") or "")
        kind = {
            "sub": "sub",
            "resub": "resub",
            "subgift": "subgift",
            "raid": "raid",
        }.get(msg_id)
        if kind is None:
            return
        extra: dict[str, Any] = {}
        if tags.get("msg-param-cumulative-months"):
            try:
                extra["months"] = int(tags["msg-param-cumulative-months"])
            except ValueError:
                pass
        elif tags.get("msg-param-months"):
            try:
                extra["months"] = int(tags["msg-param-months"])
            except ValueError:
                pass
        if tags.get("msg-param-sub-plan"):
            extra["plan"] = str(tags["msg-param-sub-plan"])
        if tags.get("msg-param-recipient-user-name"):
            extra["recipient"] = str(tags["msg-param-recipient-user-name"])
        if tags.get("msg-param-viewerCount"):
            try:
                extra["viewers"] = int(tags["msg-param-viewerCount"])
            except ValueError:
                pass
        self._emit(
            channel_id,
            kind,
            now,
            user_login=login,
            user_id=str(tags.get("user-id") or ""),
            user_name=str(tags.get("display-name") or login),
            text=str(doc["text"] or ""),
            extra=extra,
            source="irc",
            dedup=f"irc-notice:{msg_id}:{login}:{int(now)}",
        )
        self.store.open_presence(
            channel_id,
            login,
            at=now,
            source="irc",
            user_id=str(tags.get("user-id") or ""),
            user_name=str(tags.get("display-name") or login),
        )

    def _on_clearchat(self, channel_id: int, doc: dict[str, Any], now: float) -> None:
        target = str(doc["params"][1]).lower() if len(doc["params"]) > 1 else ""
        if not target:
            return
        duration = doc["tags"].get("ban-duration")
        kind = "timeout" if duration else "ban"
        extra: dict[str, Any] = {}
        if duration:
            try:
                extra["duration"] = int(duration)
            except ValueError:
                extra["duration"] = duration
        self._emit(
            channel_id,
            kind,
            now,
            user_login=target,
            extra=extra,
            source="irc",
            dedup=f"irc-clear:{kind}:{target}:{int(now)}",
        )
        self.store.close_presence(channel_id, target, at=now)

    def _emit(
        self,
        channel_id: int,
        kind: str,
        now: float,
        *,
        user_login: str = "",
        user_id: str = "",
        user_name: str = "",
        text: str = "",
        extra: dict[str, Any] | None = None,
        source: str = "irc",
        dedup: str = "",
    ) -> None:
        self._queue_event(
            {
                "channel_id": int(channel_id),
                "at": float(now),
                "kind": kind,
                "user_login": user_login,
                "user_id": user_id,
                "user_name": user_name,
                "text": text,
                "extra": extra or {},
                "source": source,
                "dedup": dedup or f"sys:{kind}:{int(now * 1000)}",
            }
        )

    # -- Helix ------------------------------------------------------------
    def _token_for_channel(self, channel: dict[str, Any], now: float) -> tuple[str, str] | None:
        """`(token, moderator_id)` de la cuenta asociada al canal."""
        account = channel.get("account")
        if not isinstance(account, dict) or not self.accounts.enabled:
            return None
        row = self.accounts.account_row(int(account.get("id") or 0))
        if row is None:
            return None
        token = self.accounts.access_token(row, now)
        if not token:
            return None
        return token, str(row["user_id"])

    def poll_streams(self, now: float | None = None) -> int:
        """Get Streams en lote: directo, espectadores y eventos de encendido/apagado."""
        moment = float(self._clock() if now is None else now)
        channels = self.store.channels(enabled_only=True)
        if not channels:
            return 0
        pair = self.accounts.token_for_helix(moment) if self.accounts.enabled else None
        if pair is None:
            for channel in channels:
                self._rt(int(channel["id"]))["live"] = None
            return 0
        _row, token = pair
        client = self.accounts.client
        if client is None:
            return 0
        logins = [str(channel["login"]) for channel in channels]
        streams: dict[str, dict[str, Any]] = {}
        try:
            for index in range(0, len(logins), 100):
                for item in client.get_streams(token, logins[index : index + 100]):
                    login = str(item.get("user_login") or item.get("user_name") or "").lower()
                    if login:
                        streams[login] = item
        except TwitchError as exc:
            logger.info("Chatty: Get Streams falló (%s)", exc.status)
            return 0
        for channel in channels:
            channel_id = int(channel["id"])
            rt = self._rt(channel_id)
            stream = streams.get(str(channel["login"]))
            live = stream is not None
            was = rt["live"]
            rt["live"] = live
            rt["viewer_count"] = (
                int(stream.get("viewer_count") or 0) if stream is not None else None
            )
            if was is None or was == live:
                continue
            stream_id = str((stream or {}).get("id") or "") or f"{channel['login']}:{int(moment // 3600)}"
            self._emit(
                channel_id,
                "stream_online" if live else "stream_offline",
                moment,
                extra={"viewer_count": rt["viewer_count"]} if live else {},
                source="api",
                dedup=f"api-stream:{stream_id}",
            )
        return len(streams)

    def poll_chatters(self, channel_id: int, now: float | None = None) -> bool:
        """Get Chatters de un canal en modo `helix` (una pasada completa)."""
        moment = float(self._clock() if now is None else now)
        channel = self.store.channel(channel_id)
        if channel is None or not channel["enabled"]:
            return False
        rt = self._rt(channel_id)
        role = str((channel.get("account") or {}).get("role") or "")
        if not (self.accounts.enabled and role in ("broadcaster", "moderator")):
            return False
        if moment < float(rt["retry_after"]):
            return False
        if moment - float(rt["last_chatters_poll"]) < float(self.config.chatters_poll_seconds):
            return False
        rt["last_chatters_poll"] = moment
        account_id = int((channel.get("account") or {}).get("id") or 0)
        token_pair = self._token_for_channel(channel, moment)
        client = self.accounts.client
        if token_pair is None or client is None:
            self._without_token(channel_id, account_id, moment)
            return False
        token, moderator_id = token_pair
        raw = self.store.channel_row(channel_id) or {}
        broadcaster_id = str(raw.get("broadcaster_id") or "")
        if not broadcaster_id:
            try:
                users = client.get_users(token, login=str(channel["login"]))
            except TwitchError:
                self._no_answer(channel_id, moment)
                return False
            broadcaster_id = str(users[0].get("id") or "") if users else ""
            if broadcaster_id:
                self.store.update_channel(channel_id, broadcaster_id=broadcaster_id)
        if not broadcaster_id:
            self._degrade(channel_id, "broadcaster_unknown", TOKEN_RETRY_SECONDS, moment)
            return False
        try:
            result = client.get_chatters(
                token, broadcaster_id=broadcaster_id, moderator_id=moderator_id
            )
        except TwitchError as exc:
            if exc.status == 401:
                fresh = self.accounts.refresh_account(account_id, moment)
                renewed = self.accounts.access_token(fresh, moment)
                if not renewed:
                    self._without_token(channel_id, account_id, moment)
                    return False
                try:
                    result = client.get_chatters(
                        renewed, broadcaster_id=broadcaster_id, moderator_id=moderator_id
                    )
                except TwitchError as second:
                    if second.status == 401:
                        # Ni recién renovado: no se renueva otra vez en cada sondeo.
                        self._degrade(channel_id, "token_invalid", TOKEN_RETRY_SECONDS, moment)
                    else:
                        self._no_answer(channel_id, moment)
                    return False
            elif exc.status == 403:
                # Ya no es moderadora: el canal baja a IRC y se reintenta en 30 min.
                self.store.set_account_role(channel_id, "", now=moment)
                self._degrade(channel_id, "not_moderator", MOD_RETRY_SECONDS, moment)
                self.refresh()
                return False
            elif exc.status == 429:
                rt["retry_after"] = moment + 60.0
                return False
            else:
                self._no_answer(channel_id, moment)
                return False
        # La respuesta se aplica en una transacción que comprueba que el canal
        # sigue activo y con la misma cuenta que se usó para el sondeo: un Get
        # Chatters que termina después del borrado no reabre presencias.
        seen = {
            str(item.get("user_login") or "").lower(): item
            for item in result.rows
            if str(item.get("user_login") or "")
        }
        applied = self.store.apply_helix_chatters(
            channel_id,
            account_id=account_id,
            seen=seen,
            at=moment,
            live_at_start=rt["live"],
        )
        if applied is None:
            logger.info("Chatty: se descarta Get Chatters de un canal que ya no se sigue")
            return False
        # La lista del sondeo es la verdad: quien entra abre un intervalo con su
        # evento `join`, igual que en IRC (PLAN-BASE §6, source=helix).
        for login in applied.get("opened_logins") or []:
            self._emit(
                channel_id,
                "join",
                moment,
                user_login=str(login),
                extra={"source": "helix"},
                source="helix",
                dedup=f"helix-join:{login}:{int(moment)}",
            )
        # La pasada completa fue bien: el canal deja de estar degradado.
        rt["degraded"] = ""
        rt["error"] = ""
        rt["failures"] = 0
        rt["chatters_complete"] = bool(result.complete)
        absent: dict[str, int] = rt["absent"]
        for login in seen:
            absent.pop(login, None)
        if not result.complete:
            # Lista parcial (más de MAX_MODERATED_PAGES páginas): la ausencia de
            # una cuenta no dice nada, así que no se cierra ninguna presencia.
            logger.info("Chatty: Get Chatters incompleto en #%s; sin ausencias", channel["login"])
            return True
        for item in applied["missing"]:
            login = str(item["user_login"])
            if "helix" not in str(item["sources"] or ""):
                continue
            count = int(absent.get(login, 0)) + 1
            absent[login] = count
            # Dos ausencias seguidas: la lista del sondeo es la verdad.
            if count >= 2:
                absent.pop(login, None)
                self.store.close_presence(channel_id, login, at=moment)
                self._emit(
                    channel_id,
                    "part",
                    moment,
                    user_login=login,
                    extra={"source": "helix"},
                    source="helix",
                    dedup=f"helix-part:{login}:{int(moment)}",
                )
        return True

    def _without_token(self, channel_id: int, account_id: int, now: float) -> None:
        """Sin token para pedir la lista: la cuenta ya no vale o Twitch no lo ha renovado."""
        row = self.accounts.account_row(account_id)
        if row is not None and str(row["status"]) == "ok":
            self._no_answer(channel_id, now)
        else:
            # Mirarla no le pide nada a Twitch: al volver a conectarla, la lista
            # llega en el siguiente sondeo.
            self._degrade(channel_id, "token_invalid", 0.0, now)

    def _no_answer(self, channel_id: int, now: float) -> None:
        """Fallo pasajero (red, 5xx): se repite en el siguiente sondeo.

        La lista anterior sigue valiendo hasta `HELIX_FAILURES` fallos seguidos.
        Desde ahí se espacia un minuto más cada vez: una petición sin respuesta
        para este hilo hasta 20 s, y es el que guarda el chat.
        """
        rt = self._rt(channel_id)
        rt["failures"] += 1
        extra = rt["failures"] - HELIX_FAILURES
        if extra >= 0:
            self._degrade(channel_id, "helix_error", min(60.0 * (extra + 1), TOKEN_RETRY_SECONDS), now)

    def _degrade(self, channel_id: int, reason: str, retry_seconds: float, now: float) -> None:
        """Baja el canal a IRC; el evento se apunta una vez por motivo."""
        rt = self._rt(channel_id)
        known = rt["degraded"] == reason
        rt["error"] = reason
        rt["retry_after"] = float(now) + float(retry_seconds)
        rt["degraded"] = str(reason)
        if known:
            return
        self._emit(
            channel_id,
            "capture_degraded",
            now,
            extra={"reason": reason},
            source="system",
            dedup=f"sys:degraded:{reason}:{int(now)}",
        )

    # -- sondeo periódico ------------------------------------------------
    def poll_once(self, now: float | None = None) -> dict[str, Any]:
        """Un paso del hilo de sondeo (público para los tests)."""
        moment = float(self._clock() if now is None else now)
        self._pump_joins(moment)
        if moment - self._last_flush >= FLUSH_SECONDS:
            self.flush(moment)
            self._last_flush = moment
        self._expire_unconfirmed(moment)
        channels = self.store.channels(enabled_only=True)
        if self.accounts.enabled and moment - self._last_validate >= VALIDATE_SECONDS:
            self._last_validate = moment
            try:
                self.accounts.validate_all(moment)
            except Exception:  # noqa: BLE001 - validar no puede tumbar el sondeo
                logger.exception("Chatty: falló la validación de cuentas")
        if moment - self._last_streams >= STREAMS_POLL_SECONDS:
            self._last_streams = moment
            self.poll_streams(moment)
        for channel in channels:
            channel_id = int(channel["id"])
            rt = self._rt(channel_id)
            role = str((channel.get("account") or {}).get("role") or "")
            has_account = bool((channel.get("account") or {}).get("id"))
            # Se revalida también un canal degradado con el rol guardado vacío:
            # un 403 de Get Chatters borra el rol, y si le devuelven el mod el
            # canal tiene que volver a Helix sin que nadie edite nada.
            due = (
                self.accounts.enabled
                and has_account
                and (role in ("broadcaster", "moderator") or bool(rt["degraded"]))
                and moment - float(rt["last_role_check"]) >= ROLE_CHECK_SECONDS
            )
            if due:
                rt["last_role_check"] = moment
                try:
                    new_role, _bid = self.accounts.channel_role(
                        channel, now=moment, strict=True
                    )
                except TwitchError as exc:
                    # Fallo transitorio de Twitch (red, 5xx, 401): no es una
                    # pérdida de rol y no puede bajar el canal a IRC.
                    logger.info(
                        "Chatty: no se pudo comprobar el rol de #%s (%s)",
                        channel["login"],
                        exc.status,
                    )
                    new_role = role
                except Exception:  # noqa: BLE001
                    new_role = role
                if new_role != role:
                    self.store.set_account_role(channel_id, new_role, now=moment)
                    self.refresh()
                    role = new_role
                    if not new_role:
                        self._degrade(channel_id, "not_moderator", MOD_RETRY_SECONDS, moment)
                    else:
                        # Recuperó el rol: deja de estar degradado y pide la
                        # lista en este mismo ciclo.
                        rt["degraded"] = ""
                        rt["error"] = ""
                        rt["retry_after"] = 0.0
            if self.accounts.enabled and role in ("broadcaster", "moderator"):
                self.poll_chatters(channel_id, moment)
            if rt["chat_only"]:
                cutoff = moment - float(self.config.idle_expire_minutes) * 60.0
                self.store.close_idle_channel(channel_id, cutoff=cutoff)
            last = self._last_sample.get(channel_id, 0.0)
            if moment - last >= VIEWERS_SAMPLE_SECONDS:
                self._last_sample[channel_id] = moment
                present = len(self.store.open_presence_rows(channel_id))
                self._emit(
                    channel_id,
                    "viewers",
                    moment,
                    extra={"viewer_count": rt["viewer_count"], "present": present},
                    source="system",
                    dedup=f"sys:viewers:{channel_id}:{int(moment // VIEWERS_SAMPLE_SECONDS)}",
                )
        return {
            "at": moment,
            "at_iso": iso(moment),
            "channels": len(channels),
            "pending": len(self._pending),
        }

    def _expire_unconfirmed(self, now: float) -> None:
        """Cierra las presencias IRC que una reconexión no volvió a confirmar."""
        for (channel_id, login), stamp in list(self._unconfirmed.items()):
            if now - float(stamp) < UNCONFIRMED_SECONDS:
                continue
            self._unconfirmed.pop((channel_id, login), None)
            self.store.close_presence(channel_id, login, at=float(stamp))

    # -- ciclo de reglas -------------------------------------------------
    def evaluate(self, now: float | None = None) -> dict[str, Any]:
        """Alerta de sniping, nicks DayZ, refresco de Steam y retención.

        Lo llama `Central.evaluate_incidents` en el mismo ciclo que la regla de
        conflicto. Con Chatty apagado devuelve `{}`: solo apunta con qué nombre
        juega cada uno, que sale en su ficha, y borra lo que ha caducado.
        """
        moment = float(self.clock_value(now))
        central = self.central
        online: dict[str, str] = {}
        profiles: dict[str, dict[str, str]] = {}
        dayz: dict[str, str] = {}
        if central is not None:
            online = central.store.online_players(moment)
            dayz = central.dayz_names()
            playing = {steam64: dayz[steam64] for steam64 in online if steam64 in dayz}
            self.store.remember_dayz_names(playing, now=moment)
        if not self.enabled:
            self.store.purge(now=moment)
            return {}
        self.evaluated_at = moment
        if central is not None:
            profiles = central.steam_profiles()
            self._refresh_steam_profiles(central, moment)
        summary = evaluate_alert(
            self.cfg,
            self.config,
            self.store,
            now=moment,
            online=online,
            central_store=None if central is None else central.store,
            steam_profiles=profiles,
            dayz=dayz,
            live_of=self.live_of,
            mode_of=self.mode_of,
        )
        try:
            summary["purged"] = self.store.purge(now=moment)
        except Exception:  # noqa: BLE001 - la purga no puede tumbar el ciclo
            logger.exception("Chatty: falló la purga")
        return summary

    def clock_value(self, now: float | None) -> float:
        return float(self._clock() if now is None else now)

    def _refresh_steam_profiles(self, central: Any, moment: float) -> None:
        """Pide los perfiles de Steam que tocan (el ciclo no espera a Steam).

        Usa el estado de la app cuando lo hay: es donde viven los dobles de los
        tests (`steam_get`, `name_spawn`) y el «un lote a la vez» del proceso.
        """
        try:
            db_path = central.cfg.db_path
            online = list(central.store.online_players(moment))
            due = names_mod.due_steam64s(
                online, names_mod.attempt_states_of(db_path), moment
            )
            if due:
                state = self._state if self._state is not None else central
                names_mod.refresher_for(state, db_path).refresh(due, moment)
        except Exception as exc:  # noqa: BLE001 - un extra, no el ciclo
            logger.info("Chatty: no se pudo lanzar el refresco de Steam (%s)", type(exc).__name__)


# Reexportes cómodos para las rutas (sin ciclos): `parse_stamp` y `iso`.
__all__ = [
    "BACKOFF_STEPS",
    "ChattyService",
    "IrcConnection",
    "parse_irc_line",
    "parse_stamp",
    "iso",
]
