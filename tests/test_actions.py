"""actions.py + gate 6: kick por GUID y reset con sus precondiciones."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from sgpanel import actions
from sgpanel.sources import groups as groups_source
from sgpanel.sources import playersdb

from .conftest import BE_GUID, FIXTURES, FakeRconServer, STEAM64, api_post, logged_client, make_config, players_text

GSTATE = groups_source.read_groups(FIXTURES)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cfg(tmp_path: Path, fake: FakeRconServer | None, mode: str, profile: Path, db: Path):
    return make_config(tmp_path, mode=mode, rcon_port=fake.port if fake else 1, profile_dir=profile, players_db=db)


# -- kick -----------------------------------------------------------------

def test_kick_online_player(tmp_path: Path):
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        cfg = _cfg(tmp_path, fake, "delete", FIXTURES, FIXTURES / "players.db")
        result = actions.kick_player(cfg, GSTATE, STEAM64, "motivo", actor="test")
    assert result["slot"] == 1 and result["kicked"] == "Dev"
    assert any(cmd.startswith("kick 1 ") for cmd in fake.commands)


def test_kick_offline_or_guid_mismatch_is_409(tmp_path: Path):
    with FakeRconServer(players_text=players_text(("0" * 32, "Otro"))) as fake:
        cfg = _cfg(tmp_path, fake, "delete", FIXTURES, FIXTURES / "players.db")
        with pytest.raises(actions.ActionError) as exc:
            actions.kick_player(cfg, GSTATE, STEAM64, "motivo", actor="test")
    assert exc.value.status_code == 409
    assert not any(cmd.startswith("kick") for cmd in fake.commands)  # nunca por nombre


def test_kick_unknown_steam_and_unreadable_groups_409(tmp_path: Path):
    cfg = _cfg(tmp_path, None, "delete", FIXTURES, FIXTURES / "players.db")
    with pytest.raises(actions.ActionError) as exc:
        actions.kick_player(cfg, GSTATE, "76561190000000002", "m", actor="t")
    assert exc.value.status_code == 409
    with pytest.raises(actions.ActionError) as exc:
        actions.kick_player(cfg, groups_source.GroupsState(status="unreadable"), STEAM64, "m", actor="t")
    assert exc.value.status_code == 409


# -- reset: gate 6 ----------------------------------------------------------

def test_reset_pending_409_and_db_untouched(tmp_path: Path, profile_copy: Path, players_db_copy: Path):
    before = _digest(players_db_copy)
    cfg = _cfg(tmp_path, None, "pending", profile_copy, players_db_copy)
    with pytest.raises(actions.ActionError) as exc:
        actions.reset_character(cfg, GSTATE, STEAM64, actor="t", confirm=True)
    assert exc.value.status_code == 409
    assert _digest(players_db_copy) == before and not list(cfg.backups_dir.glob("*.db"))


def test_reset_online_409_and_db_untouched(tmp_path: Path, profile_copy: Path, players_db_copy: Path):
    before = _digest(players_db_copy)
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        cfg = _cfg(tmp_path, fake, "delete", profile_copy, players_db_copy)
        with pytest.raises(actions.ActionError) as exc:
            actions.reset_character(cfg, GSTATE, STEAM64, actor="t", confirm=True)
    assert exc.value.status_code == 409
    assert _digest(players_db_copy) == before and not list(cfg.backups_dir.glob("*.db"))


def test_reset_rcon_down_503_and_db_untouched(tmp_path: Path, profile_copy: Path, players_db_copy: Path):
    before = _digest(players_db_copy)
    cfg = _cfg(tmp_path, None, "delete", profile_copy, players_db_copy)
    with pytest.raises(actions.ActionError) as exc:
        actions.reset_character(cfg, GSTATE, STEAM64, actor="t", confirm=True)
    assert exc.value.status_code == 503
    assert _digest(players_db_copy) == before and not list(cfg.backups_dir.glob("*.db"))


def test_reset_without_adm_disconnect_409(tmp_path: Path, players_db_copy: Path):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "server.ADM").write_text(
        "AdminLog started on 2026-12-03 at 18:22:22\n"
        '18:23:57 | Player "TestPlayerA" (id=WZp_byq7TJ985mzZG0hKuPk86Hve32JiIAxUJDAAmQE= pos=<1, 2, 3>) is connected\n'
    )
    before = _digest(players_db_copy)
    with FakeRconServer(players_text="") as fake:
        cfg = _cfg(tmp_path, fake, "delete", profile, players_db_copy)
        with pytest.raises(actions.ActionError) as exc:
            actions.reset_character(cfg, GSTATE, STEAM64, actor="t", confirm=True)
    assert exc.value.status_code == 409
    assert _digest(players_db_copy) == before


def test_reset_delete_happy_path(tmp_path: Path, profile_copy: Path, players_db_copy: Path):
    with FakeRconServer(players_text="") as fake:
        cfg = _cfg(tmp_path, fake, "delete", profile_copy, players_db_copy)
        result = actions.reset_character(cfg, GSTATE, STEAM64, actor="t", confirm=True)
    assert result["status"] == "done" and result["mode"] == "delete" and result["affected"] == 1
    assert playersdb.list_players(players_db_copy) == {}  # DELETE aplicado
    assert Path(result["backup"]).is_file() and len(list(cfg.backups_dir.glob("players-*.db"))) == 1


def test_reset_requires_confirm(tmp_path: Path, profile_copy: Path, players_db_copy: Path):
    with FakeRconServer(players_text="") as fake:
        cfg = _cfg(tmp_path, fake, "delete", profile_copy, players_db_copy)
        with pytest.raises(actions.ActionError) as exc:
            actions.reset_character(cfg, GSTATE, STEAM64, actor="t", confirm=False)
    assert exc.value.status_code == 400


def test_reset_queued_does_not_touch_db(tmp_path: Path, profile_copy: Path, players_db_copy: Path):
    before = _digest(players_db_copy)
    with FakeRconServer(players_text="") as fake:
        cfg = _cfg(tmp_path, fake, "queued", profile_copy, players_db_copy)
        result = actions.reset_character(cfg, GSTATE, STEAM64, actor="t", confirm=True)
    assert result["status"] == "queued"
    assert _digest(players_db_copy) == before


# -- reset via HTTP (gate 6 sobre la API) -----------------------------------

def test_http_reset_pending_409(tmp_path: Path, players_db_copy: Path):
    before = _digest(players_db_copy)
    cfg = make_config(tmp_path, mode="pending", players_db=players_db_copy)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/players/{STEAM64}/reset", {"confirm": True})
    assert response.status_code == 409
    assert _digest(players_db_copy) == before


def test_http_reset_rcon_down_503(tmp_path: Path, players_db_copy: Path):
    before = _digest(players_db_copy)
    cfg = make_config(tmp_path, mode="delete", rcon_port=1, players_db=players_db_copy)
    with logged_client(cfg) as client:
        response = api_post(client, f"/api/players/{STEAM64}/reset", {"confirm": True})
    assert response.status_code == 503
    assert _digest(players_db_copy) == before
