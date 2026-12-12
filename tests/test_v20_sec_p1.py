"""Regresiones de los 5 P1 de la revisión de seguridad de la F1 (Panel 2.0).

Cada test falla sin su arreglo (rojo -> verde):

- P1-1: `UrllibTransport` no sigue redirecciones 3xx ni reenvía el token.
- P1-2: el snapshot impone `agent_id` (del token) y normaliza `server_id`.
- P1-3: un agente no puede mover a su servidor una incidencia ajena abierta.
- P1-4: un id ya ejecutado sobrevive a un reinicio del agente (`panel.db`).
- P1-5: `central/config.py` no refleja el valor rechazado de `token_sha256`.

Steam64 sintéticos (7656119000000000x) y tokens de prueba inventados.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import threading
import time
from pathlib import Path
from typing import Iterator

import pytest

from sgpanel import audit, sessions
from sgpanel.agent import commands as agent_commands
from sgpanel.agent.commands import CommandExecutor
from sgpanel.agent.config import AgentConfig, AgentConfigError, load_agent_config
from sgpanel.agent.runner import AgentRunner, UrllibTransport
from sgpanel.agent.snapshot import iso_z
from sgpanel.central import config as central_config
from sgpanel.config import Config, ConfigError

from .central_helpers import (
    IP,
    PLAYER,
    T0,
    bearer,
    central_client,
    make_central_config,
    monotonic_clock,
    online_player,
    principal,
    snapshot_payload,
)
from .conftest import FIXTURES, STEAM64, make_config

UTC_NOW = 1_800_000_000.0
SECRET_TOKEN = "tok_secreto_de_prueba_0123456789abcdefghij"
RAW_TOKEN_HASH = "6T4jXTWa21QQaZ0rTlOp0Ew6LTJoVKiPL-EGp_L2o-g"


# -- P1-1: redirecciones ------------------------------------------------------


@contextlib.contextmanager
def _http_server(handler) -> Iterator[http.server.ThreadingHTTPServer]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


class _CaptureHandler(http.server.BaseHTTPRequestHandler):
    """Destino «malvado»: anota lo que le llega y devuelve una orden de kick."""

    seen: list[dict[str, object]] = []

    def do_GET(self):  # noqa: N802 - API de BaseHTTPRequestHandler
        type(self).seen.append(
            {"path": self.path, "auth": self.headers.get("Authorization")}
        )
        now = time.time()
        payload = {
            "commands": [
                {
                    "id": "c_injected_via_redirect",
                    "kind": "kick",
                    "args": {"steam64": "76561190000000002", "reason": "from redirect"},
                    "issued_by": "76561190000000001",
                    "issued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 5)),
                    "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 60)),
                }
            ]
        }
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args):  # silencio en la salida de pytest
        pass


class _RedirectHandler(http.server.BaseHTTPRequestHandler):
    """Central que responde 302 hacia otro origen."""

    target: str = ""

    def do_GET(self):  # noqa: N802
        self.send_response(302)
        self.send_header("Location", type(self).target)
        self.end_headers()

    def log_message(self, *_args):
        pass


def test_urllib_transport_returns_the_3xx_instead_of_following_it() -> None:
    _CaptureHandler.seen.clear()
    with _http_server(_CaptureHandler) as capture, _http_server(_RedirectHandler) as redirect:
        _RedirectHandler.target = (
            f"http://127.0.0.1:{capture.server_address[1]}/hijacked"
        )
        response = UrllibTransport().request(
            "GET",
            f"http://127.0.0.1:{redirect.server_address[1]}/agent/v1/commands",
            token=SECRET_TOKEN,
        )

    assert response.status == 302
    assert _CaptureHandler.seen == []  # ni una petición (ni el token) al destino


def test_runner_does_not_execute_commands_from_a_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kicks: list[tuple[str, str]] = []

    def fake_kick(_cfg, _groups, steam64, reason, actor):
        kicks.append((steam64, reason))
        return {"kicked": "victim", "steam64": steam64, "slot": 1, "reason": reason}

    monkeypatch.setattr(agent_commands.actions, "kick_player", fake_kick)
    _CaptureHandler.seen.clear()
    cfg = make_config(tmp_path, profile_dir=FIXTURES)
    with _http_server(_CaptureHandler) as capture, _http_server(_RedirectHandler) as redirect:
        _RedirectHandler.target = (
            f"http://127.0.0.1:{capture.server_address[1]}/hijacked"
        )
        agent = AgentConfig(
            id="agent-a",
            central_url=f"http://127.0.0.1:{redirect.server_address[1]}",
            server_id="nexo-1",
            token=SECRET_TOKEN,
        )
        runner = AgentRunner(
            cfg,
            agent,
            object(),
            transport=UrllibTransport(),
            clock=lambda: UTC_NOW,
            executor=CommandExecutor(cfg, clock=lambda: UTC_NOW, groups_reader=lambda: None),
        )
        assert runner.poll_once() == []

    assert kicks == []
    assert _CaptureHandler.seen == []
    assert "302" in (runner.status.as_dict()["last_error"] or "")


# -- P1-2: identidad impuesta y server_id normalizado ------------------------


def test_snapshot_identity_and_server_id_are_imposed_by_the_central(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path)
    body = snapshot_payload(" nexo-1 ", agent_id="machine-b")

    with central_client(cfg, principal("players.view")) as client:
        response = client.post(
            "/agent/v1/snapshot", json=body, headers=bearer("tok-machine-a")
        )
        assert response.status_code == 200, response.text
        listed = {item["id"]: item for item in client.get("/api/servers").json()["servers"]}

        store = client.app.state.central.store
        keys = sorted(store._snapshots)
        conn = audit.connect(cfg.db_path)
        try:
            rows = [
                row["server_id"]
                for row in conn.execute("SELECT server_id FROM server_snapshots").fetchall()
            ]
        finally:
            conn.close()

    assert listed["nexo-1"]["agent_id"] == "machine-a"  # la identidad sale del token
    assert keys == ["nexo-1"]  # ni la versión con espacios crea otra clave
    assert sorted(rows) == ["nexo-1"]


# -- P1-3: incidencias de otro servidor --------------------------------------


def test_agent_cannot_steal_an_incident_open_on_another_server(tmp_path: Path) -> None:
    cfg = make_central_config(tmp_path, conflict={"scope": "all", "grace_seconds": 0})
    now = [T0]
    with central_client(cfg, principal("incidents.view"), clock=monotonic_clock(now)) as client:
        sessions.open_session(cfg.db_path, PLAYER, "steam", IP, "pytest", T0, audit.writer)
        # El jugador está realmente en nexo-2 y su incidencia se abre ahí.
        assert (
            client.post(
                "/agent/v1/snapshot",
                json=snapshot_payload("nexo-2", players=[online_player(PLAYER)]),
                headers=bearer("tok-machine-b"),
            ).status_code
            == 200
        )
        central = client.app.state.central
        central.evaluate_incidents(T0)
        rows = audit.active_incidents(cfg.db_path, "panel_while_playing")
        assert [row["server_id"] for row in rows] == ["nexo-2"]

        # agent-a (solo nexo-1) publica un snapshot falso con el jugador online.
        assert (
            client.post(
                "/agent/v1/snapshot",
                json=snapshot_payload("nexo-1", players=[online_player(PLAYER)]),
                headers=bearer("tok-machine-a"),
            ).status_code
            == 200
        )
        now[0] = T0 + 1
        central.evaluate_incidents(now[0])
        rows = audit.active_incidents(cfg.db_path, "panel_while_playing")
        # nexo-2 sigue viendo al jugador online: la incidencia no se mueve.
        assert [row["server_id"] for row in rows] == ["nexo-2"]

        # Cuando nexo-2 deja de verlo, la reasignación sí es legítima.
        client.post(
            "/agent/v1/snapshot",
            json=snapshot_payload("nexo-2", seq=2, players=[]),
            headers=bearer("tok-machine-b"),
        )
        now[0] = T0 + 2
        central.evaluate_incidents(now[0])
        rows = audit.active_incidents(cfg.db_path, "panel_while_playing")
        assert [row["server_id"] for row in rows] == ["nexo-1"]


# -- P1-4: replay tras reinicio ----------------------------------------------


def _kick_command(cid: str = "c_persist_0001") -> dict:
    return {
        "id": cid,
        "kind": "kick",
        "args": {"steam64": STEAM64, "reason": "regla rota"},
        "issued_by": "76561190000000001",
        "issued_at": iso_z(UTC_NOW - 60),
        "expires_at": iso_z(UTC_NOW + 60),
    }


def test_a_command_already_executed_is_not_replayed_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_kick(_cfg, _groups, steam64, reason, actor):
        calls.append(steam64)
        return {"kicked": "Dev", "steam64": steam64}

    monkeypatch.setattr(agent_commands.actions, "kick_player", fake_kick)
    cfg = make_config(tmp_path, profile_dir=FIXTURES)
    command = _kick_command()

    first = CommandExecutor(cfg, clock=lambda: UTC_NOW, groups_reader=lambda: None)
    result = first.handle(command)

    # El resultado queda en `panel.db` antes de que el POST de resultados llegue:
    # el proceso muere y arranca otra instancia del agente.
    conn = audit.connect(cfg.db_path)
    try:
        rows = conn.execute(
            "SELECT command_id, result_json, recorded_at FROM agent_command_results"
        ).fetchall()
    finally:
        conn.close()
    assert [row["command_id"] for row in rows] == [command["id"]]
    assert json.loads(rows[0]["result_json"]) == result

    second = CommandExecutor(cfg, clock=lambda: UTC_NOW, groups_reader=lambda: None)
    assert second.handle(command) == result
    assert calls == [STEAM64]  # RCon se tocó una sola vez
    assert len(second) == 1


# -- P1-5: token en un error de config ---------------------------------------


def test_bad_token_hash_error_never_echoes_the_value(tmp_path: Path) -> None:
    cfg = make_central_config(
        tmp_path,
        servers=[{"id": "nexo-1"}],
        agents=[{"id": "machine-a", "token_sha256": RAW_TOKEN_HASH, "servers": ["nexo-1"]}],
    )
    with pytest.raises(ConfigError) as excinfo:
        central_config.load(cfg)

    message = str(excinfo.value)
    assert RAW_TOKEN_HASH not in message
    assert f"longitud={len(RAW_TOKEN_HASH)}" in message


def test_agent_config_errors_never_echo_the_token(tmp_path: Path) -> None:
    secret = "tok con espacios 0123456789abcdefghij"
    cfg = Config(path=tmp_path / "panel.toml")
    cfg.role = "agent"
    cfg.raw = {
        "agent": {
            "id": "agent-a",
            "central_url": "https://central.example.org",
            "server_id": "nexo-1",
        }
    }
    with pytest.raises(AgentConfigError) as excinfo:
        load_agent_config(cfg, env={"SGPANEL_AGENT_TOKEN": secret})
    assert secret not in str(excinfo.value)

    agent = AgentConfig(
        id="agent-a",
        central_url="https://central.example.org",
        server_id="nexo-1",
        token=secret,
    )
    assert secret not in repr(agent)
