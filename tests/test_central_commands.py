"""Cola de órdenes del central: long-poll, TTL e idempotencia."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from sgpanel import audit
from sgpanel.central import config as central_config
from sgpanel.central.commands import CommandQueue, InvalidCommand

from .central_helpers import (
    PLAYER,
    T0,
    bearer,
    central_client,
    make_central_config,
    principal,
    post,
)


def _result(client, server_id: str, command_id: str, token: str, *, ok: bool = True, detail: str = "kicked"):
    return client.post(
        "/agent/v1/results",
        json={
            "server_id": server_id,
            "results": [{"id": command_id, "ok": ok, "detail": detail, "data": {}}],
        },
        headers=bearer(token),
    )


def test_kick_end_to_end_with_a_simulated_agent(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    who = principal("players.kick")

    with central_client(cfg, who) as ui:
        app = ui.app
        received: dict[str, object] = {}

        def agent_loop():
            from starlette.testclient import TestClient

            with TestClient(app, base_url="https://testserver") as agent:
                answer = agent.get(
                    "/agent/v1/commands",
                    params={"server_id": "nexo-1", "wait": 5},
                    headers=bearer("tok-machine-a"),
                )
                commands = answer.json()["commands"]
                received["commands"] = commands
                if commands:
                    reply = _result(agent, "nexo-1", commands[0]["id"], "tok-machine-a")
                    received["status"] = reply.status_code

        thread = threading.Thread(target=agent_loop, daemon=True)
        thread.start()
        response = post(ui, f"/api/servers/nexo-1/players/{PLAYER}/kick", {"reason": "test"})
        thread.join(10)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["status"] == "done"
    assert body["detail"] == "kicked"
    assert body["command_id"].startswith("c_")

    commands = received["commands"]
    assert isinstance(commands, list) and len(commands) == 1
    command = commands[0]
    assert command["kind"] == "kick"
    assert command["args"] == {"steam64": PLAYER, "reason": "test"}
    assert command["issued_at"].endswith("Z") and command["expires_at"].endswith("Z")
    assert received["status"] == 200

    rows = audit.query(cfg.db_path, action="kick")
    assert len(rows) == 1
    assert rows[0]["server_id"] == "nexo-1"


def test_kick_timeout_returns_202_with_command_id(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 0.05})
    with central_client(cfg, principal("players.kick")) as client:
        response = post(client, f"/api/servers/nexo-1/players/{PLAYER}/kick", {"reason": "test"})
        assert response.status_code == 202
        command_id = response.json()["command_id"]
        state = client.get(f"/api/servers/nexo-1/commands/{command_id}")
        assert state.status_code == 200
        command = state.json()["command"]
        assert command["status"] == "pending"
        assert command["result"] is None


def test_bans_route_uses_the_agent_command(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 5})
    with central_client(cfg, principal("players.ban")) as ui:
        app = ui.app

        def agent_loop():
            from starlette.testclient import TestClient

            with TestClient(app, base_url="https://testserver") as agent:
                answer = agent.get(
                    "/agent/v1/commands",
                    params={"server_id": "nexo-1", "wait": 5},
                    headers=bearer("tok-machine-a"),
                )
                commands = answer.json()["commands"]
                agent.post(
                    "/agent/v1/results",
                    json={
                        "server_id": "nexo-1",
                        "results": [
                            {
                                "id": commands[0]["id"],
                                "ok": True,
                                "detail": "",
                                "data": {"bans": {"guid_bans": [{"guid": "a" * 32}], "ip_bans": []}},
                            }
                        ],
                    },
                    headers=bearer("tok-machine-a"),
                )

        thread = threading.Thread(target=agent_loop, daemon=True)
        thread.start()
        response = ui.get("/api/servers/nexo-1/bans")
        thread.join(10)

    assert response.status_code == 200, response.text
    assert response.json()["guid_bans"] == [{"guid": "a" * 32}]
    assert response.json()["ip_bans"] == []


def test_ttl_expires_undelivered_commands(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"command_ttl_seconds": 60})
    spec = central_config.load(cfg)
    now = [T0]
    queue = CommandQueue(spec, clock=lambda: now[0])

    command = queue.submit("nexo-1", "kick", {"steam64": PLAYER, "reason": "x"})
    assert [item["id"] for item in queue.wait_commands("nexo-1", 0)] == [command.id]

    now[0] = T0 + 61
    assert queue.wait_commands("nexo-1", 0) == []
    state = queue.get(command.id)
    assert state is not None
    assert state["status"] == "expired"
    assert state["result"]["detail"] == "expired"
    # Un resultado tardío no resucita una orden vencida (idempotencia).
    assert queue.record_results("nexo-1", [{"id": command.id, "ok": True, "detail": "late"}]) == 0


def test_results_are_idempotent(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    spec = central_config.load(cfg)
    queue = CommandQueue(spec, clock=lambda: T0)
    command = queue.submit("nexo-1", "kick", {"steam64": PLAYER, "reason": "x"})
    queue.wait_commands("nexo-1", 0)

    assert queue.record_results("nexo-1", [{"id": command.id, "ok": True, "detail": "kicked"}]) == 1
    assert queue.record_results("nexo-1", [{"id": command.id, "ok": False, "detail": "otra"}]) == 0
    state = queue.wait_result(command.id, 0)
    assert state is not None
    assert state["status"] == "done"
    assert state["result"] == {"ok": True, "detail": "kicked", "data": {}}


def test_unknown_result_id_is_ignored(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    spec = central_config.load(cfg)
    queue = CommandQueue(spec, clock=lambda: T0)
    assert queue.record_results("nexo-1", [{"id": "c_nope", "ok": True}]) == 0


@pytest.mark.parametrize(
    "kind,args",
    [
        ("nuke", {"steam64": PLAYER}),
        ("kick", {"steam64": PLAYER}),
        ("kick", {"steam64": PLAYER, "reason": "x", "extra": 1}),
        ("ban", {"steam64": PLAYER, "reason": "x"}),
        ("ban", {"steam64": PLAYER, "minutes": -1, "reason": "x"}),
        ("unban", {"guid": "no-es-un-guid"}),
        ("kick", {"steam64": "1234", "reason": "x"}),
    ],
)
def test_closed_list_of_kind_and_args(tmp_path: Path, kind: str, args: dict):
    cfg = make_central_config(tmp_path)
    spec = central_config.load(cfg)
    queue = CommandQueue(spec, clock=lambda: T0)
    with pytest.raises(InvalidCommand):
        queue.submit("nexo-1", kind, args)


def test_server_id_is_per_queue(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    spec = central_config.load(cfg)
    queue = CommandQueue(spec, clock=lambda: T0)
    command = queue.submit("nexo-1", "bans_list", {})
    assert queue.wait_commands("nexo-2", 0) == []
    assert [item["id"] for item in queue.wait_commands("nexo-1", 0)] == [command.id]
