"""NexoBot: el agente de IA del chat del central (BRIEF v2.1 §4).

Un solo trabajo a la vez, en un hilo propio, con las menciones en cola FIFO:

- se dispara **solo** cuando un mensaje menciona a `nexobot`;
- lo que escribe él mismo no lo vuelve a disparar;
- el contexto es el fichero de agente (`system`), la lista de servidores con su
  estado y los últimos `context_messages` mensajes del chat;
- herramientas (tool calls OpenAI): `list_servers`, `server_state`,
  `list_files`, `search_files` y `read_file`. Las tres últimas encolan `fs_*`
  por la cola del central y esperan el resultado del agente, igual que las
  rutas de la interfaz;
- HTTP con `urllib`, sin redirecciones y sin proxies del sistema (mismo patrón
  que `sgpanel/agent/runner.py`), con `timeout_seconds` de tope;
- la respuesta final se publica en el chat como `nexobot`, recortada.

El token vive en la variable de entorno `token_env` (nunca en el TOML, la BD,
el log ni el mensaje de error) y no se manda cabecera si está vacía.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import queue
import ssl
import threading
import urllib.error
import urllib.request
from typing import Any, Mapping

from .chat import BOT_ID, BOT_NAME, mention_ids

logger = logging.getLogger("sgpanel.nexobot")

#: Tope de la respuesta publicada (BRIEF §4).
MAX_REPLY_CHARS = 4000

#: Prefijo de la línea de error publicada en el chat (BRIEF §4).
ERROR_PREFIX = "No he podido contestar: "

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
        """Encola la mención si toca. `False` si no se dispara."""
        if not self.enabled:
            return False
        author = message.get("author") or {}
        if str(author.get("id") or "") == BOT_ID:
            return False
        if BOT_ID not in (message.get("mentions") or []):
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
            try:
                try:
                    text = self.answer(message)
                except NexoBotError as exc:
                    text = ERROR_PREFIX + str(exc)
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
                with self._lock:
                    self._busy = False
                self._queue.task_done()

    # -- publicación ------------------------------------------------------
    def publish(self, text: str) -> dict[str, Any]:
        """Publica un mensaje de NexoBot en el chat (nunca se dispara a sí mismo)."""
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
        budget = max(1, int(self.config.max_tool_rounds)) * TOOL_CALLS_PER_ROUND_BUDGET
        while True:
            body = self._request(messages)
            message = self._message_of(body)
            content = str(message.get("content") or "").strip()
            tool_calls = message.get("tool_calls")
            if not isinstance(tool_calls, list) or not tool_calls:
                if not content:
                    raise NexoBotError("el modelo no devolvió texto")
                return content
            if rounds >= int(self.config.max_tool_rounds):
                raise NexoBotError("se agotaron las rondas de herramientas")
            assistant_message = {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
            # P1-4/R2: el tope cuenta todo lo que crece `messages` (el propio
            # `assistant` con sus `tool_calls` y cada resultado con su
            # `tool_call_id`), no solo el texto de las herramientas.
            added_bytes += _message_bytes(assistant_message)
            if added_bytes > MAX_TOOL_RESULTS_BYTES:
                raise NexoBotError("demasiado resultado de herramientas en la respuesta")
            messages.append(assistant_message)
            # P1-4: como mucho `MAX_TOOL_CALLS_PER_ROUND` por ronda y un
            # presupuesto total por respuesta. Las sobrantes no se ejecutan: se
            # contestan al modelo con un error para que sepa que no hubo efecto.
            allowed = max(0, min(MAX_TOOL_CALLS_PER_ROUND, budget - executed))
            for index, call in enumerate(tool_calls):
                if index < allowed and executed < budget:
                    executed += 1
                    tool_message = self._tool_message(call)
                else:
                    tool_message = self._limit_message(call)
                added_bytes += _message_bytes(tool_message)
                if added_bytes > MAX_TOOL_RESULTS_BYTES:
                    raise NexoBotError("demasiado resultado de herramientas en la respuesta")
                messages.append(tool_message)
            rounds += 1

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
            history = self.central.chat.recent(int(self.config.context_messages))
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

    def _request(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {
            "model": self.config.model,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": "auto",
        }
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
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "content": json.dumps(result, ensure_ascii=False),
        }

    def run_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Ejecuta una herramienta; un fallo vuelve al modelo como texto."""
        try:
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
        base: dict[str, Any] = {
            "server_id": server_id,
            "name": spec.name,
            "map": spec.map,
            "status": status,
            "online_players": [],
            "groups": [],
            "open_incidents": self.central.store.agent_incidents(server_id),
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
                "name": str(group.get("name") or ""),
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
