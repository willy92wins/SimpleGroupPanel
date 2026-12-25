"""Rutas del central: permisos, posiciones, conflicto y 404 de las rutas 1.x."""

from __future__ import annotations

from pathlib import Path

from sgpanel import audit, sessions

from .central_helpers import (
    HASH_A,
    IP,
    OTHER,
    OWNER,
    PLAYER,
    T0,
    bearer,
    central_client,
    make_central_config,
    monotonic_clock,
    online_player,
    principal,
    post,
    snapshot_payload,
)


def _send(client, server_id: str, token: str, **kwargs):
    response = client.post(
        "/agent/v1/snapshot",
        json=snapshot_payload(server_id, **kwargs),
        headers=bearer(token),
    )
    assert response.status_code == 200, response.text
    return response


def _group_with_flag() -> dict:
    return {
        "id": "grp-1",
        "name": "Nexo",
        "leader_uid": OWNER,
        "leader_name": "Dev",
        "members": [],
        "member_count": 0,
        "members_online": 0,
        "tier": 1,
        "deployed_count": 0,
        "deploy_limit": None,
        "garden_plot_count": 0,
        "storage": None,
        "flag_position": [12913.0, 5.0, 9299.0],
        "flag_expires_at": 0,
    }


def test_without_players_view_state_is_the_self_view(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("map.view")) as client:
        _send(client, "nexo-1", "tok-machine-a")
        response = client.get("/api/servers/nexo-1/state")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"me", "server"}
    assert body["server"]["id"] == "nexo-1"


def test_without_map_view_positions_are_stripped(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        _send(
            client,
            "nexo-1",
            "tok-machine-a",
            players=[online_player(PLAYER, position=[100.0, 200.0, 3.0])],
            groups=[_group_with_flag()],
        )
        state = client.get("/api/servers/nexo-1/state")
        assert state.status_code == 200
        payload = state.json()
        assert "position" not in payload["players"][0]["last_event"]
        assert "flag_position" not in payload["groups"][0]
        assert client.get("/api/servers/nexo-1/map").status_code == 403

    # Con `map.view` las posiciones están.
    with central_client(cfg, principal("players.view", "map.view")) as client:
        payload = client.get("/api/servers/nexo-1/state").json()
        assert payload["players"][0]["last_event"]["position"] == [100.0, 200.0, 3.0]
        assert payload["groups"][0]["flag_position"] == [12913.0, 5.0, 9299.0]


def test_hiding_positions_from_one_does_not_take_them_from_the_rest(tmp_path: Path):
    """La foto guardada es una para todos: la respuesta de cada uno no puede tocarla."""
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        _send(
            client,
            "nexo-1",
            "tok-machine-a",
            players=[online_player(PLAYER, position=[100.0, 200.0, 3.0])],
            groups=[_group_with_flag()],
        )
        store = client.app.state.central.store
        before = store.latest("nexo-1")
        assert "flag_position" not in client.get("/api/servers/nexo-1/state").json()["groups"][0]
        assert store.photo("nexo-1") == before


def test_without_players_kick_is_403(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        response = post(client, f"/api/servers/nexo-1/players/{PLAYER}/kick", {"reason": "x"})
    assert response.status_code == 403
    assert "players.kick" in response.json()["detail"]


def test_without_players_ban_bans_and_unban_are_403(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view")) as client:
        assert client.get("/api/servers/nexo-1/bans").status_code == 403
        assert (
            post(client, f"/api/servers/nexo-1/players/{PLAYER}/ban", {"minutes": 10}).status_code
            == 403
        )
        assert (
            post(client, f"/api/servers/nexo-1/bans/guid/{'a' * 32}/remove").status_code == 403
        )


def test_map_image_comes_from_central_maps(tmp_path: Path):
    image = tmp_path / "maps" / "chernarus.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"\x89PNG\r\n\x1a\ncentral")
    cfg = make_central_config(
        tmp_path,
        servers=[{"id": "nexo-1", "name": "Nexo", "map": "chernarusplus"}],
        agents=[{"id": "machine-a", "token_sha256": HASH_A, "servers": ["nexo-1"]}],
        central={"maps": {"chernarusplus": "maps/chernarus.png"}},
    )
    with central_client(cfg, principal("map.view")) as client:
        _send(client, "nexo-1", "tok-machine-a")
        response = client.get("/api/servers/nexo-1/map/image")
        assert response.status_code == 200
        assert response.content == image.read_bytes()
        assert response.headers["content-type"] == "image/png"
        # `has_image` del mapa lo decide el central, no la máquina del agente.
        assert client.get("/api/servers/nexo-1/map").json()["has_image"] is True


def test_map_image_without_config_is_404(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("map.view")) as client:
        assert client.get("/api/servers/nexo-1/map/image").status_code == 404


def test_unknown_server_is_404(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view", "map.view")) as client:
        assert client.get("/api/servers/nope/state").status_code == 404
        assert client.get("/api/servers/nope/map").status_code == 404


def test_conflict_incident_crosses_two_servers(tmp_path: Path):
    cfg = make_central_config(tmp_path, conflict={"scope": "all", "grace_seconds": 0})
    now = [T0]
    with central_client(
        cfg, principal("incidents.view", "audit.view"), clock=monotonic_clock(now)
    ) as client:
        _send(
            client,
            "nexo-1",
            "tok-machine-a",
            players=[online_player(OTHER, name="Otro")],
        )
        _send(
            client,
            "nexo-2",
            "tok-machine-b",
            players=[online_player(PLAYER, name="Dev")],
        )
        # Dos sesiones del panel abiertas, una por cuenta, en el mismo instante.
        sessions.open_session(cfg.db_path, PLAYER, "steam", IP, "pytest", T0, audit.writer)
        sessions.open_session(cfg.db_path, OTHER, "steam", IP, "pytest", T0, audit.writer)

        central = client.app.state.central
        summary = central.evaluate_incidents(T0)

        active = audit.active_incidents(cfg.db_path, "panel_while_playing")
        mapping = {
            row["entity_key"].split(":", 1)[1]: row["server_id"] for row in active
        }
        assert mapping == {PLAYER: "nexo-2", OTHER: "nexo-1"}
        assert {item["steam64"] for item in summary["overlaps"]} == {PLAYER, OTHER}

        tray = client.get("/api/servers/nexo-2/incidents").json()
        central_rows = [item for item in tray["incidents"] if item["source"] == "central"]
        assert len(central_rows) == 1
        assert central_rows[0]["server_id"] == "nexo-2"
        assert central_rows[0]["rule"] == "panel_while_playing"


def test_conflict_rule_is_not_evaluated_without_fresh_snapshots(tmp_path: Path):
    cfg = make_central_config(tmp_path, conflict={"scope": "all", "grace_seconds": 0})
    with central_client(cfg, principal("incidents.view")) as client:
        sessions.open_session(cfg.db_path, PLAYER, "steam", IP, "pytest", T0, audit.writer)
        summary = client.app.state.central.evaluate_incidents(T0)
    assert summary["evaluated"] is False
    assert audit.active_incidents(cfg.db_path, "panel_while_playing") == []


def test_conflict_crosses_a_declared_alt_account(tmp_path: Path):
    from sgpanel import users
    from sgpanel.auditmodel import Actor

    cfg = make_central_config(tmp_path, conflict={"scope": "all", "grace_seconds": 0})
    now = [T0]
    with central_client(cfg, principal("incidents.view"), clock=monotonic_clock(now)) as client:
        # La sesión del panel es de PLAYER; quien juega es su alternativa OTHER.
        _send(client, "nexo-2", "tok-machine-b", players=[online_player(OTHER, name="Alt")])
        sessions.open_session(cfg.db_path, PLAYER, "steam", IP, "pytest", T0, audit.writer)
        users.init(cfg.db_path)
        users.add_alt(
            cfg.db_path,
            PLAYER,
            OTHER,
            Actor(steam64=PLAYER, session_id="sess-central", ip=IP),
            T0,
            audit.writer,
        )
        client.app.state.central.evaluate_incidents(T0)

        active = audit.active_incidents(cfg.db_path, "panel_while_playing")
        assert [row["entity_key"] for row in active] == [f"player:{PLAYER}"]
        assert active[0]["server_id"] == "nexo-2"
        assert OTHER in active[0]["evidence"]["playing"]


def test_legacy_server_routes_return_404_with_the_hint(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("players.view", "map.view", "players.ban", "players.kick")) as client:
        gets = [
            "/api/state",
            "/api/map",
            "/api/map/image",
            "/api/server-events",
            "/api/incidents",
            "/api/bans",
        ]
        for path in gets:
            response = client.get(path)
            assert response.status_code == 404, path
            assert response.json() == {"detail": "use /api/servers/{id}/…"}
        posts = [
            f"/api/players/{PLAYER}/kick",
            f"/api/players/{PLAYER}/ban",
            f"/api/players/{PLAYER}/reset",
            f"/api/bans/guid/{'a' * 32}/remove",
            "/api/groups/grp-1/dissolve",
            f"/api/groups/grp-1/members/{PLAYER}/remove",
            f"/api/players/{PLAYER}/inventory/snapshot",
            f"/api/players/{PLAYER}/inventory/remove",
            f"/api/players/{PLAYER}/inventory/add",
            f"/api/players/{PLAYER}/inventory/pending/c_1/cancel",
        ]
        for path in posts:
            response = post(client, path, {})
            assert response.status_code == 404, path
            assert response.json() == {"detail": "use /api/servers/{id}/…"}
        for path in (
            "/api/orders/c_1",
            "/api/inventory/classes",
            f"/api/players/{PLAYER}/inventory/pending",
            f"/api/players/{PLAYER}/card",
            "/api/me/card",
        ):
            response = client.get(path)
            assert response.status_code == 404, path
            assert response.json() == {"detail": "use /api/servers/{id}/…"}


def test_legacy_routes_are_not_public(tmp_path: Path):
    cfg = make_central_config(tmp_path)
    with central_client(cfg, None) as client:
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/servers").status_code == 401


def test_sessions_show_the_dayz_name_reported_by_the_agents(tmp_path: Path):
    """En el central, la tabla de sesiones pone el nombre de DayZ que traen las fotos
    de los agentes (antes `Central.dayz_names` devolvía siempre `{}` y salía el Steam64)."""
    cfg = make_central_config(tmp_path)
    with central_client(cfg, principal("audit.view")) as client:
        _send(client, "nexo-1", "tok-machine-a", players=[online_player(PLAYER, name="Superviviente")])
        sessions.open_session(cfg.db_path, PLAYER, "steam", IP, "pytest", T0, audit.writer)
        response = client.get("/api/sessions")
    assert response.status_code == 200, response.text
    row = next(item for item in response.json()["sessions"] if item["steam64"] == PLAYER)
    assert row["dayz_name"] == "Superviviente"
    assert row["name"] == "Superviviente"
