"""Bucles del agente: snapshot, long poll, backoff y 401 sin filtrar el token."""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

import pytest
from starlette.routing import Route
from starlette.testclient import TestClient

from sgpanel import audit
from sgpanel.agent import commands as agent_commands
from sgpanel.agent.config import AgentConfig
from sgpanel.agent.runner import (
    AgentRunner,
    AgentStatus,
    HttpResponse,
    TransportError,
    backoff_seconds,
)
from sgpanel.app import create_app

from .agentfake import FakePanel, FakeTransport, json_response
from .conftest import FIXTURES, make_config

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 11, 18, 0, 0, tzinfo=UTC).timestamp()
TOKEN = "s3cr3t-token-" + "x" * 40
AGENT = AgentConfig(
    id="machine-a",
    central_url="https://central.example.org",
    server_id="nexo-1",
    publish_seconds=5,
    token=TOKEN,
)


def _command(kind: str = "teleport", *, cid: str = "c_0001") -> dict:
    stamp = dt.datetime.fromtimestamp(NOW, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    later = dt.datetime.fromtimestamp(NOW + 60, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "id": cid,
        "kind": kind,
        "args": {"steam64": "76561190000000002"} if kind != "bans_list" else {},
        "issued_by": "76561190000000001",
        "issued_at": stamp,
        "expires_at": later,
    }


@pytest.fixture()
def env(tmp_path: Path):
    cfg = make_config(tmp_path, profile_dir=FIXTURES)
    audit.init_db(cfg.db_path)
    panel = FakePanel(cfg)
    return cfg, panel


def _runner(env, transport: FakeTransport | None = None, **kwargs) -> AgentRunner:
    cfg, panel = env
    return AgentRunner(
        cfg,
        AGENT,
        panel,
        transport=transport if transport is not None else FakeTransport(),
        clock=lambda: NOW,
        sleep=lambda _seconds: None,
        **kwargs,
    )


# -- publicación ------------------------------------------------------------


def test_publish_sends_contract_body(env) -> None:
    transport = FakeTransport([json_response({"ok": True, "events_cursor": "central:1"})])
    runner = _runner(env, transport)

    assert runner.publish_once() is True

    method, url, body, params = transport.calls[0]
    assert (method, url, params) == ("POST", "https://central.example.org/agent/v1/snapshot", None)
    assert set(body) == {
        "server_id",
        "agent_id",
        "agent_version",
        "sent_at",
        "seq",
        "state",
        "map",
        "events",
        "incidents",
    }
    assert body["server_id"] == "nexo-1"
    assert body["seq"] == 1
    assert TOKEN not in str(body)
    assert transport.tokens == [TOKEN]
    assert runner.events_cursor == "central:1"
    assert runner.status.as_dict()["last_error"] is None
    assert runner.status.as_dict()["last_publish"] == "2026-12-11T18:00:00Z"


def test_lost_response_resends_from_the_last_confirmed_cursor(env) -> None:
    transport = FakeTransport(
        [
            TransportError("sin red"),
            json_response({"ok": True, "events_cursor": "central:7"}),
            json_response({"ok": True, "events_cursor": "central:7"}),
        ]
    )
    runner = _runner(env, transport)

    assert runner.publish_once() is False
    assert runner.events_cursor is None
    assert runner.publish_once() is True
    assert runner.events_cursor == "central:7"
    runner.publish_once()

    assert transport.calls[0][2]["events"]["after"] is None
    assert transport.calls[1][2]["events"]["after"] is None  # no avanzó al fallar
    assert transport.calls[2][2]["events"]["after"] == "central:7"
    assert runner.status.as_dict()["last_error"] is None


def test_backoff_progression_is_exponential_up_to_60(env) -> None:
    transport = FakeTransport([TransportError("sin red") for _ in range(8)])
    runner = _runner(env, transport)

    delays = [runner.publish_cycle() for _ in range(8)]

    assert delays == [1, 2, 4, 8, 16, 32, 60, 60]
    assert backoff_seconds(0) == 1 and backoff_seconds(100) == 60


def test_5xx_is_retried_with_backoff(env) -> None:
    transport = FakeTransport([HttpResponse(503, b""), HttpResponse(200, b'{"ok":true}')])
    runner = _runner(env, transport)

    assert runner.publish_cycle() == 1.0
    assert runner.publish_cycle() == 5.0  # publish_seconds tras acertar


def test_401_waits_60s_and_never_logs_the_token(env, caplog: pytest.LogCaptureFixture) -> None:
    transport = FakeTransport([HttpResponse(401, b""), HttpResponse(403, b"")])
    runner = _runner(env, transport)

    with caplog.at_level(logging.DEBUG, logger="sgpanel.agent"):
        assert runner.publish_cycle() == 60.0
        assert runner.publish_cycle() == 60.0

    assert "401" in caplog.text
    assert "403" in caplog.text
    assert TOKEN not in caplog.text
    assert TOKEN not in (runner.status.as_dict()["last_error"] or "")


def test_network_error_text_never_contains_the_token(env, caplog: pytest.LogCaptureFixture) -> None:
    transport = FakeTransport([TransportError(f"fallo con {TOKEN} en la URL")])
    runner = _runner(env, transport)

    with caplog.at_level(logging.DEBUG, logger="sgpanel.agent"):
        runner.publish_cycle()

    assert TOKEN not in caplog.text
    assert "***" in (runner.status.as_dict()["last_error"] or "")


# -- órdenes ----------------------------------------------------------------


def test_poll_executes_and_posts_results(env) -> None:
    transport = FakeTransport(
        [
            json_response({"commands": [_command("teleport")]}),
            json_response({"ok": True}),
        ]
    )
    runner = _runner(env, transport)

    assert runner.poll_cycle() == 0.0

    method, url, body, params = transport.calls[1]
    assert (method, url) == ("POST", "https://central.example.org/agent/v1/results")
    assert body["server_id"] == "nexo-1"
    assert body["results"] == [
        {"id": "c_0001", "ok": False, "detail": "unknown_kind", "data": {}}
    ]
    get_params = transport.calls[0][3]
    assert get_params == {"server_id": "nexo-1", "wait": "25"}


def test_duplicate_delivery_executes_once_and_reuses_result(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_kick(cfg, groups_state, steam64, reason, actor):
        calls.append(steam64)
        return {"kicked": "Dev"}

    monkeypatch.setattr(agent_commands.actions, "kick_player", fake_kick)
    command = {
        **_command("kick", cid="c_0009"),
        "args": {"steam64": "76561190000000002", "reason": "test"},
    }
    transport = FakeTransport(
        [
            json_response({"commands": [command]}),
            json_response({"ok": True}),
            json_response({"commands": [command]}),
            json_response({"ok": True}),
        ]
    )
    runner = _runner(env, transport)

    assert runner.poll_cycle() == 0.0
    assert runner.poll_cycle() == 0.0

    assert calls == ["76561190000000002"]
    first = transport.calls[1][2]["results"][0]
    second = transport.calls[3][2]["results"][0]
    assert first == second
    assert first["ok"] is True and first["detail"] == "kicked"


def test_poll_401_waits_60s(env, caplog: pytest.LogCaptureFixture) -> None:
    transport = FakeTransport([HttpResponse(401, b"")])
    runner = _runner(env, transport)

    with caplog.at_level(logging.DEBUG, logger="sgpanel.agent"):
        assert runner.poll_cycle() == 60.0

    assert "401" in caplog.text
    assert TOKEN not in caplog.text


def test_poll_backoff_on_network_error(env) -> None:
    transport = FakeTransport([TransportError("sin red"), TransportError("sin red")])
    runner = _runner(env, transport)

    assert runner.poll_cycle() == 1.0
    assert runner.poll_cycle() == 2.0


def test_result_delivery_failure_is_retried_without_reexecuting(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_kick(cfg, groups_state, steam64, reason, actor):
        calls.append(steam64)
        return {"kicked": "Dev"}

    monkeypatch.setattr(agent_commands.actions, "kick_player", fake_kick)
    command = {
        **_command("kick", cid="c_0010"),
        "args": {"steam64": "76561190000000002", "reason": "test"},
    }
    transport = FakeTransport(
        [
            json_response({"commands": [command]}),  # long poll 1
            TransportError("sin red al enviar"),  # results 1 falla
            json_response({"ok": True}),  # results 2 (pendientes)
            json_response({"commands": []}),  # long poll 2
        ]
    )
    runner = _runner(env, transport)

    assert runner.poll_cycle() == 1.0
    assert calls == ["76561190000000002"]
    assert runner.poll_cycle() == 0.5  # primero reenvía pendientes, luego sondea

    assert calls == ["76561190000000002"]  # no se volvió a ejecutar
    assert [call[0] for call in transport.calls] == ["GET", "POST", "POST", "GET"]


def test_unexpected_local_error_backs_off_without_stopping_the_loop(env) -> None:
    cfg, panel = env

    class Boom:
        calls = 0

        def build(self, panel, agent, **_cursors):
            Boom.calls += 1
            raise RuntimeError("boom local")

    delays: list[float] = []
    runner = AgentRunner(cfg, AGENT, panel, transport=FakeTransport(), clock=lambda: NOW)

    def sleep(seconds: float) -> None:
        delays.append(seconds)
        if len(delays) >= 3:
            runner.stop()

    runner._sleep = sleep
    runner.builder = Boom()
    runner.publish_forever()

    assert Boom.calls == 3
    assert delays == [1.0, 2.0, 4.0]
    assert "boom local" in (runner.status.as_dict()["last_error"] or "")


# -- arranque ---------------------------------------------------------------


class _FakeRunner:
    def __init__(self) -> None:
        self.status = AgentStatus(clock=lambda: NOW)
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True


def test_agent_app_only_serves_healthz(tmp_path: Path) -> None:
    from sgpanel.agent.app import create_agent_app

    cfg = make_config(tmp_path, profile_dir=FIXTURES)
    audit.init_db(cfg.db_path)
    runner = _FakeRunner()
    app = create_agent_app(cfg, AGENT, panel=FakePanel(cfg), runner=runner, local_loops=False)

    paths = [route.path for route in app.routes if isinstance(route, Route)]
    assert paths == ["/healthz"]
    assert app.state.runner is runner


def test_healthz_says_its_encoding(tmp_path: Path) -> None:
    """PowerShell 5.1 lee como Latin-1 un JSON que no la dice: `last_error` salía con las tildes rotas."""
    from sgpanel.agent.app import create_agent_app

    cfg = make_config(tmp_path, profile_dir=FIXTURES)
    audit.init_db(cfg.db_path)
    app = create_agent_app(cfg, AGENT, panel=FakePanel(cfg), runner=_FakeRunner(), local_loops=False)

    with TestClient(app) as client:
        assert client.get("/healthz").headers["content-type"] == "application/json; charset=utf-8"


def test_create_app_delegates_agent_role(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = make_config(tmp_path, profile_dir=FIXTURES)
    cfg.role = "agent"
    cfg.raw = {
        "agent": {
            "id": "machine-a",
            "central_url": "https://central.example.org",
            "server_id": "nexo-1",
        }
    }
    monkeypatch.setenv("SGPANEL_AGENT_TOKEN", TOKEN)
    app = create_app(cfg)

    paths = [route.path for route in app.routes if isinstance(route, Route)]
    assert paths == ["/healthz"]
    assert not any(path == "/login" for path in paths)
