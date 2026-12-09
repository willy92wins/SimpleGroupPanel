"""Bans V1.6 (SPEC §1): parser, acciones y endpoints."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sgpanel import actions, audit, rcon
from sgpanel.app import create_app
from sgpanel.sources import groups as groups_source

from .conftest import (
    BE_GUID,
    FIXTURES,
    STEAM64,
    FakeRconServer,
    api_post,
    logged_client,
    make_config,
    players_text,
)

GSTATE = groups_source.read_groups(FIXTURES)
OTHER_GUID = "a" * 32


def _cfg(tmp_path: Path, fake: FakeRconServer | None):
    return make_config(
        tmp_path,
        mode="delete",
        rcon_port=fake.port if fake is not None else 1,
        profile_dir=FIXTURES,
        players_db=FIXTURES / "players.db",
    )


def _audit_entries(cfg) -> list[dict]:
    return audit.recent(cfg.db_path)


# -- parse_bans ------------------------------------------------------------

def test_parse_bans_typical_output():
    text = "\n".join(
        [
            "GUID Bans:",
            "[#] [GUID] [Minutes left] [Reason]",
            "-" * 70,
            "1   8bbad58d9432569bd027e6c7346a95d3   perm   Cheto descarado",
            f"2   {OTHER_GUID}   120    Insultos en el chat global",
            "3   bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb   -     Motivo con espacios y 123",
            "",
            "IP Bans:",
            "[#] [IP Address] [Minutes left] [Reason]",
            "-" * 70,
            "4   203.0.113.7   45   Flood",
            "",
        ]
    )
    bans = rcon.parse_bans(text)

    assert [b.index for b in bans.guid_bans] == [1, 2, 3]
    assert bans.guid_bans[0].value == BE_GUID
    assert bans.guid_bans[0].minutes_left is None  # perm
    assert bans.guid_bans[0].reason == "Cheto descarado"
    assert bans.guid_bans[1].minutes_left == 120
    assert bans.guid_bans[1].reason == "Insultos en el chat global"
    assert bans.guid_bans[2].minutes_left is None  # "-" también es permanente
    assert bans.guid_bans[2].reason == "Motivo con espacios y 123"

    assert len(bans.ip_bans) == 1
    assert bans.ip_bans[0].index == 4
    assert bans.ip_bans[0].value == "203.0.113.7"
    assert bans.ip_bans[0].minutes_left == 45
    assert bans.ip_bans[0].reason == "Flood"


def test_parse_bans_empty_output():
    bans = rcon.parse_bans("")
    assert bans.guid_bans == [] and bans.ip_bans == []


def test_parse_bans_empty_ip_block():
    bans = rcon.parse_bans(
        "GUID Bans:\n"
        "[#] [GUID] [Minutes left] [Reason]\n"
        f"1   {BE_GUID}   perm   uno\n"
        "IP Bans:\n"
        "[#] [IP Address] [Minutes left] [Reason]\n"
    )
    assert len(bans.guid_bans) == 1
    assert bans.ip_bans == []


def test_parse_bans_ignores_garbage_and_headers():
    text = (
        "basura total\n"
        "[#] [GUID] [Minutes left] [Reason]\n"
        "-------------------------------\n"
        "esto tampoco es una fila\n"
        "\n"
    )
    bans = rcon.parse_bans(text)
    assert bans.guid_bans == [] and bans.ip_bans == []


def test_parse_bans_without_section_header_guesses_by_shape():
    bans = rcon.parse_bans(
        f"1   {BE_GUID}   30   guid suelto\n"
        "2   198.51.100.9   perm   ip suelta\n"
    )
    assert [b.value for b in bans.guid_bans] == [BE_GUID]
    assert [b.value for b in bans.ip_bans] == ["198.51.100.9"]


def test_find_guid_is_case_insensitive():
    bans = rcon.parse_bans(f"GUID Bans:\n1   {BE_GUID.upper()}   perm   x\n")
    found = bans.find_guid(BE_GUID)
    assert found is not None and found.index == 1
    assert bans.find_guid("0" * 32) is None


def test_rcon_ban_methods_against_fake_server():
    guid2 = "c" * 32
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        with rcon.RconClient("127.0.0.1", fake.port, "test-rcon-not-real", timeout=1.0) as client:
            assert client.bans().guid_bans == []
            client.ban(1, 30, "por slot")
            client.add_ban(guid2, 0, "por guid")
            bans = client.bans()
            assert [ban.value for ban in bans.guid_bans] == [BE_GUID, guid2]
            assert bans.guid_bans[0].minutes_left == 30
            found = bans.find_guid(BE_GUID)
            assert found is not None and found.minutes_left == 30
            client.remove_ban(found.index)
            after = client.bans()
            assert after.find_guid(BE_GUID) is None
            assert after.find_guid(guid2) is not None
            with pytest.raises(ValueError):
                client.add_ban("no-es-un-guid", 0, "x")


# -- acciones: ban ---------------------------------------------------------

def test_ban_online_uses_ban_slot_and_audits(tmp_path: Path):
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        cfg = _cfg(tmp_path, fake)
        result = actions.ban_player(cfg, GSTATE, STEAM64, 60, "cheto con espacios", "tester")

    assert result == {"mode": "online", "guid": BE_GUID, "minutes": 60, "reason": "cheto con espacios"}
    assert any(cmd.startswith("ban 1 60 ") for cmd in fake.commands)
    assert not any(cmd.startswith("addBan") for cmd in fake.commands)
    entries = _audit_entries(cfg)
    assert entries[0]["action"] == "ban" and entries[0]["result"] == "ok"
    assert entries[0]["detail"].startswith("modo=online slot=1")


def test_ban_offline_uses_addban(tmp_path: Path):
    with FakeRconServer(players_text="") as fake:
        cfg = _cfg(tmp_path, fake)
        result = actions.ban_player(cfg, GSTATE, STEAM64, 0, "permanente", "tester")

    assert result["mode"] == "offline" and result["minutes"] == 0
    assert any(cmd.startswith(f"addBan {BE_GUID} 0 ") for cmd in fake.commands)
    assert not any(cmd.startswith("ban ") for cmd in fake.commands)


def test_ban_rcon_down_503_and_nothing_ok_audited(tmp_path: Path):
    cfg = _cfg(tmp_path, None)
    with pytest.raises(actions.ActionError) as exc:
        actions.ban_player(cfg, GSTATE, STEAM64, 60, "m", "tester")

    assert exc.value.status_code == 503
    entries = _audit_entries(cfg)
    assert entries and all(entry["result"] != "ok" for entry in entries)


def test_ban_not_visible_after_order_is_502(tmp_path: Path):
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev")), store_bans=False) as fake:
        cfg = _cfg(tmp_path, fake)
        with pytest.raises(actions.ActionError) as exc:
            actions.ban_player(cfg, GSTATE, STEAM64, 60, "m", "tester")

    assert exc.value.status_code == 502
    assert "no aparece" in exc.value.detail
    entries = _audit_entries(cfg)
    assert entries[0]["result"] == "error"
    assert "no aparece" in entries[0]["detail"]


@pytest.mark.parametrize("minutes", [-1, 5_256_001, "muchos", 1.5, True])
def test_ban_invalid_minutes_400_without_touching_rcon(tmp_path: Path, minutes):
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        cfg = _cfg(tmp_path, fake)
        with pytest.raises(actions.ActionError) as exc:
            actions.ban_player(cfg, GSTATE, STEAM64, minutes, "m", "tester")
    assert exc.value.status_code == 400
    assert fake.commands == []


def test_ban_invalid_steam64_400(tmp_path: Path):
    cfg = _cfg(tmp_path, None)
    with pytest.raises(actions.ActionError) as exc:
        actions.ban_player(cfg, GSTATE, "no-es-steam", 0, "m", "tester")
    assert exc.value.status_code == 400


def test_ban_reason_is_sanitized_and_capped(tmp_path: Path):
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        cfg = _cfg(tmp_path, fake)
        result = actions.ban_player(cfg, GSTATE, STEAM64, 5, "x" * 300, "tester")
    assert len(result["reason"]) == actions.MAX_BAN_REASON
    assert any(cmd.endswith("x" * actions.MAX_BAN_REASON) for cmd in fake.commands)


# -- acciones: listado y quitar ban ---------------------------------------

def test_list_bans_maps_known_steam64_and_name(tmp_path: Path):
    with FakeRconServer(
        guid_bans=[(BE_GUID, None, "permanente"), (OTHER_GUID, 30, "otro")],
        ip_bans=[("203.0.113.7", 10, "flood")],
    ) as fake:
        cfg = _cfg(tmp_path, fake)
        result = actions.list_bans(cfg, GSTATE)

    assert result["guid_bans"][0] == {
        "index": 1,
        "guid": BE_GUID,
        "minutes_left": None,
        "reason": "permanente",
        "steam64": STEAM64,
        "name": "Dev",
    }
    assert result["guid_bans"][1]["steam64"] is None and result["guid_bans"][1]["name"] is None
    assert result["ip_bans"] == [
        {"index": 3, "ip": "203.0.113.7", "minutes_left": 10, "reason": "flood"}
    ]


def test_list_bans_rcon_down_503(tmp_path: Path):
    with pytest.raises(actions.ActionError) as exc:
        actions.list_bans(_cfg(tmp_path, None), GSTATE)
    assert exc.value.status_code == 503


def test_unban_rereads_and_uses_shifted_index(tmp_path: Path):
    with FakeRconServer(guid_bans=[(BE_GUID, None, "original")]) as fake:
        def insert_between_reads(read_number: int) -> None:
            if read_number == 1:
                fake.guid_bans.insert(0, [OTHER_GUID, 30, "insertado entre lecturas"])

        fake.on_bans = insert_between_reads
        cfg = _cfg(tmp_path, fake)
        result = actions.unban_guid(cfg, BE_GUID, "tester")

    assert result == {"removed_index": 2}  # el índice vigente, no el que vio la UI
    assert "removeBan 2" in fake.commands
    assert [ban[0] for ban in fake.guid_bans] == [OTHER_GUID]
    entries = _audit_entries(cfg)
    assert entries[0]["action"] == "unban" and entries[0]["result"] == "ok"


def test_unban_unknown_guid_is_404(tmp_path: Path):
    with FakeRconServer() as fake:
        cfg = _cfg(tmp_path, fake)
        with pytest.raises(actions.ActionError) as exc:
            actions.unban_guid(cfg, BE_GUID, "tester")
    assert exc.value.status_code == 404
    assert not any(cmd.startswith("removeBan") for cmd in fake.commands)


def test_unban_invalid_guid_is_400(tmp_path: Path):
    with FakeRconServer() as fake:
        cfg = _cfg(tmp_path, fake)
        with pytest.raises(actions.ActionError) as exc:
            actions.unban_guid(cfg, "zzz", "tester")
    assert exc.value.status_code == 400


def test_unban_still_present_after_order_is_409(tmp_path: Path):
    # El servidor acepta removeBan pero no quita nada: el GUID sigue en la lista.
    with FakeRconServer(guid_bans=[(BE_GUID, None, "original")]) as fake:
        fake._handle_remove_ban = lambda command: "OK"  # type: ignore[method-assign]
        cfg = _cfg(tmp_path, fake)
        with pytest.raises(actions.ActionError) as exc:
            actions.unban_guid(cfg, BE_GUID, "tester")

    assert exc.value.status_code == 409
    assert "sigue en la lista" in exc.value.detail
    entries = _audit_entries(cfg)
    assert entries[0]["result"] == "error"


# -- endpoints HTTP --------------------------------------------------------

def test_bans_endpoints_require_session(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    with TestClient(create_app(cfg), base_url="https://testserver") as client:
        assert client.get("/api/bans").status_code == 401
        assert client.post(f"/api/players/{STEAM64}/ban", json={"minutes": 1}).status_code == 401
        assert client.post(f"/api/bans/guid/{BE_GUID}/remove").status_code == 401


def test_bans_post_requires_csrf(tmp_path: Path):
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        cfg = _cfg(tmp_path, fake)
        with logged_client(cfg) as client:
            assert client.post(f"/api/players/{STEAM64}/ban", json={"minutes": 10}).status_code == 403
            assert client.post(f"/api/bans/guid/{BE_GUID}/remove").status_code == 403
    assert not any(cmd.startswith("ban") for cmd in fake.commands)


def test_http_ban_list_remove_happy_flow(tmp_path: Path):
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        cfg = _cfg(tmp_path, fake)
        with logged_client(cfg) as client:
            banned = api_post(
                client,
                f"/api/players/{STEAM64}/ban",
                {"minutes": 60, "reason": "motivo de prueba con espacios"},
            )
            assert banned.status_code == 200, banned.text
            assert banned.json() == {
                "ok": True,
                "mode": "online",
                "guid": BE_GUID,
                "minutes": 60,
                "reason": "motivo de prueba con espacios",
            }

            listed = client.get("/api/bans")
            assert listed.status_code == 200
            body = listed.json()
            assert body["ok"] is True
            assert body["guid_bans"] == [
                {
                    "index": 1,
                    "guid": BE_GUID,
                    "minutes_left": 60,
                    "reason": "motivo de prueba con espacios",
                    "steam64": STEAM64,
                    "name": "Dev",
                }
            ]
            assert body["ip_bans"] == []

            removed = api_post(client, f"/api/bans/guid/{BE_GUID}/remove", {})
            assert removed.status_code == 200, removed.text
            assert removed.json() == {"ok": True, "removed_index": 1}
            assert client.get("/api/bans").json()["guid_bans"] == []


def test_http_ban_bad_minutes_400(tmp_path: Path):
    with FakeRconServer() as fake:
        cfg = _cfg(tmp_path, fake)
        with logged_client(cfg) as client:
            response = api_post(client, f"/api/players/{STEAM64}/ban", {"minutes": -5, "reason": "x"})
            assert response.status_code == 400
            response = api_post(client, f"/api/players/{STEAM64}/ban", {"minutes": 5_256_001})
            assert response.status_code == 400


def test_http_unban_unknown_guid_404(tmp_path: Path):
    with FakeRconServer() as fake:
        cfg = _cfg(tmp_path, fake)
        with logged_client(cfg) as client:
            response = api_post(client, f"/api/bans/guid/{BE_GUID}/remove", {})
    assert response.status_code == 404


def test_http_bans_rcon_down_503(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    with logged_client(cfg) as client:
        assert client.get("/api/bans").status_code == 503
        response = api_post(client, f"/api/players/{STEAM64}/ban", {"minutes": 10})
    assert response.status_code == 503
