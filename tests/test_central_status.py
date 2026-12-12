"""Estado del lateral del central (tabla del contrato)."""

from __future__ import annotations

from pathlib import Path

import pytest

from .central_helpers import (
    T0,
    central_client,
    make_central_config,
    monotonic_clock,
    principal,
    snapshot_payload,
)


def _send(client, server_id: str = "nexo-1", token: str = "tok-machine-a", **kwargs):
    response = client.post(
        f"/agent/v1/snapshot",
        json=snapshot_payload(server_id, **kwargs),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text


def _status(client, server_id: str = "nexo-1") -> str:
    listed = {item["id"]: item for item in client.get("/api/servers").json()["servers"]}
    return listed[server_id]["status"]


def test_unknown_without_any_snapshot(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    now = [T0]
    with central_client(cfg, principal("players.view"), clock=monotonic_clock(now)) as client:
        assert _status(client) == "unknown"
        server = client.get("/api/servers").json()["servers"][0]
        assert server["age_seconds"] is None
        assert server["last_snapshot_at"] is None


def test_agent_down_after_stale_seconds(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"agent_stale_seconds": 30})
    now = [T0]
    with central_client(cfg, principal("players.view"), clock=monotonic_clock(now)) as client:
        _send(client)
        assert _status(client) == "online"
        now[0] = T0 + 31
        assert _status(client) == "agent_down"


@pytest.mark.parametrize("heartbeat", ["stopped", "stale"])
def test_server_down_when_heartbeat_is_stopped_or_stale(tmp_path: Path, heartbeat: str):
    cfg = make_central_config(tmp_path)
    now = [T0]
    with central_client(cfg, principal("players.view"), clock=monotonic_clock(now)) as client:
        _send(client, heartbeat=heartbeat)
        assert _status(client) == "server_down"


@pytest.mark.parametrize("heartbeat", ["online", "unknown"])
def test_online_when_agent_fresh_and_heartbeat_is_not_down(tmp_path: Path, heartbeat: str):
    cfg = make_central_config(tmp_path)
    now = [T0]
    with central_client(cfg, principal("players.view"), clock=monotonic_clock(now)) as client:
        _send(client, heartbeat=heartbeat)
        assert _status(client) == "online"


def test_freshness_uses_each_server_snapshot(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"agent_stale_seconds": 10})
    now = [T0]
    with central_client(cfg, principal("players.view"), clock=monotonic_clock(now)) as client:
        _send(client, "nexo-1", "tok-machine-a")
        now[0] = T0 + 5
        _send(client, "nexo-2", "tok-machine-b")
        now[0] = T0 + 20
        listed = {item["id"]: item for item in client.get("/api/servers").json()["servers"]}
    assert listed["nexo-1"]["status"] == "agent_down"
    assert listed["nexo-2"]["status"] == "agent_down"


# -- FPS y tamaño del mundo en el lateral (BRIEF §4) ------------------------


def test_servers_publish_fps_and_world_size(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    now = [T0]
    with central_client(cfg, principal("players.view"), clock=monotonic_clock(now)) as client:
        _send(client, fps_avg=57.5, fps_min=41.0, world_size=12800)
        server = client.get("/api/servers").json()["servers"][0]
    assert server["status"] == "online"
    assert server["fps"] == {"avg": 57.5, "min": 41}
    assert server["world_size"] == 12800


@pytest.mark.parametrize("heartbeat", ["stopped", "stale"])
def test_fps_is_null_when_the_server_is_not_online(tmp_path: Path, heartbeat: str):
    cfg = make_central_config(tmp_path)
    now = [T0]
    with central_client(cfg, principal("players.view"), clock=monotonic_clock(now)) as client:
        _send(client, heartbeat=heartbeat, fps_avg=3.0, fps_min=1.0)
        server = client.get("/api/servers").json()["servers"][0]
    assert server["status"] == "server_down"
    assert server["fps"] == {"avg": None, "min": None}
    # El tamaño del mundo sí se conserva: es de la foto, no del latido.
    assert server["world_size"] == 15360


def test_fps_is_null_without_a_heartbeat(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    now = [T0]
    with central_client(cfg, principal("players.view"), clock=monotonic_clock(now)) as client:
        _send(client)
        server = client.get("/api/servers").json()["servers"][0]
    assert server["status"] == "online"
    assert server["fps"] == {"avg": None, "min": None}


def test_fps_and_world_size_are_null_without_any_snapshot(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        server = client.get("/api/servers").json()["servers"][0]
    assert server["status"] == "unknown"
    assert server["fps"] == {"avg": None, "min": None}
    assert server["world_size"] is None


def test_central_boots_with_incidents_poller_enabled(tmp_path: Path):
    """Regresión (devstack 2.0): con el sondeo de reglas encendido el arranque no se cae."""
    from sgpanel.app import create_app
    from fastapi.testclient import TestClient

    cfg = make_central_config(tmp_path)
    app = create_app(cfg, queued_poll_interval=None, incidents_interval=0.05)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/healthz").status_code in (200, 404)
        import time as _time

        _time.sleep(0.2)  # al menos dos ciclos del sondeo
