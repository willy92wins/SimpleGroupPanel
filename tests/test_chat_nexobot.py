"""NexoBot contra un modelo HTTP falso (BRIEF v2.1 §4).

El test levanta un servidor HTTP local que hace de endpoint
OpenAI-compatible y comprueba el comportamiento completo:

- responde a una mención y publica como `nexobot`;
- hace una ronda de herramienta `read_file` contra el `CommandExecutor` real
  del agente (justificación en `ENTREGA.md`: ejercita la orden real, el
  confinamiento de rutas y el ida y vuelta de la cola del central, sin montar
  una segunda app ASGI);
- tope de rondas;
- error de red;
- no se dispara a sí mismo;
- no manda `Authorization` a una redirección.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

from sgpanel.agent.commands import CommandExecutor
from sgpanel.central.chat import BOT_ID
from sgpanel.central.nexobot import DEFAULT_AGENT_TEXT, NexoBot, UrllibNexoBotTransport

from .central_helpers import (
    T0,
    central_client,
    make_central_config,
    post,
    principal,
    wait_until,
)
from .chatty_helpers import Clock
from .conftest import make_config
from .groups_helpers import GROUP, OTHER_GROUP, TEMP, SnapshotBench, group_row, member


# -- servidor HTTP falso ---------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    def _handle(self) -> None:
        server = self.server
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError):
            body = {}
        server.requests.append(  # type: ignore[attr-defined]
            {"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body}
        )
        replies = server.replies  # type: ignore[attr-defined]
        reply = replies.pop(0) if replies else server.default  # type: ignore[attr-defined]
        if isinstance(reply, tuple) and reply[0] == "redirect":
            self.send_response(302)
            self.send_header("Location", reply[1])
            self.end_headers()
            return
        payload = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:  # noqa: N802 - nombre del protocolo
        self._handle()

    def do_GET(self) -> None:  # noqa: N802 - una redirección 302 llega como GET
        self._handle()

    def log_message(self, *_args: Any) -> None:  # silencio en la salida de pytest
        pass


class ModelServer:
    """Endpoint falso: guarda las peticiones y responde con un guion."""

    def __init__(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.requests = []  # type: ignore[attr-defined]
        self.httpd.replies = []  # type: ignore[attr-defined]
        self.httpd.default = content("sin guion")  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def requests(self) -> list[dict[str, Any]]:
        return self.httpd.requests  # type: ignore[attr-defined]

    @property
    def replies(self) -> list[Any]:
        return self.httpd.replies  # type: ignore[attr-defined]

    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/v1/chat/completions"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def content(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def tool_call(name: str, args: dict[str, Any], call_id: str = "call_1") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(args, ensure_ascii=False),
                            },
                        }
                    ],
                }
            }
        ]
    }


@contextlib.contextmanager
def model_server() -> Iterator[ModelServer]:
    server = ModelServer()
    try:
        yield server
    finally:
        server.close()


def _cfg(tmp_path: Path, server: ModelServer | None, **nexobot: Any):
    table: dict[str, Any] = {
        "enabled": True,
        "url": server.url() if server is not None else "http://127.0.0.1:1/v1/chat/completions",
        "model": "modelo-prueba",
        "timeout_seconds": 5,
    }
    table.update(nexobot)
    cfg = make_central_config(
        tmp_path, central={"nexobot": table, "command_wait_seconds": 5}
    )
    # El test sondea el chat mientras NexoBot trabaja; el límite por IP no es
    # lo que se prueba aquí y ahogaría el sondeo.
    cfg.ratelimit.per_ip_per_minute = 100_000
    cfg.ratelimit.login_per_ip_per_minute = 100_000
    return cfg


def _bot_messages(client) -> list[dict[str, Any]]:
    messages = client.get(
        "/api/chat/messages", params={"channel": "nexobot"}
    ).json()["messages"]
    return [item for item in messages if item["author"]["id"] == BOT_ID]


def _wait_bot(client, timeout: float = 10.0) -> dict[str, Any]:
    assert wait_until(lambda: bool(_bot_messages(client)), timeout), "NexoBot no respondió"
    assert wait_until(
        lambda: client.get("/api/chat/messages", params={"channel": "nexobot"}).json()[
            "bot_busy"
        ]
        is False,
        timeout,
    ), "NexoBot siguió ocupado"
    return _bot_messages(client)[-1]


def _send(client, text: str):
    """Mensaje en el canal `nexobot` (el único donde el bot responde)."""
    return post(client, "/api/chat/messages", {"text": text, "channel": "nexobot"})


# -- responde a una mención ------------------------------------------------


def test_answers_a_mention_and_publishes_as_nexobot(tmp_path: Path) -> None:
    with model_server() as server:
        server.replies.append(content("Hola, soy NexoBot."))
        cfg = _cfg(tmp_path, server)
        with central_client(cfg, principal(owner=True)) as client:
            sent = post(
                client, "/api/chat/messages", {"text": "@NexoBot hola", "channel": "nexobot"}
            )
            assert sent.status_code == 200, sent.text

            message = _wait_bot(client)
            assert message["text"] == "Hola, soy NexoBot."
            assert message["author"] == {"id": BOT_ID, "name": "NexoBot", "bot": True}
            assert message["channel"] == "nexobot"
            listing = client.get("/api/chat/messages").json()
            assert listing["bot_busy"] is False

    assert len(server.requests) == 1
    body = server.requests[0]["body"]
    assert body["model"] == "modelo-prueba"
    assert body["tool_choice"] == "auto"
    assert [tool["function"]["name"] for tool in body["tools"]] == [
        "list_servers",
        "server_state",
        "list_files",
        "search_files",
        "read_file",
        "list_tasks",
        "task_detail",
    ]
    system = body["messages"][0]
    assert system["role"] == "system" and "NexoBot" in system["content"]
    assert any("nexo-1" in item["content"] for item in body["messages"][1:])
    # Sin variable de entorno no hay cabecera.
    assert not any(key.lower() == "authorization" for key in server.requests[0]["headers"])


def test_agent_file_is_read_on_every_answer(tmp_path: Path) -> None:
    with model_server() as server:
        server.replies.extend([content("uno"), content("dos")])
        cfg = _cfg(tmp_path, server)
        with central_client(cfg, principal(owner=True)) as client:
            agent_file = cfg.data_dir / "nexobot.md"
            assert agent_file.is_file(), "el fichero de agente se crea al arrancar"
            assert DEFAULT_AGENT_TEXT.strip() in agent_file.read_text(encoding="utf-8")

            agent_file.write_text("Instrucciones nuevas del dueño.", encoding="utf-8")
            _send(client, "@NexoBot primera")
            _wait_bot(client)

    assert server.requests[0]["body"]["messages"][0]["content"] == "Instrucciones nuevas del dueño."


# -- herramientas ----------------------------------------------------------


def _start_agent(central, executor: CommandExecutor, stop: threading.Event) -> threading.Thread:
    """Agente mínimo: saca órdenes de la cola del central y publica resultados."""

    def loop() -> None:
        while not stop.is_set():
            commands = central.commands.wait_commands("nexo-1", 0.1)
            for command in commands:
                central.commands.record_results("nexo-1", [executor.handle(command)])

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return thread


def test_read_file_tool_round_uses_the_real_agent_executor(tmp_path: Path) -> None:
    with model_server() as server:
        central_cfg = _cfg(tmp_path / "central", server)
        root = tmp_path / "dayz"
        root.mkdir(parents=True)
        (root / "nota.txt").write_text("hola mundo\nsegunda linea\n", encoding="utf-8")
        agent_cfg = make_config(tmp_path / "agente", rcon_port=1)
        agent_cfg.dayz.server_dir = root
        executor = CommandExecutor(agent_cfg, groups_reader=lambda: None)

        with central_client(central_cfg, principal(owner=True)) as client:
            central = client.app.state.central
            stop = threading.Event()
            thread = _start_agent(central, executor, stop)
            try:
                server.replies.extend(
                    [
                        tool_call(
                            "read_file",
                            {"server_id": "nexo-1", "path": "nota.txt", "offset": 0, "limit": 4096},
                        ),
                        content("El fichero empieza por: hola mundo"),
                    ]
                )
                assert _send(client, "@NexoBot lee nota.txt").status_code == 200
                message = _wait_bot(client)
                assert message["text"].startswith("El fichero empieza")
            finally:
                stop.set()
                thread.join(timeout=5)

    assert len(server.requests) == 2
    second = server.requests[1]["body"]["messages"]
    tool_messages = [item for item in second if item.get("role") == "tool"]
    assert tool_messages, second
    payload = json.loads(tool_messages[0]["content"])
    assert payload["path"] == "nota.txt"
    assert "hola mundo" in payload["text"]
    assert tool_messages[0]["tool_call_id"] == "call_1"
    assistant = [item for item in second if item.get("role") == "assistant"]
    assert assistant and assistant[-1]["tool_calls"]


def test_tool_error_returns_to_the_model(tmp_path: Path) -> None:
    with model_server() as server:
        # `../fuera.txt` existe pero cae fuera de `server_dir`: el agente lo
        # rechaza y el error vuelve al modelo como texto.
        server.replies.extend(
            [
                tool_call("read_file", {"server_id": "nexo-1", "path": "../fuera.txt"}),
                content("No puedo leer ese fichero."),
            ]
        )
        cfg = _cfg(tmp_path, server)
        (tmp_path / "fuera.txt").write_text("no se debe leer", encoding="utf-8")
        agent_cfg = make_config(tmp_path / "agente", rcon_port=1)
        agent_cfg.dayz.server_dir = tmp_path / "dayz"
        (tmp_path / "dayz").mkdir()
        executor = CommandExecutor(agent_cfg, groups_reader=lambda: None)

        with central_client(cfg, principal(owner=True)) as client:
            stop = threading.Event()
            thread = _start_agent(client.app.state.central, executor, stop)
            try:
                _send(client, "@NexoBot lee fuera")
                message = _wait_bot(client)
                assert message["text"] == "No puedo leer ese fichero."
            finally:
                stop.set()
                thread.join(timeout=5)

    tool_messages = [
        item for item in server.requests[1]["body"]["messages"] if item.get("role") == "tool"
    ]
    assert "ruta no permitida" in json.loads(tool_messages[0]["content"])["error"]


def test_groups_nobody_has_named_yet_reach_the_model_without_their_placeholder(tmp_path: Path) -> None:
    flag = {
        "id": 7,
        "kind": "flag_expiring",
        "severity": "warning",
        "title": "La bandera de Grupo sin nombre caduca en 2 h y no hay miembros conectados",
        "opened_at": "2027-01-15T08:00:00Z",
        "details": {"group_id": GROUP, "group_name": TEMP, "hours_left": 2.0},
    }
    with model_server() as server:
        server.replies.extend(
            [tool_call("server_state", {"server_id": "nexo-1"}), content("Hay un grupo sin nombre.")]
        )
        cfg = _cfg(tmp_path, server)
        clock = Clock(T0)
        with central_client(cfg, principal(owner=True), clock=clock) as client:
            named = group_row([member(2)], group_id=OTHER_GROUP, name="Los Lobos")
            SnapshotBench(client, cfg, clock).snapshot(
                group_row([member(1)], name=TEMP), named, incidents=[flag]
            )
            _send(client, "@NexoBot qué grupos hay")
            _wait_bot(client)
            stored = client.get("/api/servers/nexo-1/incidents").json()["incidents"]

    answer = next(
        item["content"] for item in server.requests[1]["body"]["messages"] if item.get("role") == "tool"
    )
    state = json.loads(answer)
    assert [(item["id"], item["name"]) for item in state["groups"]] == [
        (GROUP, "Grupo sin nombre"),
        (OTHER_GROUP, "Los Lobos"),
    ]
    assert state["open_incidents"][0]["details"] == {**flag["details"], "group_name": "Grupo sin nombre"}
    assert "#TEMP#" not in answer
    # Solo cambia lo que lee el modelo: la bandeja sigue sirviendo el dato guardado.
    assert stored[0]["details"] == flag["details"]


# -- topes y errores -------------------------------------------------------


def test_round_cap_asks_for_a_final_answer_without_tools(tmp_path: Path) -> None:
    with model_server() as server:
        # El modelo pide herramientas sin parar, también en la petición final
        # sin herramientas: no puede contestar y sale el error nuevo.
        server.replies.extend([tool_call("list_servers", {}) for _ in range(6)])
        cfg = _cfg(tmp_path, server, max_tool_rounds=2)
        with central_client(cfg, principal(owner=True)) as client:
            _send(client, "@NexoBot dame servidores")
            message = _wait_bot(client)

    assert message["text"].startswith("No he podido terminar la consulta:")
    assert "más pasos" in message["text"]
    # Dos rondas de herramientas y la petición final sin herramientas.
    assert len(server.requests) == 4
    final = server.requests[-1]["body"]
    assert "tools" not in final and "tool_choice" not in final
    system = [item for item in final["messages"] if item.get("role") == "system"]
    assert any("Ya no puedes usar más herramientas" in item["content"] for item in system)


def test_network_error_is_published_without_internals(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, None, timeout_seconds=2)
    with central_client(cfg, principal(owner=True)) as client:
        _send(client, "@NexoBot hola")
        message = _wait_bot(client)

    assert message["text"] == "No he podido contestar: no se pudo conectar con el modelo"


def test_bot_never_triggers_itself(tmp_path: Path) -> None:
    with model_server() as server:
        # La respuesta se menciona a sí misma: no debe provocar otra llamada.
        server.replies.append(content("@NexoBot aquí estoy, sin repetirme."))
        cfg = _cfg(tmp_path, server)
        with central_client(cfg, principal(owner=True)) as client:
            _send(client, "@NexoBot hola")
            _wait_bot(client)
            time.sleep(0.3)
            assert len(_bot_messages(client)) == 1
            assert client.get("/api/chat/messages").json()["bot_busy"] is False

    assert len(server.requests) == 1


def test_bot_message_enqueue_helper_refuses_itself(tmp_path: Path) -> None:
    from sgpanel.central import config as central_config

    cfg = make_central_config(tmp_path)
    bot = NexoBot(cfg, central_config.load(cfg), None)  # type: ignore[arg-type]
    assert (
        bot.on_message(
            {
                "author": {"id": BOT_ID},
                "mentions": [BOT_ID],
                "text": "@NexoBot",
                "channel": "nexobot",
            }
        )
        is False
    )
    assert bot._queued() == 0


# -- redirecciones ---------------------------------------------------------


def test_no_authorization_header_is_sent_to_a_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SGPANEL_NEXOBOT_TOKEN", "tok-super-secreto")
    with model_server() as destination, model_server() as origin:
        origin.replies.append(("redirect", destination.url()))
        cfg = _cfg(tmp_path, origin)
        with central_client(cfg, principal(owner=True)) as client:
            _send(client, "@NexoBot hola")
            message = _wait_bot(client)

    assert destination.requests == [], "el Bearer se reenvió al destino de la redirección"
    assert len(origin.requests) == 1
    headers = {key.lower(): value for key, value in origin.requests[0]["headers"].items()}
    assert headers.get("authorization") == "Bearer tok-super-secreto"
    assert message["text"].startswith("No he podido contestar:")
    assert "302" in message["text"]
    assert "tok-super-secreto" not in message["text"]


def test_urllib_transport_does_not_follow_redirects() -> None:
    with model_server() as destination, model_server() as origin:
        origin.replies.append(("redirect", destination.url()))
        with pytest.raises(Exception) as caught:
            UrllibNexoBotTransport().post(
                origin.url(), {"model": "m", "messages": []}, token="tok", timeout=5
            )
        assert "302" in str(caught.value)
    assert destination.requests == []
