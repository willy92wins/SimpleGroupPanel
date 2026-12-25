"""Autenticación del agente en el central (contrato: Bearer, 401/403/413)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sgpanel import audit
from sgpanel.central.api_agent import MAX_BODY_BYTES, MAX_SNAPSHOT_BYTES

from .central_helpers import (
    OWNER,
    TOKEN_A,
    bearer,
    central_client,
    make_central_config,
    principal,
    snapshot_payload,
)


def test_snapshot_without_bearer_is_401(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        response = client.post("/agent/v1/snapshot", json=snapshot_payload("nexo-1"))
    assert response.status_code == 401


def test_unknown_token_is_401_without_detail(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        response = client.post(
            "/agent/v1/snapshot",
            json=snapshot_payload("nexo-1"),
            headers=bearer("not-a-token"),
        )
    assert response.status_code == 401
    assert response.json().get("detail", "") == ""


def test_session_cookie_is_not_a_credential_for_agent_routes(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        client.cookies.set("sgp_session", "una-cookie-de-sesion", path="/")
        response = client.post("/agent/v1/snapshot", json=snapshot_payload("nexo-1"))
    assert response.status_code == 401


def test_foreign_server_is_403_and_audited(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        response = client.post(
            "/agent/v1/snapshot",
            json=snapshot_payload("nexo-2", agent_id="machine-a"),
            headers=bearer(TOKEN_A),
        )
    assert response.status_code == 403
    rows = audit.query(cfg.db_path, action="agent_server_denied")
    assert len(rows) == 1
    assert rows[0]["server_id"] == "nexo-2"
    assert "machine-a" in rows[0]["detail"]


def test_foreign_server_is_403_on_commands_and_results(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        commands = client.get(
            "/agent/v1/commands",
            params={"server_id": "nexo-2", "wait": 0},
            headers=bearer(TOKEN_A),
        )
        results = client.post(
            "/agent/v1/results",
            json={"server_id": "nexo-2", "results": []},
            headers=bearer(TOKEN_A),
        )
    assert commands.status_code == 403
    assert results.status_code == 403
    assert len(audit.query(cfg.db_path, action="agent_server_denied")) == 2


@pytest.mark.parametrize(("path", "limit"), [("/agent/v1/results", MAX_BODY_BYTES), ("/agent/v1/snapshot", MAX_SNAPSHOT_BYTES)])
def test_a_body_over_the_limit_is_413_before_parsing(tmp_path: Path, path: str, limit: int):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        response = client.post(
            path,
            content=b"x" * (limit + 1),
            headers={**bearer(TOKEN_A), "Content-Type": "application/json"},
        )
    assert response.status_code == 413


def test_the_photo_of_a_server_with_15_000_characters_gets_in(tmp_path: Path):
    """Con el tope de 4 MiB, un servidor así dejaba de entrar para siempre y salía caído."""
    cfg = make_central_config(tmp_path)
    # Lo que ocupa cada personaje en una foto de verdad.
    players = [{"steam64": f"7656119{n:010d}", "dayz_name": f"Persona {n}", "uid": "u" * 230} for n in range(15_000)]
    body = json.dumps(snapshot_payload("nexo-1", players=players)).encode()
    assert len(body) > MAX_BODY_BYTES
    with central_client(cfg, principal("players.view")) as client:
        response = client.post(
            "/agent/v1/snapshot",
            content=body,
            headers={**bearer(TOKEN_A), "Content-Type": "application/json"},
        )
        assert response.status_code == 200, response.text
        assert client.get("/api/servers").json()["servers"][0]["status"] == "online"


def test_snapshot_requires_server_id(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    body = snapshot_payload("nexo-1")
    body.pop("server_id")
    with central_client(cfg, principal("players.view")) as client:
        response = client.post(
            "/agent/v1/snapshot", json=body, headers=bearer(TOKEN_A)
        )
    assert response.status_code == 400


def test_snapshot_ok_returns_events_cursor(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    body = snapshot_payload("nexo-1", agent_id="machine-a")
    body["events"] = {
        "after": None,
        "items": [{"t": 1_800_000_000.0, "category": "connection", "raw": "a", "cursor": "e1"}],
        "cursor": "batch-1",
    }
    with central_client(cfg, principal("players.view")) as client:
        response = client.post("/agent/v1/snapshot", json=body, headers=bearer(TOKEN_A))
    assert response.status_code == 200
    assert response.json() == {"ok": True, "events_cursor": "batch-1", "mod_events_cursor": ""}
    # Las rutas del agente no reparten cookie CSRF (no usan cookies).
    assert "set-cookie" not in {key.lower() for key in response.headers}


def test_agent_routes_are_outside_the_session_whitelist_only_in_central(tmp_path: Path):
    """La app central arranca con las rutas del agente en la lista blanca."""
    from sgpanel.app import create_app

    cfg = make_central_config(tmp_path)
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0)
    paths = {(method, route.path) for route in app.routes for method in getattr(route, "methods", ())}
    assert ("POST", "/agent/v1/snapshot") in paths
    assert ("GET", "/agent/v1/commands") in paths
    assert ("POST", "/agent/v1/results") in paths
