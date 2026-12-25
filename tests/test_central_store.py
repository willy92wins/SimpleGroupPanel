"""Fotos, eventos e incidencias del agente en el central (Panel 2.0, F1)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from sgpanel import audit, users
from sgpanel.central import config as central_config
from sgpanel.central.store import Store
from sgpanel.sources import groups as groups_source
from sgpanel.sources import mapdata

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
from .conftest import FIXTURES, make_config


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


@pytest.mark.parametrize("who", [principal(owner=True), principal("players.view")], ids=["dueño", "sin mapa"])
def test_nobody_changes_the_stored_snapshot(tmp_path: Path, who):
    """La foto se presta sin copiar: si una ruta la toca, el cambio (o el recorte de posiciones) les llega a todos."""
    body = json.loads((FIXTURES / "agent" / "snapshot.json").read_text(encoding="utf-8"))
    game = make_config(tmp_path / "juego")
    body["map"] = mapdata.build_map(game, groups_source.read_groups(FIXTURES / "groups.json"), {}, set())
    steam64 = body["state"]["players"][0]["steam64"]
    # Dos rutas esperan a un agente, y aquí no hay ninguno.
    cfg = make_central_config(tmp_path, central={"command_wait_seconds": 1})
    with central_client(cfg, who, clock=lambda: T0) as client:
        sent = client.post("/agent/v1/snapshot", json=body, headers={"Authorization": "Bearer tok-machine-a"})
        assert sent.status_code == 200, sent.text
        store = client.app.state.central.store
        before = json.dumps(store.photo("nexo-1"), sort_keys=True)
        asked = {"/api/servers": client.get("/api/servers").status_code}
        for route in client.app.routes:
            if isinstance(route, APIRoute) and route.methods <= {"GET", "HEAD"} and "{server_id}" in route.path:
                path = route.path.format(server_id="nexo-1", steam64=steam64, tier_id="1", command_id="c_1", task_id=1, attachment_id=1)
                asked[route.path] = client.get(path).status_code
                assert json.dumps(store.photo("nexo-1"), sort_keys=True) == before, route.path
        client.app.state.central.evaluate_incidents(T0)
        assert json.dumps(store.photo("nexo-1"), sort_keys=True) == before
    assert asked["/api/servers/{server_id}/state"] == 200 and len(asked) > 20, asked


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
    assert payload["incidents"] == {"open_critical": 1, "open_warning": 0, "open_info": 0}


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


def test_a_restarted_agent_does_not_repeat_its_events(tmp_path: Path):
    """Al arrancar, el agente relee su registro y lo manda entero con otro sello en el cursor."""
    cfg = make_central_config(tmp_path)
    store = Store(cfg.db_path, central_config.load(cfg), clock=lambda: T0 + 60)

    def publish(boot: str, *lines: tuple[float, str], server_id: str = "nexo-1") -> int:
        body = snapshot_payload(server_id)
        items = [
            {"t": t, "category": "other", "cursor": f"{boot}:{seq}", **({"raw": raw} if raw else {})}
            for seq, (t, raw) in enumerate(lines, 1)
        ]
        body["events"] = {"after": None, "items": items, "cursor": items[-1]["cursor"]}
        # El agente sigue desde lo último que mandó, aunque ya estuviera guardado.
        assert store.apply_snapshot(body) == items[-1]["cursor"]
        return store.server_events_count(server_id)

    before = [(T0, "uno"), (T0 + 1, "dos")]
    assert publish("primero", *before) == 2
    assert publish("segundo", *before) == 2
    # Lo nuevo entra: otra línea en el mismo segundo, la misma línea a otra hora y otro servidor.
    assert publish("tercero", *before, (T0 + 1, "tres"), (T0 + 2, "uno")) == 4
    assert publish("primero", *before, server_id="nexo-2") == 2
    # Sin la línea original no hay forma de saber si es el mismo: manda el cursor.
    assert publish("cuarto", (T0, ""), (T0, "")) == 6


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
    # Guardar una foto no espera a la purga: la pasa el ciclo de reglas del central.
    store.apply_snapshot(snapshot_payload("nexo-1", sent_at=now[0]))
    assert store.server_events_count("nexo-1") == 1
    store.purge_events(now[0])
    assert store.server_events_count("nexo-1") == 0


def test_the_purge_spares_what_is_not_old_yet(tmp_path: Path, monkeypatch):
    """Borra a trozos, por número de fila: si el reloj del equipo ha ido hacia atrás, entre dos viejas hay una nueva."""
    monkeypatch.setattr("sgpanel.central.store.PURGE_ROWS", 2)
    cfg = make_central_config(tmp_path, central={"events_retention_days": 1})
    now = [T0]
    store = Store(cfg.db_path, central_config.load(cfg), clock=lambda: now[0])
    for number, day in enumerate((0, 5, 0, 0, 5, 0, 0)):
        now[0] = T0 + day * 86400.0
        body = snapshot_payload("nexo-1", sent_at=T0)
        line = {"t": T0 + number, "category": "item", "raw": f"{number}: día {day}", "cursor": f"e{number}"}
        body["events"] = {"after": None, "items": [line], "cursor": None}
        store.apply_snapshot(body)
    store.purge_events(T0 + 5 * 86400.0)
    assert [event["raw"] for event in store.events("nexo-1")["events"]] == ["4: día 5", "1: día 5"]


def test_others_can_write_while_the_purge_rests(tmp_path: Path, monkeypatch):
    """Borrar lo de un día son segundos. Entre trozo y trozo suelta la base el rato que SQLite tarda en volver a mirar."""
    monkeypatch.setattr("sgpanel.central.store.PURGE_ROWS", 4)
    cfg = make_central_config(tmp_path, central={"events_retention_days": 1})
    store = Store(cfg.db_path, central_config.load(cfg), clock=lambda: T0)
    body = snapshot_payload("nexo-1", sent_at=T0)
    lines = [{"t": T0 + n, "category": "item", "raw": f"línea {n}", "cursor": f"e{n}"} for n in range(10)]
    body["events"] = {"after": None, "items": lines, "cursor": None}
    store.apply_snapshot(body)
    left: list[int] = []

    def rest(seconds: float) -> None:
        assert seconds >= 0.1
        other = sqlite3.connect(cfg.db_path, timeout=0)
        try:
            other.execute("CREATE TABLE IF NOT EXISTS notes (x)")
            other.execute("INSERT INTO notes VALUES (1)")
            other.commit()
        finally:
            other.close()
        left.append(store.server_events_count("nexo-1"))

    monkeypatch.setattr("sgpanel.central.store.time.sleep", rest)
    store.purge_events(T0 + 2 * 86400.0)
    assert left == [6, 2, 0]


def test_old_agent_disconnections_get_their_own_category(tmp_path: Path):
    """Un agente anterior manda la desconexión como `connection`; el central la reclasifica."""
    cfg = make_central_config(tmp_path)
    body = snapshot_payload("nexo-1")
    body["events"] = {
        "after": None,
        "items": [
            {"t": T0, "kind": "connected", "category": "connection", "raw": "a", "cursor": "e1"},
            {"t": T0 + 1, "kind": "disconnected", "category": "connection", "raw": "b", "cursor": "e2"},
        ],
        "cursor": "batch-1",
    }
    with central_client(cfg, principal("map.view")) as client:
        client.post("/agent/v1/snapshot", json=body, headers={"Authorization": "Bearer tok-machine-a"})
        payload = client.get("/api/servers/nexo-1/server-events").json()
        assert [(e["cursor"], e["category"]) for e in payload["events"]] == [
            ("e2", "disconnection"),
            ("e1", "connection"),
        ]
        assert payload["categories"]["connection"] == 1
        assert payload["categories"]["disconnection"] == 1
        only = client.get("/api/servers/nexo-1/server-events?categories=disconnection").json()
        assert [e["cursor"] for e in only["events"]] == ["e2"]


def test_stored_disconnections_are_migrated_on_start(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    spec = central_config.load(cfg)
    Store(cfg.db_path, spec)
    conn = audit.connect(cfg.db_path)
    rows = [
        ("e1", "connection", '{"kind":"connected","category":"connection","cursor":"e1"}'),
        ("e2", "connection", '{"kind":"disconnected","category":"connection","cursor":"e2"}'),
        ("e3", "connection", "no es json"),
    ]
    for cursor, category, payload in rows:
        conn.execute(
            "INSERT INTO server_events (server_id, cursor, at, category, payload, received_at) "
            "VALUES ('nexo-1', ?, ?, ?, ?, ?)",
            (cursor, T0, category, payload, T0),
        )
    conn.commit()
    conn.close()

    for _ in range(2):  # Idempotente: el segundo arranque no cambia nada.
        store = Store(cfg.db_path, spec)
        body = store.events("nexo-1")
        assert body["categories"]["disconnection"] == 1
        assert body["categories"]["connection"] == 2
    assert {e.get("cursor"): e.get("category") for e in body["events"]} == {
        "e1": "connection",
        "e2": "disconnection",
        None: None,
    }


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
