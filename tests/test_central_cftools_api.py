"""CFTools del central (BRIEF v2.1 §1–§5): servidor HTTP falso, contrato y permisos.

Todo va contra `tests/cftools_fake.py`, un servidor que escucha en
`127.0.0.1` y construye sus respuestas desde `CFTOOLS-SHAPES.json`. Ningún test
habla con la API real ni lee credenciales de la máquina.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import logging
import threading
from pathlib import Path
from typing import Any, Iterator

from starlette.testclient import TestClient

from sgpanel import audit, users
from sgpanel.central.cftools import CftoolsClient
from sgpanel.deps import Principal

from .central_helpers import (
    OTHER,
    OWNER,
    PLAYER,
    bearer,
    central_client,
    make_central_config,
    post,
    principal,
)
from .cftools_fake import CID, CID_OTHER, FakeCftools, ban_entry, fake_cftools, whitelist_entry

APP_ID = "app-id-de-prueba"
SECRET = "secreto-de-prueba-9f3a"

SID = "00000000-0000-4000-8000-000000000001"
SID2 = "00000000-0000-4000-8000-000000000002"
BANLIST = "00000000-0000-4000-8000-0000000000b1"

ENV = {
    "SGPANEL_CFTOOLS_APPLICATIONID": APP_ID,
    "SGPANEL_CFTOOLS_SECRET": SECRET,
}

CFTOOLS_URL = f"/api/servers/nexo-1/players/{PLAYER}/cftools"


def _cfg(tmp_path: Path, *, banlist: bool = True, enabled: bool = True):
    table: dict[str, Any] = {"enabled": enabled}
    if banlist:
        table["banlist_id"] = BANLIST
    return make_central_config(
        tmp_path,
        servers=[
            {
                "id": "nexo-1",
                "name": "Nexo Chernarus",
                "map": "chernarusplus",
                "cftools_server_api_id": SID,
            },
            # Sin `cftools_server_api_id`: todas sus rutas dan `configured: false`.
            {"id": "nexo-2", "name": "Nexo Livonia", "map": "livonia"},
        ],
        central={"cftools": table, "command_wait_seconds": 5},
    )


@contextlib.contextmanager
def cftools_app(
    cfg,
    who: Principal | None,
    fake: FakeCftools,
    *,
    clock: Any = None,
) -> Iterator[TestClient]:
    """App central con el cliente apuntando al CFTools falso."""
    with central_client(cfg, who) as client:
        spec = client.app.state.central.spec.cftools
        client.app.state.central.cftools = CftoolsClient(
            spec, base_url=fake.url, env=ENV, clock=clock
        )
        yield client


def _assert_no_secret(text: str) -> None:
    assert SECRET not in text
    assert APP_ID not in text


def _ticker(value: list[float]):
    def clock() -> float:
        return float(value[0])

    return clock


def _epoch_of(text: str) -> float:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


# -- 1. estadísticas y estado del jugador ------------------------------------


def test_player_stats_follow_the_contract(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal(steam64=PLAYER), fake) as client:
        response = client.get(CFTOOLS_URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["configured"] is True
    assert body["cftools_id"] == CID
    stats = body["stats"]
    assert stats["playtime_s"] == 7200
    assert stats["sessions"] == 11
    assert stats["first_seen"].startswith("2029-01-02")
    assert stats["names"] == ["Alfa", "Beta"]
    assert stats["kills"] == {"players": 7, "infected": 3, "animals": 1, "ai": 2}
    assert stats["deaths"] == {"total": 5, "environment": 2, "explosion": 1, "infected": 4}
    assert stats["suicides"] == 3
    assert stats["kdratio"] == 1.4
    assert stats["longest_kill_m"] == 120.5
    assert stats["shots"]["hit_players"] == 9
    assert stats["distance_m"] == 12345.6
    # Ordenadas por kills y con la forma del contrato.
    assert [item["name"] for item in stats["weapons"]] == ["ak74", "aks74u", "cz75"]
    assert all(
        set(item) == {"name", "kills", "hits", "damage", "longest_kill_m"}
        for item in stats["weapons"]
    )
    # Zonas: suma de las armas (head 1+2+1, torso 3+5, leftarm 2).
    assert stats["zones"] == {"head": 4, "leftarm": 2, "torso": 8}
    # El GET de bans da 500 hoy: no se dice «no baneado».
    assert body["status"]["ban"] == "unknown"
    assert body["status"]["whitelist"] == {"expires_at": None, "comment": None}
    assert "baneos" in body["detail"]
    _assert_no_secret(response.text)


def test_weapons_are_capped_at_fifteen(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal("players.view"), fake) as client:
        # 20 armas, cada una con sus kills, en el cuerpo del falso.
        node = {
            "omega": {"playtime": 1, "sessions": 1, "name_history": []},
            "created_at": "2029-01-02T03:04:05Z",
            "updated_at": "2029-01-02T03:04:05Z",
            "game": {
                "dayz": {
                    "weapons": {
                        f"arma{i:02d}": {"kills": i, "hits": 1, "damage": 1.0, "longest_kill": 1.0}
                        for i in range(20)
                    }
                }
            },
        }
        fake.player_body = {CID: node, "status": True}
        response = client.get(CFTOOLS_URL)

    assert response.status_code == 200, response.text
    weapons = response.json()["stats"]["weapons"]
    assert len(weapons) == 15
    # Las 15 de más kills, en orden descendente.
    assert [item["kills"] for item in weapons] == list(range(19, 4, -1))


def test_own_account_is_only_the_session_one(tmp_path: Path):
    """Una alternativa declarada no da acceso a los datos de esa otra cuenta."""
    cfg = _cfg(tmp_path)
    users.init(cfg.db_path)
    users.record_login(cfg.db_path, PLAYER, "Alfa", 1_800_000_000.0)
    who = principal(steam64=PLAYER)
    with fake_cftools() as fake, cftools_app(cfg, who, fake) as client:
        declared = post(client, "/api/me/alts", {"steam64": OTHER})
        own = client.get(CFTOOLS_URL)
        other = client.get(CFTOOLS_URL.replace(PLAYER, OTHER))

    assert declared.status_code == 200, declared.text
    assert declared.json()["added"] is True
    assert OTHER in users.alts_of(cfg.db_path, PLAYER)
    assert own.status_code == 200
    assert other.status_code == 403
    assert "players.view" in other.json()["detail"]
    # La alternativa no se consultó a CFTools.
    assert all(OTHER not in call["query"].get("identifier", "") for call in fake.calls)


def test_third_party_needs_players_view(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal(steam64=OWNER), fake) as client:
            forbidden = client.get(CFTOOLS_URL)
        with cftools_app(cfg, principal("players.view", steam64=OWNER), fake) as client:
            allowed = client.get(CFTOOLS_URL)

    assert forbidden.status_code == 403
    assert allowed.status_code == 200


def test_comments_and_ban_id_only_with_their_permission(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.bans = [ban_entry("ban1", CID_OTHER, reason="trampas", expires_at=None)]
        fake.whitelist = [whitelist_entry(CID_OTHER, comment="nota interna")]
        fake.priority = [whitelist_entry(CID_OTHER, comment="cola vip")]

        with cftools_app(cfg, principal("players.view", steam64=OWNER), fake) as client:
            basic = client.get(CFTOOLS_URL.replace(PLAYER, OTHER)).json()
        with cftools_app(
            cfg,
            principal(
                "players.view", "players.ban", "whitelist.manage", "priority.manage",
                steam64=OWNER,
            ),
            fake,
        ) as client:
            full = client.get(CFTOOLS_URL.replace(PLAYER, OTHER)).json()

    # Con `players.view` y nada más: el motivo sí, las notas internas no.
    assert basic["status"]["ban"]["reason"] == "trampas"
    assert basic["status"]["ban"]["ban_id"] is None
    assert basic["status"]["whitelist"] == {"expires_at": None, "comment": None}
    # Con su permiso: `ban_id` y los dos `comment`.
    assert full["status"]["ban"]["ban_id"] == "ban1"
    assert full["status"]["whitelist"]["comment"] == "nota interna"
    assert full["status"]["priority"]["comment"] == "cola vip"


def test_own_ban_shows_the_reason_but_not_the_ban_id(tmp_path: Path):
    cfg = _cfg(tmp_path)
    who = principal("players.ban", "whitelist.manage", steam64=PLAYER)
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.bans = [ban_entry("ban9", CID, reason="trampas", expires_at=None)]
        with cftools_app(cfg, who, fake) as client:
            body = client.get(CFTOOLS_URL).json()

    assert body["status"]["ban"] == {
        "active": True,
        "reason": "trampas",
        "expires_at": None,
        "ban_id": None,
    }


def test_unknown_account_is_explained_in_detail(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal("players.view"), fake) as client:
        response = client.get(CFTOOLS_URL.replace(PLAYER, "76561190000000099"))

    assert response.status_code == 200
    body = response.json()
    assert body["cftools_id"] is None
    assert body["stats"] is None
    assert body["status"]["ban"] == "unknown"
    assert body["detail"] == "CFTools no conoce esta cuenta"


def test_a_garbage_player_payload_does_not_break_the_route(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.fail_once("player", 200, {"sorpresa": [1, 2, 3]})
        with cftools_app(cfg, principal("players.view"), fake) as client:
            response = client.get(CFTOOLS_URL)

    assert response.status_code == 200
    assert response.json()["stats"] is None


# -- 2. ranking --------------------------------------------------------------


def test_leaderboard_has_no_ids_and_caches_five_minutes(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SGPANEL_CFTOOLS_APPLICATIONID", APP_ID)
    monkeypatch.setenv("SGPANEL_CFTOOLS_SECRET", SECRET)
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake, cftools_app(
        cfg, principal(steam64=PLAYER), fake, clock=_ticker(now)
    ) as client:
        first = client.get("/api/servers/nexo-1/leaderboard")
        second = client.get("/api/servers/nexo-1/leaderboard")

    assert first.status_code == 200, first.text
    body = first.json()
    assert body["configured"] is True
    assert body["stat"] == "kills"
    assert body["cached_at"].endswith("Z")
    assert [row["rank"] for row in body["rows"]] == [1, 2]
    assert body["rows"][0]["name"] == "Alfa"
    for row in body["rows"]:
        assert "cftools_id" not in row
        assert "steam64" not in row
    assert CID not in first.text
    assert second.json()["rows"] == body["rows"]
    assert len(fake.calls_to("GET", f"/v1/server/{SID}/leaderboard")) == 1


def test_leaderboard_validates_its_parameters(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal(steam64=PLAYER), fake) as client:
        for query in (
            "stat=volar",
            "limit=0",
            "limit=101",
            "limit=abc",
            "order=2",
            "order=x",
        ):
            response = client.get(f"/api/servers/nexo-1/leaderboard?{query}")
            assert response.status_code == 400, (query, response.text)
    assert fake.calls == []


def test_leaderboard_is_for_sessions_with_a_steam64_or_emergency(tmp_path: Path):
    cfg = _cfg(tmp_path)
    without_account = Principal("", "sess-x", "password", True, frozenset(), "10.0.0.7")
    emergency = Principal("", "sess-y", "emergency", True, frozenset(), "10.0.0.7")
    with fake_cftools() as fake:
        with cftools_app(cfg, without_account, fake) as client:
            assert client.get("/api/servers/nexo-1/leaderboard").status_code == 403
        with cftools_app(cfg, emergency, fake) as client:
            assert client.get("/api/servers/nexo-1/leaderboard").status_code == 200


def test_a_garbage_leaderboard_is_an_empty_list(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.fail_once("leaderboard", 200, {"leaderboard": "no-es-una-lista"})
        with cftools_app(cfg, principal(steam64=PLAYER), fake) as client:
            response = client.get("/api/servers/nexo-1/leaderboard")

    assert response.status_code == 200
    assert response.json()["rows"] == []


# -- 3. información del servidor ---------------------------------------------


def test_server_info_is_cached_for_a_minute(tmp_path: Path):
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake, cftools_app(
        cfg, principal(steam64=PLAYER), fake, clock=_ticker(now)
    ) as client:
        first = client.get("/api/servers/nexo-1/cftools/info")
        second = client.get("/api/servers/nexo-1/cftools/info")
        now[0] += 61
        third = client.get("/api/servers/nexo-1/cftools/info")

    assert first.json() == {
        "configured": True,
        "uptime_s": 3600,
        "gametime": "12:34",
        "next_restart_utc": "2031-06-02T04:00:00Z",
    }
    assert second.status_code == 200
    assert third.status_code == 200
    assert len(fake.calls_to("GET", f"/v1/server/{SID}/info")) == 2


# -- 4. whitelist y cola de prioridad ----------------------------------------


def test_whitelist_lists_what_the_panel_knows(tmp_path: Path):
    cfg = _cfg(tmp_path)
    users.init(cfg.db_path)
    users.record_login(cfg.db_path, PLAYER, "Alfa", 1_800_000_000.0)
    with fake_cftools() as fake, cftools_app(
        cfg, principal("whitelist.manage", "players.view"), fake
    ) as client:
        before = client.get("/api/servers/nexo-1/whitelist").json()
        # Un perfil consultado antes aprende la pareja sin lookup inverso.
        client.get(f"/api/cftools/{PLAYER}")
        after = client.get("/api/servers/nexo-1/whitelist").json()

    assert before["configured"] is True
    first = before["entries"][0]
    assert first["cftools_id"] == CID
    assert first["comment"] == "beta"
    assert first["from_api"] is True
    assert first["steam64"] is None and first["name"] is None
    assert after["entries"][0]["steam64"] == PLAYER
    assert after["entries"][0]["name"] == "Alfa"
    # El lookup inverso no existe: solo se consultó el perfil que se pidió.
    assert len(fake.calls_to("GET", "/v1/users/lookup")) == 1


def test_whitelist_cache_is_60_seconds_and_dies_on_write(tmp_path: Path):
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake, cftools_app(
        cfg, principal("whitelist.manage"), fake, clock=_ticker(now)
    ) as client:
        client.get("/api/servers/nexo-1/whitelist")
        client.get("/api/servers/nexo-1/whitelist")
        created = post(
            client,
            "/api/servers/nexo-1/whitelist",
            {"steam64": OTHER, "comment": "nuevo", "expires_at": None},
        )
        after = client.get("/api/servers/nexo-1/whitelist")
        now[0] += 61
        client.get("/api/servers/nexo-1/whitelist")

    url = f"/v1/server/{SID}/whitelist"
    assert created.status_code == 204, created.text
    assert len(fake.calls_to("GET", url)) == 3
    entries = after.json()["entries"]
    assert any(entry["cftools_id"] == CID_OTHER for entry in entries)
    assert entries[-1]["comment"] == "nuevo"


def test_whitelist_post_validates_its_body(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(
        cfg, principal("whitelist.manage"), fake
    ) as client:
        cases = [
            {"steam64": "1234", "comment": "x"},
            {"steam64": PLAYER, "comment": ""},
            {"steam64": PLAYER, "comment": "x" * 257},
            {"steam64": PLAYER, "comment": "x", "expires_at": "ayer"},
            {"steam64": PLAYER, "comment": "x", "expires_at": "2001-01-01T00:00:00Z"},
            {"steam64": PLAYER, "comment": "x", "expires_at": 12345},
        ]
        for payload in cases:
            response = post(client, "/api/servers/nexo-1/whitelist", payload)
            assert response.status_code == 400, (payload, response.text)
        # Sin CSRF no se escribe nada.
        no_csrf = client.post(
            "/api/servers/nexo-1/whitelist",
            json={"steam64": PLAYER, "comment": "x"},
        )
    assert no_csrf.status_code == 403
    assert fake.calls_to("POST", f"/v1/server/{SID}/whitelist") == []


def test_whitelist_post_and_delete_write_audit_and_payload(tmp_path: Path):
    cfg = _cfg(tmp_path)
    future = "2031-06-01T10:00:00Z"
    with fake_cftools() as fake, cftools_app(
        cfg, principal("whitelist.manage"), fake
    ) as client:
        created = post(
            client,
            "/api/servers/nexo-1/whitelist",
            {"steam64": OTHER, "comment": "nuevo", "expires_at": future},
        )
        removed = client.request(
            "DELETE",
            f"/api/servers/nexo-1/whitelist/{OTHER}",
            headers={"X-CSRF-Token": "central-csrf"},
        )

    assert created.status_code == 204, created.text
    assert removed.status_code == 204, removed.text
    writes = fake.calls_to("POST", f"/v1/server/{SID}/whitelist")
    assert writes[0]["body"] == {
        "cftools_id": CID_OTHER,
        "expires_at": future,
        "comment": "nuevo",
    }
    deletes = fake.calls_to("DELETE", f"/v1/server/{SID}/whitelist")
    assert deletes[0]["query"] == {"cftools_id": CID_OTHER}

    added = audit.query(cfg.db_path, action="cftools_whitelist_add")
    assert len(added) == 1 and added[0]["target"] == OTHER
    assert added[0]["server_id"] == "nexo-1"
    removed_rows = audit.query(cfg.db_path, action="cftools_whitelist_remove")
    assert len(removed_rows) == 1 and removed_rows[0]["target"] == OTHER


def test_priority_has_its_own_permission(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("whitelist.manage"), fake) as client:
            assert client.get("/api/servers/nexo-1/priority").status_code == 403
            assert (
                post(
                    client,
                    "/api/servers/nexo-1/priority",
                    {"steam64": PLAYER, "comment": "x"},
                ).status_code
                == 403
            )
        with cftools_app(cfg, principal("priority.manage"), fake) as client:
            allowed = client.get("/api/servers/nexo-1/priority")
            written = post(
                client,
                "/api/servers/nexo-1/priority",
                {"steam64": PLAYER, "comment": "cola"},
            )

    assert allowed.status_code == 200
    assert allowed.json()["configured"] is True
    assert written.status_code == 204
    assert fake.calls_to("POST", f"/v1/server/{SID}/queuepriority")[0]["body"]["comment"] == "cola"


# -- 5. baneos ---------------------------------------------------------------


def test_bans_are_unknown_when_cftools_fails(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal("players.ban"), fake) as client:
        response = client.get(f"/api/cftools/bans?steam64={PLAYER}")

    assert response.status_code == 200
    assert response.json() == {
        "configured": True,
        "bans": [],
        "unknown": True,
        "truncated": False,
    }


def test_bans_list_filters_and_hides_the_identifier(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.bans_broken = False
        fake.bans = [
            ban_entry("ban1", CID, reason="trampas", expires_at=None),
            ban_entry("ban2", CID_OTHER, reason="otra", expires_at="2031-01-01T00:00:00Z"),
        ]
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = client.get(f"/api/cftools/bans?steam64={PLAYER}")

    assert response.status_code == 200
    body = response.json()
    assert body["unknown"] is False
    assert [ban["ban_id"] for ban in body["bans"]] == ["ban1"]
    assert body["bans"][0]["active"] is True
    assert "identifier" not in body["bans"][0]


def test_ban_remove_checks_the_id_and_writes_audit(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal("players.ban"), fake) as client:
        bad = client.request(
            "DELETE",
            "/api/cftools/bans/ban.1",
            headers={"X-CSRF-Token": "central-csrf"},
        )
        ok = client.request(
            "DELETE",
            "/api/cftools/bans/ban1",
            headers={"X-CSRF-Token": "central-csrf"},
        )
        no_csrf = client.delete("/api/cftools/bans/ban1")

    assert bad.status_code == 400
    assert ok.status_code == 204, ok.text
    assert no_csrf.status_code == 403
    assert fake.calls_to("DELETE", f"/v1/banlist/{BANLIST}/bans")[0]["query"] == {
        "ban_id": "ban1"
    }
    rows = audit.query(cfg.db_path, action="cftools_ban_remove")
    assert len(rows) == 1 and rows[0]["target"] == "ban1"


def test_ban_goes_through_cftools_first(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal("players.ban"), fake) as client:
        response = post(
            client, f"/api/servers/nexo-1/players/{PLAYER}/ban", {"minutes": 30, "reason": "trampas"}
        )

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "via": "cftools"}
    writes = fake.calls_to("POST", f"/v1/banlist/{BANLIST}/bans")
    assert len(writes) == 1
    sent = writes[0]["body"]
    assert sent["format"] == "cftools_id"
    assert sent["identifier"] == CID
    assert sent["reason"] == "trampas"
    assert sent["expires_at"].endswith("Z")
    # 30 minutos: una fecha futura y cercana, calculada con el reloj de la app.
    moment = _epoch_of(sent["expires_at"])
    now = dt.datetime.now(dt.timezone.utc).timestamp()
    assert now < moment <= now + 31 * 60
    rows = audit.query(cfg.db_path, action="ban")
    assert len(rows) == 1 and "via=cftools" in rows[0]["detail"]
    # El agente no recibió nada: no hay orden en la cola.
    assert not audit.query(cfg.db_path, action="kick")


def test_a_permanent_ban_sends_a_null_expiry(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(cfg, principal("players.ban"), fake) as client:
        response = post(
            client, f"/api/servers/nexo-1/players/{PLAYER}/ban", {"reason": "sin caducidad"}
        )

    assert response.status_code == 200, response.text
    assert response.json()["via"] == "cftools"
    sent = fake.calls_to("POST", f"/v1/banlist/{BANLIST}/bans")[0]["body"]
    assert sent["expires_at"] is None
    assert sent["reason"] == "sin caducidad"


def test_a_5xx_falls_back_to_the_agent(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.fail_once("bans_write", 500, {"error": "unexpected-error"})
        with cftools_app(cfg, principal("players.ban"), fake) as ui:
            app = ui.app
            received: dict[str, Any] = {}

            def agent_loop() -> None:
                with TestClient(app, base_url="https://testserver") as agent:
                    answer = agent.get(
                        "/agent/v1/commands",
                        params={"server_id": "nexo-1", "wait": 5},
                        headers=bearer("tok-machine-a"),
                    )
                    commands = answer.json()["commands"]
                    received["kind"] = commands[0]["kind"] if commands else ""
                    if commands:
                        agent.post(
                            "/agent/v1/results",
                            json={
                                "server_id": "nexo-1",
                                "results": [{"id": commands[0]["id"], "ok": True, "detail": "banned"}],
                            },
                            headers=bearer("tok-machine-a"),
                        )

            thread = threading.Thread(target=agent_loop, daemon=True)
            thread.start()
            response = post(
                ui, f"/api/servers/nexo-1/players/{PLAYER}/ban", {"minutes": 5, "reason": "x"}
            )
            thread.join(10)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["via"] == "agent"
    assert body["fallback_reason"]
    assert received["kind"] == "ban"
    rows = audit.query(cfg.db_path, action="ban")
    assert len(rows) == 1 and "via=agent" in rows[0]["detail"]


def test_a_4xx_does_not_fall_back_to_the_agent(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.fail_once("bans_write", 403, {"error": "no-grant"})
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            response = post(
                client, f"/api/servers/nexo-1/players/{PLAYER}/ban", {"minutes": 5, "reason": "x"}
            )
            queued = client.app.state.central.commands.wait_commands("nexo-1", 0)

    assert response.status_code == 502
    assert "no-grant" in response.json()["detail"]
    assert queued == []


def test_an_account_unknown_to_cftools_falls_back_to_the_agent(tmp_path: Path):
    cfg = _cfg(tmp_path)
    unknown = "76561190000000099"
    with fake_cftools() as fake, cftools_app(cfg, principal("players.ban"), fake) as ui:
        app = ui.app

        def agent_loop() -> None:
            with TestClient(app, base_url="https://testserver") as agent:
                answer = agent.get(
                    "/agent/v1/commands",
                    params={"server_id": "nexo-1", "wait": 5},
                    headers=bearer("tok-machine-a"),
                )
                commands = answer.json()["commands"]
                if commands:
                    agent.post(
                        "/agent/v1/results",
                        json={
                            "server_id": "nexo-1",
                            "results": [{"id": commands[0]["id"], "ok": True, "detail": ""}],
                        },
                        headers=bearer("tok-machine-a"),
                    )

        thread = threading.Thread(target=agent_loop, daemon=True)
        thread.start()
        response = post(
            ui, f"/api/servers/nexo-1/players/{unknown}/ban", {"minutes": 5, "reason": "x"}
        )
        thread.join(10)

    assert response.status_code == 200, response.text
    assert response.json()["via"] == "agent"
    assert response.json()["fallback_reason"] == "CFTools no conoce esta cuenta"


def test_without_banlist_the_ban_route_is_exactly_as_before(tmp_path: Path):
    cfg = _cfg(tmp_path, banlist=False)
    with fake_cftools() as fake, cftools_app(cfg, principal("players.ban"), fake) as ui:
        app = ui.app

        def agent_loop() -> None:
            with TestClient(app, base_url="https://testserver") as agent:
                answer = agent.get(
                    "/agent/v1/commands",
                    params={"server_id": "nexo-1", "wait": 5},
                    headers=bearer("tok-machine-a"),
                )
                commands = answer.json()["commands"]
                if commands:
                    agent.post(
                        "/agent/v1/results",
                        json={
                            "server_id": "nexo-1",
                            "results": [{"id": commands[0]["id"], "ok": True, "detail": "banned"}],
                        },
                        headers=bearer("tok-machine-a"),
                    )

        thread = threading.Thread(target=agent_loop, daemon=True)
        thread.start()
        response = post(
            ui, f"/api/servers/nexo-1/players/{PLAYER}/ban", {"minutes": 5, "reason": "x"}
        )
        thread.join(10)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert "via" not in body and "fallback_reason" not in body
    assert fake.calls_to("POST", f"/v1/banlist/{BANLIST}/bans") == []


# -- robustez ----------------------------------------------------------------


def test_a_429_waits_and_is_not_retried(tmp_path: Path):
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake:
        fake.fail_once(
            "whitelist_get", 429, {"error": "rate-limited"}, {"Retry-After": "30"}
        )
        with cftools_app(
            cfg, principal("whitelist.manage"), fake, clock=_ticker(now)
        ) as client:
            first = client.get("/api/servers/nexo-1/whitelist")
            second = client.get("/api/servers/nexo-1/whitelist")
            now[0] += 31
            third = client.get("/api/servers/nexo-1/whitelist")

    assert first.status_code == 503
    assert first.json() == {"detail": "CFTools pide esperar"}
    assert second.status_code == 503
    assert third.status_code == 200
    assert len(fake.calls_to("GET", f"/v1/server/{SID}/whitelist")) == 2


def test_an_expired_token_is_renewed_once(tmp_path: Path):
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake:
        fake.expired_once = 1
        with cftools_app(cfg, principal("whitelist.manage"), fake) as client:
            response = client.get("/api/servers/nexo-1/whitelist")

    assert response.status_code == 200, response.text
    assert len(fake.calls_to("POST", "/v1/auth/register")) == 2


def test_lists_are_truncated_by_entries_and_by_size(tmp_path: Path):
    cfg = _cfg(tmp_path)
    now = [1000.0]
    with fake_cftools() as fake, cftools_app(
        cfg, principal("whitelist.manage"), fake, clock=_ticker(now)
    ) as client:
        fake.whitelist = [whitelist_entry(CID) for _ in range(5001)]
        by_entries = client.get("/api/servers/nexo-1/whitelist").json()
        # Un cuerpo de más de 2 MiB se corta: lista vacía y `truncated`.
        fake.whitelist = [whitelist_entry(CID, comment="x" * 600) for _ in range(5001)]
        now[0] += 61  # la caché de 60 s no tapa la segunda lectura
        by_size = client.get("/api/servers/nexo-1/whitelist").json()

    assert by_entries["truncated"] is True
    assert len(by_entries["entries"]) == 5000
    assert by_size == {"configured": True, "entries": [], "truncated": True}


def test_without_the_server_id_every_route_says_configured_false(tmp_path: Path):
    cfg = _cfg(tmp_path, banlist=False)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.view", "whitelist.manage", steam64=OWNER), fake) as client:
            stats = client.get(f"/api/servers/nexo-2/players/{PLAYER}/cftools").json()
            board = client.get("/api/servers/nexo-2/leaderboard").json()
            info = client.get("/api/servers/nexo-2/cftools/info").json()
            white = client.get("/api/servers/nexo-2/whitelist").json()
        # Ninguna de las rutas del servidor tocó la red.
        assert fake.calls == []
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            bans = client.get(f"/api/cftools/bans?steam64={PLAYER}")
    assert stats["configured"] is False and stats["stats"] is None
    assert board == {"configured": False, "stat": "kills", "rows": [], "cached_at": None}
    assert info["configured"] is False and info["uptime_s"] is None
    assert white == {"configured": False, "entries": [], "truncated": False}
    # Sin `banlist_id` el cliente no lo intenta: `configured: false`.
    assert bans.json()["configured"] is False


def test_a_disabled_cftools_never_touches_the_network(tmp_path: Path):
    cfg = _cfg(tmp_path, enabled=False)
    with fake_cftools() as fake:
        with cftools_app(cfg, principal("players.view", steam64=OWNER), fake) as client:
            response = client.get(CFTOOLS_URL)
    assert response.json()["configured"] is False
    assert fake.calls == []


def test_no_credential_reaches_a_response_or_a_log(tmp_path: Path, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = _cfg(tmp_path)
    texts: list[str] = []
    with fake_cftools() as fake:
        fake.fail_once("bans_write", 500, {"error": "unexpected-error"})
        with cftools_app(cfg, principal("players.ban"), fake) as client:
            texts.append(client.get(f"/api/cftools/bans?steam64={PLAYER}").text)
            texts.append(client.get(f"/api/servers/nexo-1/cftools/info").text)
            texts.append(client.get("/api/servers/nexo-1/leaderboard").text)
            # Un fallo del alta también deja un `detail` seguro.
            texts.append(
                post(
                    client,
                    "/api/servers/nexo-1/whitelist",
                    {"steam64": PLAYER, "comment": "x"},
                ).text
            )
    assert all(SECRET not in text and APP_ID not in text for text in texts)
    assert SECRET not in caplog.text and APP_ID not in caplog.text


def test_the_fake_shapes_come_from_the_measured_json():
    """El falso se construye desde `CFTOOLS-SHAPES.json`, no de la API real."""
    from . import cftools_fake

    assert cftools_fake.SHAPES, "falta tests/fixtures/cftools-shapes.json"
    entry = whitelist_entry(CID)
    assert entry["user"] == {"cftools_id": CID}
    assert entry["links"] == [] or isinstance(entry["links"], list)
    assert entry["meta"]["from_api"] is True


def test_an_entry_without_a_known_steam64_is_removed_by_its_cftools_id(tmp_path: Path):
    """CFTools no da el Steam64 en sus listas: la baja por `cftools_id` no hace lookup."""
    cfg = _cfg(tmp_path)
    with fake_cftools() as fake, cftools_app(
        cfg, principal("priority.manage"), fake
    ) as client:
        removed = client.request(
            "DELETE",
            f"/api/servers/nexo-1/priority/{CID_OTHER}",
            headers={"X-CSRF-Token": "central-csrf"},
        )
        bad = client.request(
            "DELETE",
            "/api/servers/nexo-1/priority/" + "g" * 24,
            headers={"X-CSRF-Token": "central-csrf"},
        )
    assert removed.status_code == 204, removed.text
    assert bad.status_code == 400
    deletes = fake.calls_to("DELETE", f"/v1/server/{SID}/queuepriority")
    assert [d["query"] for d in deletes] == [{"cftools_id": CID_OTHER}]
    assert fake.calls_to("GET", "/v1/users/lookup") == []
    rows = audit.query(cfg.db_path, action="cftools_priority_remove")
    assert len(rows) == 1 and rows[0]["target"] == CID_OTHER
