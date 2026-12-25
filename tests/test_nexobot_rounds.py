"""NexoBot: fin de las rondas y del presupuesto de bytes sin error (BRIEF §1).

Al llegar a `max_tool_rounds` no se ejecutan más herramientas: se añade un
mensaje `system` breve y se hace UNA petición final sin herramientas (se omiten
`tools` y `tool_choice`). Si esa respuesta trae texto, se publica; si viene
vacía o vuelve a pedir herramientas, se publica el error nuevo. Lo mismo al
superar `MAX_TOOL_RESULTS_BYTES`.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from sgpanel.central import config as central_config
from sgpanel.central.nexobot import (
    FINAL_ERROR,
    FINAL_TOOLS_PROMPT,
    MAX_TOOL_RESULTS_BYTES,
    NexoBot,
    NexoBotError,
    _message_bytes,
)
from sgpanel.central.state import Central

from .central_helpers import OWNER, make_central_config, wait_until


def content(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def tool_calls(count: int = 1, name: str = "list_servers") -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"c{index}",
                            "type": "function",
                            "function": {"name": name, "arguments": "{}"},
                        }
                        for index in range(count)
                    ],
                }
            }
        ]
    }


class ScriptedTransport:
    """Transporte falso: devuelve respuestas en orden y guarda cada petición."""

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.payloads: list[dict[str, Any]] = []

    def post(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        token: str = "",
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        self.payloads.append(copy.deepcopy(payload))
        if not self.replies:
            return content("fin")
        return self.replies.pop(0)


def _bot(
    tmp_path: Path, transport: ScriptedTransport, **nexobot: Any
) -> tuple[NexoBot, Central]:
    table: dict[str, Any] = {
        "enabled": True,
        "url": "http://127.0.0.1:9/v1/chat/completions",
        "model": "modelo-prueba",
        "timeout_seconds": 5,
    }
    table.update(nexobot)
    cfg = make_central_config(tmp_path / "central", central={"nexobot": table})
    central = Central(cfg, central_config.load(cfg))
    return NexoBot(cfg, central.spec, central, transport=transport), central


def _trigger() -> dict[str, Any]:
    return {"author": {"id": OWNER, "name": "Admin"}, "text": "hola"}


# -- tope de rondas --------------------------------------------------------


def test_round_cap_final_request_has_no_tools_and_returns_its_text(tmp_path: Path) -> None:
    transport = ScriptedTransport([tool_calls(1), tool_calls(1), content("Resumen con lo obtenido.")])
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=1)
    executed = [0]
    original = bot.run_tool

    def spy(name: str, args: dict[str, Any]) -> dict[str, Any]:
        executed[0] += 1
        return original(name, args)

    bot.run_tool = spy  # type: ignore[method-assign]
    reply = bot.answer(_trigger())

    assert reply == "Resumen con lo obtenido."
    # La herramienta pedida al agotar las rondas NO se ejecuta.
    assert executed[0] == 1
    # una ronda de herramientas + petición que ya pide herramientas (no se
    # ejecuta) + petición final sin herramientas
    assert len(transport.payloads) == 3
    first, final = transport.payloads[0], transport.payloads[-1]
    assert first["tool_choice"] == "auto" and first["tools"]
    assert "tools" not in final and "tool_choice" not in final
    last = final["messages"][-1]
    assert last["role"] == "system" and FINAL_TOOLS_PROMPT in last["content"]


@pytest.mark.parametrize(
    "final_reply",
    [content(""), tool_calls(1), {"choices": [{"message": {"role": "assistant"}}]}],
)
def test_round_cap_final_without_text_raises_the_new_error(
    tmp_path: Path, final_reply: dict[str, Any]
) -> None:
    transport = ScriptedTransport([tool_calls(1), tool_calls(1), final_reply])
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=1)

    with pytest.raises(NexoBotError) as caught:
        bot.answer(_trigger())

    assert str(caught.value) == FINAL_ERROR
    assert "No he podido terminar la consulta:" in str(caught.value)
    assert "más pasos" in str(caught.value)


def test_round_cap_error_is_published_verbatim_by_the_worker(tmp_path: Path) -> None:
    transport = ScriptedTransport([tool_calls(1), tool_calls(1), content("")])
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=1)
    published: list[str] = []

    def capture(text: str) -> dict[str, Any]:
        published.append(text)
        return {}

    bot.publish = capture  # type: ignore[method-assign]
    assert bot.on_message(
        {
            "author": {"id": OWNER, "name": "Admin"},
            "text": "hola",
            "channel": "nexobot",
        }
    )
    assert wait_until(lambda: bool(published), timeout=10)

    assert published == [FINAL_ERROR]
    assert not published[0].startswith("No he podido contestar:")


# -- tope de bytes de resultados de herramientas ---------------------------


def test_byte_cap_ends_in_a_final_answer_without_tools(tmp_path: Path) -> None:
    transport = ScriptedTransport(
        [tool_calls(1) for _ in range(3)] + [content("Lo que he podido leer.")]
    )
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=8)
    calls = [0]

    def huge(name: str, args: dict[str, Any]) -> dict[str, Any]:
        calls[0] += 1
        return {"blob": "x" * 200_000}

    bot.run_tool = huge  # type: ignore[method-assign]
    reply = bot.answer(_trigger())

    assert reply == "Lo que he podido leer."
    assert calls[0] < 10
    final = transport.payloads[-1]
    assert "tools" not in final and "tool_choice" not in final
    assert any(
        item.get("role") == "system" and FINAL_TOOLS_PROMPT in str(item.get("content"))
        for item in final["messages"]
    )
    added = final["messages"][3:]  # sin contar el contexto inicial
    size = sum(
        len(json.dumps(item, ensure_ascii=False, default=str).encode("utf-8"))
        for item in added
    )
    assert size <= MAX_TOOL_RESULTS_BYTES


def test_byte_cap_never_leaves_a_call_without_answer(tmp_path: Path) -> None:
    """Sin sitio ni para el aviso de límite, el historial llevaba una llamada sin contestar: un 400 del modelo."""
    calls = [{"id": "c0", "type": "function", "function": {"name": "list_servers", "arguments": "{}"}}]
    asking = {"role": "assistant", "content": "", "tool_calls": calls}
    asking["content"] = "x" * (MAX_TOOL_RESULTS_BYTES - 10 - _message_bytes(asking))
    transport = ScriptedTransport([{"choices": [{"message": asking}]}, content("respuesta final")])
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=8)

    assert bot.answer(_trigger()) == "respuesta final"

    sent = transport.payloads[-1]["messages"]
    asked = {call["id"] for item in sent for call in item.get("tool_calls") or []}
    assert asked == {item["tool_call_id"] for item in sent if item["role"] == "tool"}


def test_byte_cap_final_without_text_raises_the_new_error(tmp_path: Path) -> None:
    transport = ScriptedTransport([tool_calls(1) for _ in range(10)])
    bot, _central = _bot(tmp_path, transport, max_tool_rounds=8)
    bot.run_tool = lambda name, args: {"blob": "x" * 200_000}  # type: ignore[method-assign]

    with pytest.raises(NexoBotError) as caught:
        bot.answer(_trigger())

    assert str(caught.value) == FINAL_ERROR
    assert len(transport.payloads) < 10
    final = transport.payloads[-1]
    assert "tools" not in final and "tool_choice" not in final
