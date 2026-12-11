"""Fotos, eventos e incidencias del agente en el central (Panel 2.0, F1)."""

from __future__ import annotations

from pathlib import Path

from sgpanel import audit, users
from sgpanel.central import config as central_config
from sgpanel.central.store import Store

from .central_helpers import (
    OWNER,
    PLAYER,
    T0,
    central_client,
    make_central_config,
    online_player,
    principal,
    snapshot_payload,
)


def test_snapshot_is_served_and_survives_a_restart(tmp_path: Path):
    cfg = make_central_config(tmp_path, conflict={"scope": "all"})
    body = snapshot_payload(
        "nexo-1",
        players=[online_player(PLAYER, name="Dev", position=[100.0, 200.0, 1.0])],
    )

    with central_client(cfg, principal("players.view", "map.view")) as client:
        assert (
            client.post("/agent/v1/snapshot", json=body, headers={"Authorization": "Bearer tok-machine-a"})
            .status_code
            == 200
        )
        listed = client.get("/api/servers").json()["servers"]
        assert listed[0]["status"] == "online"
        assert listed[0]["counts"]["online"] == 1

    # Nueva app sobre la misma BD: la foto se carga al arrancar.
    with central_client(cfg, principal("players.view", "map.view")) as client:
        listed = client.get("/api/servers").json()["servers"]
        assert listed[0]["status"] == "online"
        state = client.get("/api/servers/nexo-1/state")
        assert state.status_code == 200
        payload = state.json()
        assert payload["server_id"] == "nexo-1"
        assert payload["players"][0]["steam64"] == PLAYER


def test_state_fills_steam_name_avatar_and_incident_counts(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        users.record_login(cfg.db_path, PLAYER, "SteamDev", T0)
        users.record_name_attempt(
            cfg.db_path,
            PLAYER,
            "SteamDev",
            T0,
            avatar_url="https://avatars.example.steamstatic.com/dev.jpg",
            ok=True,
        )
        body = snapshot_payload(
            "nexo-1",
            players=[online_player(PLAYER, name="DayzDev")],
            incidents=[
                {
                    "id": "i-1",
                    "kind": "save_failed",
                    "severity": "critical",
                    "title": "Fallo al guardar",
                    "opened_at": "2026-12-11T18:00:00Z",
                    "details": {"count": 2},
                }
            ],
        )
        client.post("/agent/v1/snapshot", json=body, headers={"Authorization": "Bearer tok-machine-a"})
        payload = client.get("/api/servers/nexo-1/state").json()

    player = payload["players"][0]
    assert player["name"] == "DayzDev"
    assert player["dayz_name"] == "DayzDev"
    assert player["steam_name"] == "SteamDev"
    assert player["avatar_url"] == "https://avatars.example.steamstatic.com/dev.jpg"
    assert payload["incidents"] == {"open_critical": 1, "open_warning": 0}


def test_events_are_deduplicated_by_cursor(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    body = snapshot_payload("nexo-1")
    body["events"] = {
        "after": None,
        "items": [
            {"t": T0, "category": "connection", "raw": "uno", "cursor": "e1"},
            {"t": T0 + 1, "category": "death", "raw": "dos", "cursor": "e2"},
        ],
        "cursor": "batch-1",
    }
    with central_client(cfg, principal("map.view")) as client:
        for _ in range(2):
            client.post("/agent/v1/snapshot", json=body, headers={"Authorization": "Bearer tok-machine-a"})
        response = client.get("/api/servers/nexo-1/server-events")
        assert response.status_code == 200
        payload = response.json()
        assert [event["cursor"] for event in payload["events"]] == ["e2", "e1"]
        assert payload["categories"]["connection"] == 1
        assert payload["categories"]["death"] == 1
        assert client.app.state.central.store.server_events_count("nexo-1") == 2


def test_events_retention_deletes_old_rows(tmp_path: Path):
    cfg = make_central_config(tmp_path, central={"events_retention_days": 1})
    spec = central_config.load(cfg)
    now = [T0]
    store = Store(cfg.db_path, spec, clock=lambda: now[0])
    body = snapshot_payload("nexo-1", sent_at=T0)
    body["events"] = {
        "after": None,
        "items": [{"t": T0, "category": "connection", "raw": "viejo", "cursor": "e1"}],
        "cursor": "c1",
    }
    store.apply_snapshot(body)
    assert store.server_events_count("nexo-1") == 1

    now[0] = T0 + 2 * 86400.0
    store.apply_snapshot(snapshot_payload("nexo-1", sent_at=now[0]))
    assert store.server_events_count("nexo-1") == 0


def test_agent_incidents_are_replaced_per_snapshot_and_server(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    first = snapshot_payload(
        "nexo-1",
        incidents=[
            {"id": "i-1", "kind": "read_only", "severity": "critical", "title": "uno", "opened_at": "t0"}
        ],
    )
    second = snapshot_payload(
        "nexo-1",
        seq=2,
        incidents=[
            {"id": "i-2", "kind": "build_blocked", "severity": "warning", "title": "dos", "opened_at": "t1"}
        ],
    )
    with central_client(cfg, principal("incidents.view")) as client:
        client.post("/agent/v1/snapshot", json=first, headers={"Authorization": "Bearer tok-machine-a"})
        client.post("/agent/v1/snapshot", json=second, headers={"Authorization": "Bearer tok-machine-a"})
        payload = client.get("/api/servers/nexo-1/incidents").json()

    assert [item["id"] for item in payload["incidents"]] == ["i-2"]
    assert payload["incidents"][0]["source"] == "agent"
    assert payload["incidents"][0]["server_id"] == "nexo-1"


def test_server_snapshots_are_kept_per_server(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        client.post(
            "/agent/v1/snapshot",
            json=snapshot_payload("nexo-1", agent_id="machine-a"),
            headers={"Authorization": "Bearer tok-machine-a"},
        )
        client.post(
            "/agent/v1/snapshot",
            json=snapshot_payload("nexo-2", agent_id="machine-b"),
            headers={"Authorization": "Bearer tok-machine-b"},
        )
        listed = {item["id"]: item for item in client.get("/api/servers").json()["servers"]}
    assert listed["nexo-1"]["agent_id"] == "machine-a"
    assert listed["nexo-2"]["agent_id"] == "machine-b"
    assert listed["nexo-1"]["status"] == "online"
    assert listed["nexo-2"]["status"] == "online"
