"""NexoBot: el agente de IA del chat del central (BRIEF v2.1 §4).

Un solo trabajo a la vez, en un hilo propio, con los mensajes del canal
`nexobot` en cola FIFO (BRIEF §3):

- se dispara con **cualquier** mensaje de una persona en el canal `nexobot`
  (no hace falta mencionarlo); el canal `admins` se ignora siempre;
- lo que escribe él mismo no lo vuelve a disparar;
- el contexto es el fichero de agente (`system`), la lista de servidores con su
  estado y los últimos `context_messages` mensajes del canal `nexobot`;
- herramientas (tool calls OpenAI): `list_servers`, `server_state`,
  `list_files`, `search_files`, `read_file`, `list_tasks` y `task_detail`. Las
  tres de ficheros encolan `fs_*` por la cola del central y esperan el
  resultado del agente, igual que las rutas de la interfaz; las de tareas leen
  `TaskStore` y solo se ofrecen con `tasks.view` al autor de la mención;
- HTTP con `urllib`, sin redirecciones y sin proxies del sistema (mismo patrón
  que `sgpanel/agent/runner.py`), con `timeout_seconds` de tope;
- la respuesta final se publica en el chat como `nexobot`, recortada.

El token vive en la variable de entorno `token_env` (nunca en el TOML, la BD,
el log ni el mensaje de error) y no se manda cabecera si está vacía.
"""

from __future__ import annotations

import copy
import http.client
import json
import logging
import os
import queue
import re
import ssl
import threading
import urllib.error
import urllib.request
from typing import Any, Mapping

from .. import users as users_mod
from ..sources.groups import visible_name
from .chat import BOT_CHANNEL, BOT_ID, BOT_NAME, mention_ids
from .chatty import MAX_FILTER_CHANNELS
from .tasks import COLUMNS, PANEL_BOARD_ID

logger = logging.getLogger("sgpanel.nexobot")

#: Tope de la respuesta publicada (BRIEF §4).
MAX_REPLY_CHARS = 4000

#: Prefijo de la línea de error publicada en el chat (BRIEF §4).
ERROR_PREFIX = "No he podido contestar: "

#: Mensaje `system` que se añade antes de la petición final sin herramientas.
FINAL_TOOLS_PROMPT = (
    "Ya no puedes usar más herramientas: responde ahora con lo que has obtenido; "
    "si falta algo, dilo."
)

#: Error cuando la petición final (sin herramientas) no da texto utilizable.
FINAL_ERROR = (
    "No he podido terminar la consulta: necesitaba más pasos de los permitidos. "
    "Prueba a pedirlo más concreto."
)

#: Tope de `tool_calls` que se ejecutan en una sola ronda (BRIEF §A4).
MAX_TOOL_CALLS_PER_ROUND = 8

#: Presupuesto total de llamadas por respuesta: `max_tool_rounds * 4` (BRIEF §A4).
TOOL_CALLS_PER_ROUND_BUDGET = 4

#: Tope de bytes de resultados de herramientas acumulados en `messages` (BRIEF §A4).
MAX_TOOL_RESULTS_BYTES = 512 * 1024

#: Tope de bytes que se aceptan de la respuesta HTTP del modelo (BRIEF §A9).
MAX_HTTP_BYTES = 4 * 1024 * 1024

#: `error` con el que se contestan al modelo las llamadas que no se ejecutan.
TOOL_LIMIT_ERROR = "límite de llamadas de herramientas"


def _message_bytes(message: Mapping[str, Any]) -> int:
    """Bytes que un mensaje añadido a `messages` ocupa serializado (P1-4/R2).

    Cuenta **todo** el mensaje —`content`, `tool_calls` y `tool_call_id`—, no
    solo el texto del resultado de la herramienta.
    """
    try:
        return len(json.dumps(message, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError):  # pragma: no cover - dict ya serializable
        return len(str(message).encode("utf-8"))


#: Texto base del fichero de agente, en castellano (BRIEF §4).
DEFAULT_AGENT_TEXT = """Eres NexoBot, el agente de los servidores Nexo de DayZ.

Ayudas a los administradores del panel: respondes sus dudas, explicas lo que ves
en los datos de los servidores y propones qué hacer.

- Contestas en castellano, breve y directo.
- Cuando leas un fichero, cita el fichero y la línea.
- Para las tareas (qué hay, en qué columna, quién tiene qué), usa `list_tasks`
  y `task_detail`; no leas ficheros para buscarlas.
- No puedes ejecutar acciones: solo sugerirlas para que un administrador las haga
  a mano en el panel.
- Si un dato no está en el contexto o en lo que puedes leer, dilo; no lo inventes.
"""

#: Herramientas en el formato de tool calls de OpenAI (BRIEF §4).
TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_servers",
            "description": "Lista los servidores del central con su id, nombre, mapa y estado.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "server_state",
            "description": (
                "Estado de un servidor según su última foto: jugadores en línea, "
                "grupos, incidencias abiertas y bans."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "server_id": {"type": "string", "description": "id del servidor"}
                },
                "required": ["server_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "Lista una carpeta del servidor DayZ (solo lectura).",
            "parameters": {
                "type": "object",
                "properties": {
                    "server_id": {"type": "string"},
                    "path": {
                        "type": "string",
                        "description": "ruta relativa a la carpeta del servidor; vacía para la raíz",
                    },
                },
                "required": ["server_id", "path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Busca texto (sin distinguir mayúsculas) en los ficheros de una carpeta.",
            "parameters": {
                "type": "object",
                "properties": {
                    "server_id": {"type": "string"},
                    "path": {"type": "string"},
                    "text": {"type": "string"},
                    "glob": {"type": "string", "description": "patrón de nombre, por defecto *"},
                },
                "required": ["server_id", "path", "text"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Lee un trozo de un fichero de texto del servidor (máximo 65536 bytes).",
            "parameters": {
                "type": "object",
                "properties": {
                    "server_id": {"type": "string"},
                    "path": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0, "description": "byte inicial"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 65536},
                },
                "required": ["server_id", "path"],
                "additionalProperties": False,
            },
        },
    },
]


#: Tope de bytes del resultado de `list_tasks` (16 KiB: no agota los 512 KiB).
TASKS_RESULT_MAX_BYTES = 16 * 1024

#: Texto de cada comentario en `task_detail` y cuántos se devuelven (los últimos).
TASK_COMMENT_TEXT_CHARS = 500
TASK_DETAIL_MAX_COMMENTS = 10

#: Límite de tareas de `list_tasks` (por defecto y máximo).
TASKS_DEFAULT_LIMIT = 50
TASKS_MAX_LIMIT = 50

#: Etiqueta visible de cada columna del kanban (`pendiente` -> `Pendiente`).
_COLUMN_LABELS: dict[str, str] = {column_id: label for column_id, label in COLUMNS}

#: Herramientas del kanban. Solo se publican con `tasks.view` al autor.
TASKS_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": (
                "Lista las tareas del kanban (servidores y tablero «Panel»), "
                "ordenadas por columna y posición, con su estado, asignado y "
                "número de comentarios."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "server_id": {
                        "type": "string",
                        "description": "id del tablero: un servidor o `_panel`; vacío = todos",
                    },
                    "column": {
                        "type": "string",
                        "description": "columna: pendiente, en_curso, en_pruebas o hecho",
                    },
                    "assignee": {
                        "type": "string",
                        "description": "nombre o Steam64 del asignado; `none` = sin asignar",
                    },
                    "query": {
                        "type": "string",
                        "description": "texto a buscar en el título y la descripción",
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_detail",
            "description": (
                "Detalle de una tarea: descripción, columna, asignado, fechas y "
                "sus últimos 10 comentarios."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "server_id": {
                        "type": "string",
                        "description": "id del tablero: un servidor o `_panel` (Panel)",
                    },
                    "task_id": {"type": "integer", "minimum": 1},
                },
                "required": ["server_id", "task_id"],
                "additionalProperties": False,
            },
        },
    },
]


#: Tope de resultados de herramientas de Chatty (PLAN-BASE §8).
CHATTY_RESULT_MAX_BYTES = 32 * 1024

#: Listas de primer nivel que el recorte de 32 KiB puede vaciar por el final.
CHATTY_TRIM_LIST_KEYS = (
    "events",
    "messages",
    "present",
    "viewers",
    "matches",
    "channels",
    "deaths",
)

#: Claves que el recorte nunca toca: una coincidencia de nick es justo lo que
#: el modelo tiene que ver (`chatty_cross_deaths`, REVIEW-R2).
CHATTY_TRIM_KEEP_KEYS = ("nick_matches", "matches")

#: Entradas que se dejan en una lista anidada (p. ej. `present` de cada muerte)
#: antes de tirar la entrada entera; el total se conserva en `<clave>_total`.
CHATTY_NESTED_LIST_MAX = 25

#: Texto de cada evento en las herramientas de Chatty.
CHATTY_EVENT_TEXT_CHARS = 300

CHATTY_CHANNEL_FILTER = {
    "description": f"Login del canal o hasta {MAX_FILTER_CHANNELS} logins en una lista o separados por comas",
    "anyOf": [
        {"type": "string"},
        {"type": "array", "items": {"type": "string"}, "maxItems": MAX_FILTER_CHANNELS},
    ],
}

#: Herramientas de Chatty (PLAN-FINAL §4.C). Solo se publican al modelo con
#: Chatty activado, y `run_tool` exige además `chatty.view` al autor.
CHATTY_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "chatty_channels",
            "description": (
                "Canales de Twitch seguidos por Chatty, con su modo de captura, si "
                "están en directo, espectadores y presentes (lista aproximada)."
            ),
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "chatty_present",
            "description": (
                "Cuentas de Twitch con el chat conectado ahora en uno o varios canales. Es una "
                "lista aproximada: no son todos los que ven el directo."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "channel": CHATTY_CHANNEL_FILTER,
                    "q": {"type": "string", "description": "filtro por login o nombre"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                },
                "required": ["channel"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "chatty_search",
            "description": (
                "Busca en el chat y los eventos capturados (mensajes, entradas, "
                "salidas, subs, raids, baneos)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "channel": CHATTY_CHANNEL_FILTER,
                    "q": {"type": "string", "description": "texto a buscar"},
                    "user": {"type": "string", "description": "login exacto"},
                    "kinds": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "tipos de evento",
                    },
                    "since_minutes": {"type": "integer", "minimum": 1, "maximum": 43200},
                    "since": {"type": "string", "description": "ISO 8601 o epoch"},
                    "until": {"type": "string", "description": "ISO 8601 o epoch"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "chatty_player_watch",
            "description": (
                "Para un jugador (steam64 o nombre), si algún nick suyo coincide con "
                "alguien presente ahora o en las últimas horas en un directo seguido."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "steam64": {"type": "string"},
                    "name": {"type": "string"},
                    "hours": {"type": "integer", "minimum": 1, "maximum": 168},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "chatty_present_at",
            "description": (
                "Quién estaba presente en el chat de un canal en un instante dado "
                "(cuentas cuya presencia cubre ese momento) y quién escribió alrededor."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "channel": {"type": "string", "description": "login del canal"},
                    "at": {"type": "string", "description": "ISO 8601 o epoch"},
                    "window_seconds": {"type": "integer", "minimum": 0, "maximum": 3600},
                },
                "required": ["channel", "at"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "chatty_cross_deaths",
            "description": (
                "Cruza muertes de los servidores con quién estaba en el chat del canal "
                "del streamer implicado en ese momento y con sus nicks parecidos."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "channel": CHATTY_CHANNEL_FILTER,
                    "steam64": {"type": "string", "description": "jugador a cruzar"},
                    "since": {"type": "string", "description": "ISO 8601 o epoch"},
                    "until": {"type": "string", "description": "ISO 8601 o epoch"},
                },
                "required": ["since", "until"],
                "additionalProperties": False,
            },
        },
    },
]


def tools_for(chatty_enabled: bool, tasks_enabled: bool = False) -> list[dict[str, Any]]:
    """Las herramientas que se publican al modelo.

    Las de Chatty solo con Chatty activo y las de tareas solo con `tasks.view`
    al autor de la mención (`tasks_enabled`).
    """
    tools = list(TOOLS)
    if tasks_enabled:
        tools.extend(TASKS_TOOLS)
    if chatty_enabled:
        tools.extend(CHATTY_TOOLS)
    return tools


class NexoBotError(Exception):
    """Fallo controlado de NexoBot; su texto es seguro para publicar."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """No sigue ningún 3xx: el Bearer no se reenvía a otro origen (BRIEF §4)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_opener() -> urllib.request.OpenerDirector:
    """Opener con TLS verificado, sin redirecciones y sin proxy del sistema."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _NoRedirect(),
    )


class UrllibNexoBotTransport:
    """POST JSON a un endpoint OpenAI-compatible con `urllib`."""

    def __init__(self) -> None:
        self._opener = _build_opener()

    def post(
        self,
        url: str,
        payload: Mapping[str, Any],
        *,
        token: str = "",
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "sgpanel-nexobot"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read(MAX_HTTP_BYTES + 1)
        except urllib.error.HTTPError as exc:
            # Un 3xx también cae aquí: no se sigue ni se reenvía el Bearer.
            raise NexoBotError(f"el modelo respondió HTTP {int(exc.code)}") from None
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException):
            # `HTTPException` (BadStatusLine, IncompleteRead…) no es OSError:
            # sin capturarla, el hilo de NexoBot moriría (BRIEF §A9).
            raise NexoBotError("no se pudo conectar con el modelo") from None
        if len(raw) > MAX_HTTP_BYTES:
            raise NexoBotError("el modelo devolvió una respuesta demasiado grande")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise NexoBotError("el modelo no devolvió JSON válido") from None
        if not isinstance(body, dict):
            raise NexoBotError("el modelo devolvió una respuesta inesperada")
        return body


class NexoBot:
    """Cola de menciones y respuesta del modelo, con herramientas de solo lectura."""

    def __init__(
        self,
        cfg,
        spec,
        central: Any,
        *,
        transport: Any | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.cfg = cfg
        self.spec = spec
        self.central = central
        self.config = spec.nexobot
        self.transport = transport if transport is not None else UrllibNexoBotTransport()
        self._env = env
        self._queue: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._busy = False
        self._phase: str | None = None
        self._tool: str | None = None
        self._author = ""
        self.ensure_agent_file()

    # -- estado -----------------------------------------------------------
    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled)

    @property
    def busy(self) -> bool:
        """`true` mientras hay una respuesta en preparación (en curso o en cola)."""
        with self._lock:
            return self._busy or not self._queue.empty()

    @property
    def phase(self) -> str | None:
        """Fase real del bot (BRIEF §2): `queued`, `thinking`, `tools` o `None`."""
        with self._lock:
            if self._busy:
                return self._phase or "thinking"
            if not self._queue.empty():
                return "queued"
            return None

    @property
    def tool(self) -> str | None:
        """Nombre de la herramienta en curso (solo con fase `tools`), nunca argumentos."""
        with self._lock:
            return self._tool if self._phase == "tools" else None

    def _set_phase(self, phase: str | None, tool: str | None = None) -> None:
        with self._lock:
            self._phase = phase
            self._tool = tool if phase == "tools" else None

    @property
    def chatty_enabled(self) -> bool:
        """Chatty activo en este central (si no, sus herramientas no se publican)."""
        central = self.central
        service = getattr(central, "chatty", None) if central is not None else None
        return bool(service is not None and service.enabled)

    def _queued(self) -> int:
        return int(self._queue.qsize())

    # -- fichero de agente ------------------------------------------------
    def ensure_agent_file(self) -> None:
        """Crea el fichero de agente con el texto base si no existe (BRIEF §4)."""
        path = self.config.agent_file
        if path is None:
            return
        try:
            if path.exists():
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(DEFAULT_AGENT_TEXT, encoding="utf-8")
        except OSError as exc:  # un disco raro no impide arrancar el central
            logger.warning("no se pudo crear el fichero de agente %s: %s", path, exc)

    def agent_text(self) -> str:
        """Instrucciones del agente; se leen en cada respuesta (editar sin reiniciar)."""
        path = self.config.agent_file
        if path is None:
            return DEFAULT_AGENT_TEXT
        try:
            text = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            # Un fichero de agente guardado en Windows-1252 no puede dejar sin
            # respuesta a todo el mundo: se usa el texto base y se avisa (BRIEF §A9).
            logger.warning("fichero de agente ilegible (%s): %s", path, exc)
            return DEFAULT_AGENT_TEXT
        return text or DEFAULT_AGENT_TEXT

    # -- cola -------------------------------------------------------------
    def on_message(self, message: dict[str, Any]) -> bool:
        """Encola el mensaje si va en el canal `nexobot`. `False` si no se dispara.

        En `admins` el bot nunca responde, aunque lo mencionen (BRIEF §3); en
        `nexobot` todo mensaje de una persona va dirigido al bot.
        """
        if not self.enabled:
            return False
        author = message.get("author") or {}
        if str(author.get("id") or "") == BOT_ID:
            return False
        if str(message.get("channel") or "") != BOT_CHANNEL:
            return False
        self.start()
        self._queue.put(message)
        return True

    def start(self) -> None:
        """Arranca el único hilo de trabajo (idempotente)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            thread = threading.Thread(
                target=self._worker, name="sgpanel-nexobot", daemon=True
            )
            thread.start()
            self._thread = thread

    def _worker(self) -> None:
        while True:
            message = self._queue.get()
            with self._lock:
                self._busy = True
                self._phase = "thinking"
                self._tool = None
            # Quién disparó la mención: lo exige el gate de permisos de las
            # herramientas de Chatty (run_tool no puede fiarse del modelo).
            self._author = str((message.get("author") or {}).get("id") or "")
            try:
                try:
                    text = self.answer(message)
                except NexoBotError as exc:
                    detail = str(exc)
                    # FINAL_ERROR ya es un texto completo para el usuario.
                    text = detail if detail.startswith("No he podido ") else ERROR_PREFIX + detail
                except Exception:  # noqa: BLE001 - el hilo no puede morir por una respuesta rara
                    logger.exception("NexoBot falló al responder")
                    text = ERROR_PREFIX + "error inesperado"
                if text:
                    # Dentro del `try`: si SQLite está bloqueado al publicar, el
                    # hilo sigue vivo y `bot_busy` vuelve a false (BRIEF §A9).
                    try:
                        self.publish(text)
                    except Exception:  # noqa: BLE001
                        logger.exception("NexoBot no pudo publicar la respuesta")
            finally:
                self._author = ""
                with self._lock:
                    self._busy = False
                    self._phase = None
                    self._tool = None
                self._queue.task_done()

    # -- publicación ------------------------------------------------------
    def publish(self, text: str) -> dict[str, Any]:
        """Publica un mensaje de NexoBot en el canal `nexobot` (nunca se dispara a sí mismo)."""
        clean = self._trim(text)
        mentions: list[str] = []
        try:
            mentions = mention_ids(clean, self._participant_pairs())
        except Exception:  # noqa: BLE001 - las menciones no valen tumbar la respuesta
            mentions = []
        return self.central.chat.add(
            author=BOT_ID,
            author_name=BOT_NAME,
            text=clean,
            mentions=mentions,
            bot=True,
            channel=BOT_CHANNEL,
        )

    @staticmethod
    def _trim(text: str) -> str:
        value = str(text or "").strip()
        return value[:MAX_REPLY_CHARS]

    def _participant_pairs(self) -> list[tuple[str, str]]:
        try:
            return [(item["id"], item["name"]) for item in self.central.chat_participants()]
        except Exception:  # noqa: BLE001
            return []

    # -- respuesta --------------------------------------------------------
    def answer(self, trigger: dict[str, Any] | None = None) -> str:
        """Una respuesta completa (con sus rondas de herramientas)."""
        if not self.enabled:
            raise NexoBotError("NexoBot está desactivado")
        if not self.config.url or not self.config.model:
            raise NexoBotError("falta la configuración del modelo")

        messages = self._context(trigger)
        rounds = 0
        executed = 0
        added_bytes = 0
        max_rounds = int(self.config.max_tool_rounds)
        budget = max(1, max_rounds) * TOOL_CALLS_PER_ROUND_BUDGET
        while True:
            self._set_phase("thinking")
            body = self._request(messages)
            message = self._message_of(body)
            content = str(message.get("content") or "").strip()
            tool_calls = message.get("tool_calls")
            if not isinstance(tool_calls, list) or not tool_calls:
                if not content:
                    raise NexoBotError("el modelo no devolvió texto")
                return content
            if rounds >= max_rounds:
                # Tope de rondas: no se ejecutan estas llamadas. Se pide una
                # última respuesta sin herramientas con lo ya obtenido.
                return self._final_answer(messages, added_bytes)
            assistant_message = {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
            # P1-4/R2: el tope cuenta todo lo que crece `messages` (el propio
            # `assistant` con sus `tool_calls` y cada resultado con su
            # `tool_call_id`), no solo el texto de las herramientas.
            assistant_size = _message_bytes(assistant_message)
            if added_bytes + assistant_size > MAX_TOOL_RESULTS_BYTES:
                return self._final_answer(messages, added_bytes)
            before, bytes_before = len(messages), added_bytes
            messages.append(assistant_message)
            added_bytes += assistant_size
            # P1-4: como mucho `MAX_TOOL_CALLS_PER_ROUND` por ronda y un
            # presupuesto total por respuesta. Las sobrantes no se ejecutan: se
            # contestan al modelo con un error para que sepa que no hubo efecto.
            allowed = max(0, min(MAX_TOOL_CALLS_PER_ROUND, budget - executed))
            overflow = False
            for index, call in enumerate(tool_calls):
                if index < allowed and executed < budget:
                    _call_id, name, _raw_args = self._call_parts(call)
                    self._set_phase("tools", name or None)
                    try:
                        tool_message = self._tool_message(call)
                    finally:
                        self._set_phase("thinking")
                    executed += 1
                else:
                    tool_message = self._limit_message(call)
                size = _message_bytes(tool_message)
                if added_bytes + size > MAX_TOOL_RESULTS_BYTES:
                    # El resultado no cabe en el presupuesto de bytes: se
                    # contesta con el aviso de límite (para que el historial
                    # siga siendo válido) y se pasa a la respuesta final.
                    tool_message = self._limit_message(call)
                    size = _message_bytes(tool_message)
                    if added_bytes + size > MAX_TOOL_RESULTS_BYTES:
                        # No cabe ni el aviso: se quita la ronda entera, porque el modelo
                        # rechaza un historial con una llamada sin contestar.
                        return self._final_answer(messages[:before], bytes_before)
                    overflow = True
                added_bytes += size
                messages.append(tool_message)
            if overflow:
                return self._final_answer(messages, added_bytes)
            rounds += 1

    def _final_answer(
        self, messages: list[dict[str, Any]], added_bytes: int
    ) -> str:
        """Última petición sin herramientas; devuelve su texto o error útil.

        Se omite `tools` y `tool_choice` del todo (en vez de mandar
        `"tool_choice": "none"`): es la forma que aceptan todos los backends
        compatibles con OpenAI, incluidos los que rechazan `tool_choice` o el
        valor `"none"`; sin herramientas en la petición el modelo no puede
        pedirlas. El mensaje `system` solo se añade si cabe en el tope de bytes
        del historial.
        """
        final_messages = list(messages)
        prompt = {"role": "system", "content": FINAL_TOOLS_PROMPT}
        if added_bytes + _message_bytes(prompt) <= MAX_TOOL_RESULTS_BYTES:
            final_messages.append(prompt)
        self._set_phase("thinking")
        body = self._request(final_messages, allow_tools=False)
        message = self._message_of(body)
        content = str(message.get("content") or "").strip()
        if not content:
            # Vacía o solo con `tool_calls` (el modelo vuelve a pedir
            # herramientas): no hay texto que publicar.
            raise NexoBotError(FINAL_ERROR)
        return content

    def _context(self, trigger: dict[str, Any] | None) -> list[dict[str, Any]]:
        """`system` (agente), servidores y los últimos mensajes del chat."""
        servers = []
        try:
            servers = self.central.servers_json()
        except Exception:  # noqa: BLE001 - sin fotos, la lista va vacía
            servers = []
        lines = [
            f"- {item.get('id')}: {item.get('name') or item.get('id')} "
            f"(mapa {item.get('map') or '?'}), estado {item.get('status') or 'unknown'}"
            for item in servers
        ]
        server_block = "Servidores configurados:\n" + ("\n".join(lines) if lines else "(ninguno)")
        history = []
        try:
            history = self.central.chat.recent(
                int(self.config.context_messages), channel=BOT_CHANNEL
            )
        except Exception:  # noqa: BLE001
            history = []
        chat_lines = [
            f"{item['author']['name'] or item['author']['id']}: {item['text']}" for item in history
        ]
        chat_block = "Chat reciente:\n" + ("\n".join(chat_lines) if chat_lines else "(vacío)")
        ask = "Responde a la mención más reciente dirigida a ti."
        if trigger is not None:
            ask = (
                f"Te mencionan: {trigger.get('author', {}).get('name') or 'un administrador'} "
                f"dice: {trigger.get('text') or ''}"
            )
        return [
            {"role": "system", "content": self.agent_text()},
            {"role": "system", "content": server_block},
            {"role": "user", "content": f"{chat_block}\n\n{ask}"},
        ]

    def _token(self) -> str:
        env = self._env if self._env is not None else os.environ
        try:
            return str(env.get(self.config.token_env, "") or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _request(
        self, messages: list[dict[str, Any]], *, allow_tools: bool = True
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
        }
        if allow_tools:
            payload["tools"] = tools_for(self.chatty_enabled, self._can_view_tasks())
            payload["tool_choice"] = "auto"
        body = self.transport.post(
            self.config.url,
            payload,
            token=self._token(),
            timeout=float(self.config.timeout_seconds),
        )
        return body

    @staticmethod
    def _message_of(body: dict[str, Any]) -> dict[str, Any]:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise NexoBotError("el modelo no devolvió ninguna respuesta")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise NexoBotError("el modelo devolvió una respuesta inesperada")
        return message

    # -- herramientas -----------------------------------------------------
    @staticmethod
    def _call_parts(call: Any) -> tuple[str, str, Any]:
        """`(id, nombre, argumentos en crudo)` de un tool call."""
        call_id = ""
        name = ""
        raw_args: Any = "{}"
        if isinstance(call, dict):
            call_id = str(call.get("id") or "")
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            name = str(function.get("name") or "")
            raw_args = function.get("arguments") or "{}"
        return call_id, name, raw_args

    def _limit_message(self, call: Any) -> dict[str, Any]:
        """Respuesta `tool` para una llamada que no se ejecuta (P1-4)."""
        call_id, _name, _args = self._call_parts(call)
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "content": json.dumps({"error": TOOL_LIMIT_ERROR}, ensure_ascii=False),
        }

    def _tool_message(self, call: Any) -> dict[str, Any]:
        """Ejecuta un tool call y arma el mensaje `tool` para el modelo."""
        call_id, name, raw_args = self._call_parts(call)
        if isinstance(raw_args, dict):
            args = raw_args
        else:
            try:
                args = json.loads(str(raw_args))
            except (TypeError, ValueError):
                args = {}
        if not isinstance(args, dict):
            args = {}
        result = self.run_tool(name, args)
        result = self._trim_chatty_result(name, result)
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "content": json.dumps(result, ensure_ascii=False),
        }

    @staticmethod
    def _json_size(value: Any) -> int:
        """Bytes UTF-8 que ocupa `value` serializado como JSON."""
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))

    @staticmethod
    def _has_kept_matches(value: Any) -> bool:
        """¿Esta entrada lleva alguna de las listas que el recorte conserva?"""
        if isinstance(value, dict):
            for key, item in value.items():
                if key in CHATTY_TRIM_KEEP_KEYS and isinstance(item, list) and item:
                    return True
            return any(NexoBot._has_kept_matches(item) for item in value.values())
        if isinstance(value, list):
            return any(NexoBot._has_kept_matches(item) for item in value)
        return False

    @staticmethod
    def _trim_nested_lists(entry: dict[str, Any]) -> None:
        """Recorta las listas que van dentro de una entrada, sin quitarla.

        El caso real es una muerte con su `present` de 1 000 logins: se dejan
        las primeras entradas y el total (`present_total`), pero la muerte y su
        `nick_matches` siguen ahí (REVIEW-R2, P1).
        """
        for key, value in list(entry.items()):
            if isinstance(value, dict):
                NexoBot._trim_nested_lists(value)
                continue
            if not isinstance(value, list):
                continue
            for item in value:
                if isinstance(item, dict):
                    NexoBot._trim_nested_lists(item)
            if key in CHATTY_TRIM_KEEP_KEYS or len(value) <= CHATTY_NESTED_LIST_MAX:
                continue
            entry[key] = value[:CHATTY_NESTED_LIST_MAX]
            entry.setdefault(f"{key}_total", len(value))

    @staticmethod
    def _shrink_texts(value: Any, limit: int = 200) -> bool:
        """Último recurso: acorta cadenas largas en vez de perder entradas."""
        changed = False
        if isinstance(value, dict):
            for key, item in list(value.items()):
                if isinstance(item, str) and len(item) > limit:
                    value[key] = item[:limit]
                    changed = True
                elif isinstance(item, (dict, list)):
                    changed = NexoBot._shrink_texts(item, limit) or changed
        elif isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, str) and len(item) > limit:
                    value[index] = item[:limit]
                    changed = True
                elif isinstance(item, (dict, list)):
                    changed = NexoBot._shrink_texts(item, limit) or changed
        return changed

    @staticmethod
    def _drop_until_fit(trimmed: dict[str, Any]) -> None:
        """Quita entradas del final hasta caber, nunca una coincidencia de nick."""
        while NexoBot._json_size(trimmed) > CHATTY_RESULT_MAX_BYTES:
            dropped = False
            for key in CHATTY_TRIM_LIST_KEYS:
                items = trimmed.get(key)
                if not isinstance(items, list) or not items:
                    continue
                if key == "deaths" and len(items) <= 1:
                    # La muerte con su cruce es el resultado: no se tira.
                    continue
                if NexoBot._has_kept_matches(items[-1]):
                    continue
                items.pop()
                dropped = True
                if NexoBot._json_size(trimmed) <= CHATTY_RESULT_MAX_BYTES:
                    return
            if not dropped and not NexoBot._shrink_texts(trimmed):
                return

    @staticmethod
    def _trim_chatty_result(name: str, result: dict[str, Any]) -> dict[str, Any]:
        """Recorta un resultado de Chatty a 32 KiB por el final (`truncated:true`).

        Trabaja sobre una **copia** y baja a las listas anidadas antes de tirar
        una entrada entera: una muerte con 1 000 presentes ya no se lleva por
        delante la lista `deaths` ni la coincidencia de nick (REVIEW-R2, P1).
        """
        if not name.startswith("chatty_") or not isinstance(result, dict):
            return result
        try:
            size = NexoBot._json_size(result)
        except (TypeError, ValueError):
            return result
        if size <= CHATTY_RESULT_MAX_BYTES:
            return result
        trimmed = copy.deepcopy(result)
        # 1) Listas anidadas dentro de cada entrada de las listas conocidas.
        for key in CHATTY_TRIM_LIST_KEYS:
            items = trimmed.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    NexoBot._trim_nested_lists(item)
        # 2) Si aun así no cabe, entradas del final (nunca una coincidencia).
        # El tope global de 512 KiB de `MAX_TOOL_RESULTS_BYTES` sigue aparte.
        NexoBot._drop_until_fit(trimmed)
        for key in CHATTY_TRIM_LIST_KEYS:
            if trimmed.get(key) == []:
                trimmed.pop(key, None)
        trimmed["truncated"] = True
        return trimmed

    def run_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Ejecuta una herramienta; un fallo vuelve al modelo como texto."""
        try:
            if name in ("list_tasks", "task_detail"):
                denied = self._tasks_gate()
                if denied is not None:
                    return denied
                if name == "list_tasks":
                    return self._list_tasks(args)
                return self._task_detail(args)
            if name.startswith("chatty_"):
                denied = self._chatty_gate(name)
                if denied is not None:
                    return denied
                if name == "chatty_channels":
                    return self._chatty_channels()
                if name == "chatty_present":
                    return self._chatty_present(args)
                if name == "chatty_search":
                    return self._chatty_search(args)
                if name == "chatty_player_watch":
                    return self._chatty_player_watch(args)
                if name == "chatty_present_at":
                    return self._chatty_present_at(args)
                if name == "chatty_cross_deaths":
                    return self._chatty_cross_deaths(args)
            if name == "list_servers":
                return {"servers": self.central.servers_json()}
            if name == "server_state":
                return self._server_state(str(args.get("server_id") or ""))
            if name in ("list_files", "search_files", "read_file"):
                return self._fs_tool(name, args)
            return {"error": f"herramienta desconocida: {name}"}
        except NexoBotError as exc:
            return {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - el modelo decide qué hacer
            return {"error": f"la herramienta {name} falló ({exc.__class__.__name__})"}

    def _server_state(self, server_id: str) -> dict[str, Any]:
        spec = self.spec.server(server_id)
        if spec is None:
            return {"error": f"servidor desconocido: {server_id!r}"}
        snap = self.central.store.latest(server_id)
        status = self.central.server_status(server_id)
        incidents = self.central.store.agent_incidents(server_id)
        for incident in incidents:
            details = incident["details"]
            if isinstance(details.get("group_name"), str):
                details["group_name"] = visible_name(details["group_name"])
        base: dict[str, Any] = {
            "server_id": server_id,
            "name": spec.name,
            "map": spec.map,
            "status": status,
            "online_players": [],
            "groups": [],
            "open_incidents": incidents,
            "bans": None,
        }
        if snap is None:
            return base
        state = snap.get("state") if isinstance(snap.get("state"), dict) else {}
        base["online_players"] = [
            {
                "steam64": str(player.get("steam64") or ""),
                "name": str(player.get("dayz_name") or player.get("name") or ""),
            }
            for player in state.get("players") or []
            if isinstance(player, dict) and player.get("online") is True
        ]
        base["groups"] = [
            {
                "id": str(group.get("id") or ""),
                "name": visible_name(str(group.get("name") or "")),
                "members": int(group.get("member_count") or 0),
                "members_online": int(group.get("members_online") or 0),
            }
            for group in state.get("groups") or []
            if isinstance(group, dict)
        ]
        # Los bans, si el agente los publica en su foto; si no, quedan en null.
        raw_bans = state.get("bans")
        base["bans"] = raw_bans if isinstance(raw_bans, (list, dict)) else None
        return base

    def _fs_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Encola la orden `fs_*` en el central y espera el resultado del agente."""
        server_id = str(args.get("server_id") or "").strip()
        if self.spec.server(server_id) is None:
            return {"error": f"servidor desconocido: {server_id!r}"}
        path = args.get("path")
        path = "" if path is None else str(path)
        if name == "list_files":
            kind, command_args = "fs_list", {"path": path}
        elif name == "search_files":
            text = args.get("text")
            if not isinstance(text, str) or not text.strip():
                return {"error": "search_files necesita `text`"}
            kind = "fs_search"
            command_args = {
                "path": path,
                "text": text,
                "glob": str(args.get("glob") or "*"),
            }
        else:  # read_file
            offset = args.get("offset", 0)
            limit = args.get("limit", 65536)
            kind = "fs_read"
            command_args = {
                "path": path,
                "offset": int(offset) if isinstance(offset, int) and not isinstance(offset, bool) else 0,
                "limit": int(limit) if isinstance(limit, int) and not isinstance(limit, bool) else 65536,
            }
        try:
            command = self.central.commands.submit(
                server_id, kind, command_args, issued_by=BOT_ID
            )
        except Exception as exc:  # noqa: BLE001 - InvalidCommand u otra forma rara
            return {"error": f"orden rechazada: {exc}"}
        wait = float(self.spec.command_wait_seconds)
        state = self.central.commands.wait_result(command.id, wait)
        if state is None:
            return {"error": "el agente no respondió a tiempo"}
        result = state.get("result") or {}
        if not result.get("ok"):
            return {"error": str(result.get("detail") or "el agente rechazó la lectura")}
        return result.get("data") or {}

    # -- herramientas de Chatty (PLAN-FINAL §4.C) -------------------------
    def _author_perm_error(self, perm: str) -> dict[str, Any] | None:
        """Permiso del **autor** de la mención (no del modelo ni del bot).

        La respuesta del bot la lee todo el chat, así que las herramientas no
        pueden fiarse de quien las pide: se comprueba `perm` del autor que
        mencionó al bot (el dueño lo tiene implícito).
        """
        central = self.central
        author = str(self._author or "")
        if not author:
            return {
                "error": f"no consta quién ha hecho la mención: no puedo comprobar {perm}"
            }
        perms = central.perms_of(author)
        if not central.is_owner(author) and perm not in perms:
            return {"error": f"quien te ha preguntado no tiene {perm}"}
        # La baja del panel cierra sesiones pero no retira los permisos
        # concedidos (`users.set_disabled`), así que una mención encolada antes
        # de la baja seguiría autorizada: se comprueba la ficha en cada
        # herramienta, no solo el permiso. Si la ficha no se puede leer, se
        # deniega (fallar cerrado): sin BD de usuarios no hay puerta.
        try:
            record = users_mod.get(central.cfg.db_path, author)
        except Exception:  # noqa: BLE001 - la puerta no adivina
            logger.warning("NexoBot: no se pudo leer la ficha de %s: se deniega", author)
            return {"error": "no se pudo comprobar la ficha de quien te ha preguntado"}
        if record is not None and bool(record.get("disabled")):
            return {"error": "quien te ha preguntado tiene la cuenta deshabilitada"}
        return None

    def _chatty_gate(self, name: str) -> dict[str, Any] | None:
        """Permiso del **autor** de la mención (no del modelo ni del bot).

        Se comprueba `chatty.view` del autor que mencionó al bot (y `map.view`
        además para `chatty_cross_deaths`).
        """
        if not self.chatty_enabled:
            return {"error": "Chatty no está activado en este central"}
        denied = self._author_perm_error("chatty.view")
        if denied is not None:
            return denied
        author = str(self._author or "")
        if (
            name == "chatty_cross_deaths"
            and not self.central.is_owner(author)
            and "map.view" not in self.central.perms_of(author)
        ):
            return {"error": "quien te ha preguntado no tiene map.view (lo exige chatty_cross_deaths)"}
        return None

    # -- herramientas de tareas (kanban) ----------------------------------
    def _tasks_gate(self) -> dict[str, Any] | None:
        """Gate de las herramientas de tareas: `tasks.view` del autor."""
        return self._author_perm_error("tasks.view")

    def _can_view_tasks(self) -> bool:
        """¿Se publican las herramientas de tareas? `tasks.view` del autor, sin lanzar."""
        if self.central is None:
            return False
        try:
            return self._tasks_gate() is None
        except Exception:  # noqa: BLE001 - sin datos, no se ofrecen
            return False

    def _task_boards(self) -> list[tuple[str, str]]:
        """Tableros con su nombre visible: «Panel» primero y luego los servidores."""
        boards: list[tuple[str, str]] = [(PANEL_BOARD_ID, "Panel")]
        for server in self.spec.servers:
            boards.append((str(server.id), str(server.name or server.id)))
        return boards

    def _task_board(self, raw: Any) -> tuple[str, str] | None:
        """Tablero de un `server_id` de herramienta; `None` si no existe."""
        value = str(raw or "").strip()
        if not value:
            return None
        if value == PANEL_BOARD_ID or value.lower() == "panel":
            return (PANEL_BOARD_ID, "Panel")
        spec = self.spec.server(value)
        if spec is None:
            return None
        return (str(spec.id), str(spec.name or spec.id))

    @staticmethod
    def _task_row(
        board_id: str,
        board_name: str,
        task: Mapping[str, Any],
        directory: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        """Fila compacta de una tarea para `list_tasks`."""
        from .chatty import iso

        column = str(task.get("column") or "")
        assignee = task.get("assignee") if isinstance(task.get("assignee"), dict) else {}
        return {
            "server_id": board_id,
            "board": board_name,
            "task_id": int(task["id"]),
            "title": str(task.get("title") or ""),
            "column": column,
            "status": _COLUMN_LABELS.get(column, column),
            "assignee": str(assignee.get("name") or "") or None,
            "label": task.get("label") or None,
            "created_at": iso(task.get("created_at")),
            "updated_at": iso(task.get("updated_at")),
            "comments": int(task.get("comment_count") or 0),
        }

    def _list_tasks(self, args: dict[str, Any]) -> dict[str, Any]:
        """Tareas de un tablero o de todos, con filtros y tope de 16 KiB."""
        central = self.central
        raw_server = str(args.get("server_id") or "").strip()
        board_filter: tuple[str, str] | None = None
        if raw_server:
            board_filter = self._task_board(raw_server)
            if board_filter is None:
                return {"error": f"servidor desconocido: {raw_server!r}"}
        column = str(args.get("column") or "").strip().lower()
        if column and column not in _COLUMN_LABELS:
            return {"error": f"columna desconocida: {column!r}"}
        raw_assignee = str(args.get("assignee") or "").strip()
        assignee: str | None = raw_assignee or None
        if assignee is not None and assignee.lower() == "me":
            assignee = str(self._author or "") or None
        query = str(args.get("query") or "").strip().lower()
        limit = args.get("limit")
        size = TASKS_DEFAULT_LIMIT
        if isinstance(limit, int) and not isinstance(limit, bool):
            size = max(1, min(int(limit), TASKS_MAX_LIMIT))
        _, directory, assignables = central.task_directory()
        boards = [board_filter] if board_filter is not None else self._task_boards()
        rows: list[dict[str, Any]] = []
        for board_id, board_name in boards:
            for task in central.tasks.list_tasks(
                board_id, None, directory=directory, assignables=assignables
            ):
                if column and str(task.get("column") or "") != column:
                    continue
                if assignee is not None and not _assignee_matches(task.get("assignee"), assignee):
                    continue
                if query:
                    haystack = f"{task.get('title') or ''} {task.get('body') or ''}".lower()
                    if query not in haystack:
                        continue
                rows.append(self._task_row(board_id, board_name, task, directory))
        total = len(rows)
        shown = rows[:size]
        result: dict[str, Any] = {
            "total": total,
            "returned": len(shown),
            "truncated": len(shown) < total,
            "tasks": shown,
        }
        return self._trim_tasks_result(result)

    @staticmethod
    def _trim_tasks_result(result: dict[str, Any]) -> dict[str, Any]:
        """Recorta las tareas del final a `TASKS_RESULT_MAX_BYTES` (16 KiB)."""
        try:
            size = NexoBot._json_size(result)
        except (TypeError, ValueError):
            return result
        if size <= TASKS_RESULT_MAX_BYTES:
            return result
        trimmed = dict(result)
        tasks = list(trimmed.get("tasks") or [])
        trimmed["truncated"] = True
        while tasks and NexoBot._json_size({**trimmed, "tasks": tasks}) > TASKS_RESULT_MAX_BYTES:
            tasks.pop()
        trimmed["tasks"] = tasks
        trimmed["returned"] = len(tasks)
        return trimmed

    def _task_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        """Detalle de una tarea y sus últimos 10 comentarios (texto a 500)."""
        from .chatty import iso

        board = self._task_board(args.get("server_id"))
        if board is None:
            return {"error": f"servidor desconocido: {str(args.get('server_id') or '')!r}"}
        board_id, board_name = board
        raw_id = args.get("task_id")
        task_id: int | None = None
        if isinstance(raw_id, int) and not isinstance(raw_id, bool):
            task_id = raw_id
        elif isinstance(raw_id, str) and raw_id.strip():
            try:
                task_id = int(raw_id.strip())
            except ValueError:
                task_id = None
        if task_id is None:
            return {"error": "task_id inválido"}
        _, directory, assignables = self.central.task_directory()
        detail = self.central.tasks.task_detail(
            board_id, task_id, None, directory=directory, assignables=assignables
        )
        if detail is None:
            return {"error": f"tarea no encontrada: {task_id}"}
        task = detail["task"]
        comments = detail["comments"][-TASK_DETAIL_MAX_COMMENTS:]
        rows: list[dict[str, Any]] = []
        for comment in comments:
            raw_author = comment.get("author")
            author: dict[str, Any] = raw_author if isinstance(raw_author, dict) else {}
            rows.append(
                {
                    "author": str(author.get("name") or author.get("steam64") or ""),
                    "created_at": iso(comment.get("created_at")),
                    "text": str(comment.get("text") or "")[:TASK_COMMENT_TEXT_CHARS],
                }
            )
        assignee = task.get("assignee") if isinstance(task.get("assignee"), dict) else {}
        created_by = task.get("created_by") if isinstance(task.get("created_by"), dict) else {}
        creator = str(created_by.get("name") or "").strip()
        if not creator:
            creator_id = str(created_by.get("steam64") or "")
            info = directory.get(creator_id) or {}
            creator = str(info.get("name") or creator_id)
        column = str(task.get("column") or "")
        return {
            "server_id": board_id,
            "board": board_name,
            "task_id": int(task["id"]),
            "title": str(task.get("title") or ""),
            "description": str(task.get("body") or ""),
            "column": column,
            "status": _COLUMN_LABELS.get(column, column),
            "label": task.get("label") or None,
            "assignee": str(assignee.get("name") or "") or None,
            "created_by": creator,
            "created_at": iso(task.get("created_at")),
            "updated_at": iso(task.get("updated_at")),
            "comment_count": int(task.get("comment_count") or 0),
            "comments": rows,
        }

    def _chatty_channel(self, login: Any) -> dict[str, Any] | None:
        text = str(login or "").strip().lower()
        if not text:
            return None
        return self.central.chatty_store.channel_by_login(text)

    def _chatty_channel_filter(self, value: Any) -> list[dict[str, Any]]:
        """Las herramientas JSON filtran por login en lugar de id."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return []
        values = value if isinstance(value, list) else [value]
        if not all(isinstance(item, str) for item in values):
            raise NexoBotError("channel debe contener logins de Chatty")
        logins = [part.strip().lower() for item in values for part in item.split(",")]
        if len(logins) > MAX_FILTER_CHANNELS:
            raise NexoBotError(f"channel admite como máximo {MAX_FILTER_CHANNELS} valores")
        channels = []
        for login in dict.fromkeys(logins):
            channel = self._chatty_channel(login)
            if channel is None:
                raise NexoBotError("canal de Chatty desconocido")
            channels.append(channel)
        return channels

    def _chatty_channels(self) -> dict[str, Any]:
        store = self.central.chatty_store
        service = self.central.chatty
        channels = []
        for row in store.channels(enabled_only=True):
            status = service.channel_status(int(row["id"])) or row.get("status") or {}
            channels.append(
                {
                    "login": str(row["login"]),
                    "mode": status.get("mode"),
                    "live": status.get("live"),
                    "viewer_count": status.get("viewer_count"),
                    "present": status.get("present"),
                    "coverage": status.get("coverage"),
                    "error": status.get("error") or "",
                    "account": (row.get("account") or {}).get("login") or None,
                }
            )
        return {"approximate": True, "note": APPROX_NOTE, "channels": channels}

    def _chatty_present(self, args: dict[str, Any]) -> dict[str, Any]:
        channels = self._chatty_channel_filter(args.get("channel"))
        if not channels:
            return {"error": "canal de Chatty desconocido"}
        limit = args.get("limit")
        size = 200
        if isinstance(limit, int) and not isinstance(limit, bool):
            size = max(1, min(int(limit), 200))
        store = self.central.chatty_store
        viewers, total = store.present(
            channel_ids=[int(channel["id"]) for channel in channels],
            q=str(args.get("q") or "").strip() or None,
            limit=size,
        )
        result = {
            "approximate": True,
            "total": total,
            "viewers": viewers,
            "note": APPROX_NOTE,
        }
        if len(channels) == 1:
            channel = channels[0]
            status = self.central.chatty.channel_status(int(channel["id"])) or {}
            result.update(
                channel=channel["login"], mode=status.get("mode"),
                live=status.get("live"), viewer_count=status.get("viewer_count"),
            )
        else:
            result["channels"] = [channel["login"] for channel in channels]
        return result

    def _chatty_search(self, args: dict[str, Any]) -> dict[str, Any]:
        from .chatty import KINDS, parse_stamp

        store = self.central.chatty_store
        channels = self._chatty_channel_filter(args.get("channel"))
        kinds_raw = args.get("kinds")
        kinds: list[str] | None = None
        if isinstance(kinds_raw, list) and kinds_raw:
            kinds = [str(item).strip().lower() for item in kinds_raw if str(item).strip()]
            unknown = [item for item in kinds if item not in KINDS]
            if unknown:
                return {"error": f"tipo de evento desconocido: {unknown[0]}"}
        moment = float(self.central.clock())
        since: float | None = None
        until: float | None = None
        minutes = args.get("since_minutes")
        if isinstance(minutes, int) and not isinstance(minutes, bool) and minutes > 0:
            since = moment - min(int(minutes), 43_200) * 60.0
        for label, value in (("since", args.get("since")), ("until", args.get("until"))):
            if value is None or str(value).strip() == "":
                continue
            try:
                stamp = parse_stamp(value)
            except ValueError:
                return {"error": f"{label} no es un instante válido"}
            if label == "since":
                since = stamp
            else:
                until = stamp
        limit = args.get("limit")
        size = 100
        if isinstance(limit, int) and not isinstance(limit, bool):
            size = max(1, min(int(limit), 100))
        body = store.events(
            channel_ids=[int(channel["id"]) for channel in channels] or None,
            kinds=kinds,
            q=str(args.get("q") or "").strip() or None,
            user=str(args.get("user") or "").strip().lower() or None,
            since=since,
            until=until,
            limit=size,
        )
        events = []
        for event in body["events"]:
            user = dict(event.get("user") or {})
            events.append(
                {
                    "at": event.get("at"),
                    "channel": (event.get("channel") or {}).get("login"),
                    "kind": event.get("kind"),
                    "user": user.get("login"),
                    "name": user.get("name"),
                    "text": str(event.get("text") or "")[:CHATTY_EVENT_TEXT_CHARS],
                }
            )
        return {
            "events": events,
            "kinds": body["kinds"],
            "matched": body["matched"],
            "next_before": body["next_before"],
        }

    def _chatty_player_watch(self, args: dict[str, Any]) -> dict[str, Any]:
        from ..config import STEAM64_RE

        store = self.central.chatty_store
        config = self.central.chatty.config
        hours = args.get("hours")
        window = 24.0
        if isinstance(hours, int) and not isinstance(hours, bool):
            window = float(max(1, min(int(hours), 168)))
        moment = float(self.central.clock())
        since = moment - window * 3600.0
        targets: list[str] = []
        steam64 = str(args.get("steam64") or "").strip()
        if steam64:
            if not STEAM64_RE.fullmatch(steam64):
                return {"error": "steam64 inválido"}
            targets = [steam64]
        else:
            name = str(args.get("name") or "").strip()
            if not name:
                return {"error": "hace falta `steam64` o `name`"}
            targets = store.steam64s_for_name(
                name,
                threshold=float(config.match_threshold),
                min_length=int(config.min_name_length),
            )
        if not targets:
            return {"matches": [], "note": "ningún jugador con ese nombre en el histórico"}
        matches: list[dict[str, Any]] = []
        # Una consulta por canal y no por coincidencia, que pueden ser mil.
        presences_by_channel: dict[int, set[str]] = {}
        for steam64 in targets[:10]:
            for item in store.matches(steam64=steam64, since=since, limit=100):
                channel_id = int((item.get("channel") or {}).get("id") or 0)
                if channel_id not in presences_by_channel:
                    presences_by_channel[channel_id] = {
                        str(row["user_login"])
                        for row in store.open_presence_rows(channel_id)
                    }
                present = str(item["viewer_login"]) in presences_by_channel[channel_id]
                matches.append({**item, "present_now": present})
        return {
            "steam64s": targets[:10],
            "hours": window,
            "approximate": True,
            "matches": matches,
            "note": "una coincidencia de nick es un indicio, no una prueba",
        }

    def _chatty_present_at(self, args: dict[str, Any]) -> dict[str, Any]:
        from .chatty import iso, parse_stamp

        channel = self._chatty_channel(args.get("channel"))
        if channel is None:
            return {"error": "canal de Chatty desconocido"}
        try:
            at = parse_stamp(args.get("at"))
        except ValueError:
            return {"error": "`at` no es un instante válido"}
        window = args.get("window_seconds")
        seconds = 0.0
        if isinstance(window, int) and not isinstance(window, bool):
            seconds = float(max(0, min(int(window), 3600)))
        store = self.central.chatty_store
        channel_id = int(channel["id"])
        rows = store.viewers_at(channel_id, at, window_seconds=seconds)
        viewers = [
            {
                "login": str(row["user_login"]),
                "name": str(row["user_name"] or ""),
                "since": iso(row["first_seen"]),
                "until": iso(row["left_at"]) if row["left_at"] else None,
                "sources": [item for item in str(row["sources"] or "").split(",") if item],
            }
            for row in rows
        ]
        written = store.events(
            channel_ids=[channel_id],
            kinds=["message"],
            since=at - seconds,
            until=at + seconds,
            limit=100,
        )["events"]
        return {
            "channel": channel["login"],
            "at": iso(at),
            "window_seconds": seconds,
            "approximate": True,
            "total": len(viewers),
            "viewers": viewers,
            "messages": [
                {
                    "at": iso(item.get("at")),
                    "user": (item.get("user") or {}).get("login"),
                    "text": str(item.get("text") or "")[:CHATTY_EVENT_TEXT_CHARS],
                }
                for item in written
            ],
            "note": APPROX_NOTE,
        }

    def _chatty_cross_deaths(self, args: dict[str, Any]) -> dict[str, Any]:
        from .chatty import parse_stamp
        from .chatty_match import find_matches

        store = self.central.chatty_store
        config = self.central.chatty.config
        try:
            since = parse_stamp(args.get("since"))
            until = parse_stamp(args.get("until"))
        except ValueError:
            return {"error": "since/until no son instantes válidos"}
        if until <= since:
            return {"error": "`until` tiene que ser posterior a `since`"}
        if until - since > 7 * 86400:
            return {"error": "la ventana no puede pasar de 7 días"}
        channels = self._chatty_channel_filter(args.get("channel"))
        steam64 = str(args.get("steam64") or "").strip()
        targets = {steam64} if steam64 else set()
        targets.update(str(row["streamer_steam64"]) for row in channels if row.get("streamer_steam64"))
        if not targets or (not steam64 and any(not row.get("streamer_steam64") for row in channels)):
            return {"error": "hace falta `steam64` o un canal con `streamer_steam64`"}
        candidates = channels or [
            row for row in store.channels(enabled_only=True)
            if str(row.get("streamer_steam64") or "") in targets
        ]
        deaths: list[dict[str, Any]] = []
        truncated = False
        for server in self.central.spec.servers:
            # La víctima se filtra **en SQLite** (json_extract sobre el payload)
            # antes del límite: pedir las 1 000 muertes más recientes y filtrar
            # después dejaba fuera las del jugador consultado en cuanto otro
            # jugador moría más veces dentro de la ventana.
            for target in sorted(targets):
                body = self.central.store.events(
                    server.id,
                    since=since,
                    until=until,
                    categories=["death"],
                    steam64=target,
                    limit=1000,
                )
                if int(body.get("matched") or 0) > len(body["events"]):
                    truncated = True
                for event in body["events"]:
                    victim = str(event.get("steam64") or "")
                    if victim not in targets:
                        continue
                    at = event.get("t")
                    if not isinstance(at, (int, float)) or isinstance(at, bool):
                        continue
                    killer = _killer_of(str(event.get("text") or ""))
                    entry: dict[str, Any] = {
                        "server_id": server.id,
                        "at": float(at),
                        "victim": {"steam64": victim, "name": str(event.get("name") or "")},
                        "text": str(event.get("text") or "")[:CHATTY_EVENT_TEXT_CHARS],
                        "killer_name": killer,
                        "channels": [],
                    }
                    for row in candidates:
                        streamer = str(row.get("streamer_steam64") or "")
                        # Solo se cruza cada streamer con su chat, salvo que se
                        # haya pedido cruzar a un jugador con canales concretos.
                        if streamer != victim and not (channels and steam64 == victim):
                            continue
                        viewers = store.viewers_at(int(row["id"]), float(at))
                        matches: list[dict[str, Any]] = []
                        if killer:
                            players = {"killer": [(_norm_loose(killer), killer, "evento")]}
                            matches = find_matches(
                                players,
                                [
                                    {
                                        "user_login": str(item["user_login"]),
                                        "user_name": str(item["user_name"] or ""),
                                        "first_seen": float(item["first_seen"]),
                                    }
                                    for item in viewers
                                ],
                                threshold=float(config.match_threshold),
                                min_name_length=int(config.min_name_length),
                                ignore_names=config.ignore_names,
                            )
                        entry["channels"].append(
                            {
                                "channel": str(row["login"]),
                                "present": [
                                    {
                                        "login": str(item["user_login"]),
                                        "name": str(item["user_name"] or ""),
                                    }
                                    for item in viewers
                                ],
                                "nick_matches": matches,
                            }
                        )
                    deaths.append(entry)
        deaths.sort(key=lambda item: (item["at"], item["server_id"], item["victim"]["steam64"]))
        return {
            "since": since,
            "until": until,
            "targets": sorted(targets),
            "deaths": deaths,
            "truncated": truncated,
            "note": (
                "el asesino solo viene como nombre en el texto del evento: "
                "`killer_name` es lo que se pudo extraer y puede faltar"
            ),
        }


#: Texto fijo de aproximación (la UI y las herramientas dicen lo mismo).
APPROX_NOTE = (
    "Lista de cuentas de Twitch con el chat conectado: quien mira sin iniciar "
    "sesión o con el chat cerrado no aparece, y una coincidencia de nick no "
    "prueba nada"
)


def _norm_loose(name: str) -> str:
    """Normalización laxa de Chatty (import perezoso: evita un ciclo de módulos)."""
    from .chatty import normalize_loose

    return normalize_loose(name)


def _assignee_matches(assignee: Any, wanted: str) -> bool:
    """¿El asignado de una tarea coincide con el filtro?

    `none`/`sin asignar` pide las tareas sin asignar; si no, vale el Steam64
    exacto o un trozo del nombre sin distinguir mayúsculas.
    """
    needle = str(wanted or "").strip().lower()
    if needle in ("none", "sin asignar"):
        return not assignee
    if not isinstance(assignee, dict) or not assignee:
        return False
    steam64 = str(assignee.get("steam64") or "")
    name = str(assignee.get("name") or "")
    return str(wanted) == steam64 or needle == name.lower() or needle in name.lower()


def _killer_of(text: str) -> str:
    """Nombre del asesino si el texto del evento lo trae (`por el jugador "X"`)."""
    match = re.search(r'por\s+el jugador\s+"([^"]+)"', str(text or ""), re.IGNORECASE)
    if match:
        return match.group(1).strip()
    match = re.search(r"por\s+([^,.]+?)(?:\s+con\s+|\s+a\s+\d|\s*[,.]|$)", str(text or ""))
    if match:
        candidate = match.group(1).strip().strip('"')
        if candidate and not candidate.lower().startswith("un infectado"):
            return candidate
    return ""
