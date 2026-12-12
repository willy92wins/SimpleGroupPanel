"""Órdenes del agente: lista cerrada, caducidad, args y memoria de ids."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from sgpanel.agent import commands as agent_commands
from sgpanel.agent.commands import CommandExecutor, validate_command
from sgpanel.agent.snapshot import iso_z
from sgpanel.sources import groups as groups_source

from .conftest import BE_GUID, FIXTURES, STEAM64, FakeRconServer, make_config, players_text

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 11, 18, 0, 0, tzinfo=UTC).timestamp()
ISSUER = "76561190000000001"
OTHER_STEAM = "76561190000000002"


def _command(
    kind: str,
    args: dict,
    *,
    cid: str = "c_0001",
    expires_in: float = 60.0,
    issued_by: str = ISSUER,
) -> dict:
    return {
        "id": cid,
        "kind": kind,
        "args": args,
        "issued_by": issued_by,
        "issued_at": iso_z(NOW),
        "expires_at": iso_z(NOW + expires_in),
    }


@pytest.fixture()
def rcon() -> FakeRconServer:
    with FakeRconServer(
        players_text=players_text((BE_GUID, "Dev")),
        guid_bans=[(BE_GUID, None, "viejo")],
        ip_bans=[("203.0.113.7", 30, "ip")],
    ) as fake:
        yield fake


@pytest.fixture()
def executor(tmp_path: Path, rcon: FakeRconServer) -> CommandExecutor:
    cfg = make_config(tmp_path, rcon_port=rcon.port, profile_dir=FIXTURES)
    gstate = groups_source.read_groups(FIXTURES)
    return CommandExecutor(cfg, clock=lambda: NOW, groups_reader=lambda: gstate)


# -- órdenes válidas --------------------------------------------------------


def test_kick_executes_action(executor: CommandExecutor, rcon: FakeRconServer) -> None:
    result = executor.handle(_command("kick", {"steam64": STEAM64, "reason": "test"}))

    assert result["ok"] is True, result
    assert result["id"] == "c_0001"
    assert result["detail"] == "kicked"
    assert result["data"]["steam64"] == STEAM64
    assert any(command.startswith("kick ") for command in rcon.commands)


def test_ban_executes_action(executor: CommandExecutor, rcon: FakeRconServer) -> None:
    result = executor.handle(
        _command("ban", {"steam64": OTHER_STEAM, "minutes": 0, "reason": "test"})
    )

    assert result["ok"] is True, result
    assert result["detail"] == "banned"
    assert result["data"]["mode"] == "offline"
    assert result["data"]["minutes"] == 0
    assert any(command.startswith("addBan ") for command in rcon.commands)


def test_unban_executes_action(executor: CommandExecutor, rcon: FakeRconServer) -> None:
    result = executor.handle(_command("unban", {"guid": BE_GUID.upper()}))

    assert result["ok"] is True, result
    assert result["detail"] == "unbanned"
    assert result["data"]["removed_index"] == 1
    assert any(command.startswith("removeBan ") for command in rcon.commands)


def test_bans_list_returns_bans_data(executor: CommandExecutor) -> None:
    result = executor.handle(_command("bans_list", {}))

    assert result["ok"] is True, result
    assert result["detail"] == ""
    assert set(result["data"]) == {"guid_bans", "ip_bans"}  # contrato v1: lo mismo que GET /api/bans
    bans = result["data"]["guid_bans"]
    assert bans[0]["guid"] == BE_GUID
    assert bans[0]["reason"] == "viejo"
    assert bans[0]["steam64"] == "76561190000000001"


# -- rechazos (sin ejecutar) ------------------------------------------------


@pytest.mark.parametrize(
    ("command", "detail"),
    [
        (_command("teleport", {"steam64": OTHER_STEAM}), "unknown_kind"),
        (_command("kick", {"steam64": OTHER_STEAM}), "bad_args"),  # falta reason
        (_command("kick", {"steam64": OTHER_STEAM, "reason": "x", "extra": 1}), "bad_args"),
        (_command("kick", {"steam64": "123", "reason": "x"}), "bad_args"),
        (_command("ban", {"steam64": OTHER_STEAM, "minutes": True, "reason": "x"}), "bad_args"),
        (_command("ban", {"steam64": OTHER_STEAM, "minutes": -1, "reason": "x"}), "bad_args"),
        (_command("ban", {"steam64": OTHER_STEAM, "minutes": 1}), "bad_args"),
        (_command("unban", {"guid": "abc"}), "bad_args"),
        (_command("bans_list", {"extra": 1}), "bad_args"),
        (_command("kick", {"steam64": OTHER_STEAM, "reason": "x"}, expires_in=-1), "expired"),
    ],
)
def test_refusals_do_not_execute(
    executor: CommandExecutor, rcon: FakeRconServer, command: dict, detail: str
) -> None:
    result = executor.handle(command)

    assert result["ok"] is False
    assert result["detail"] == detail
    assert result["data"] == {}
    assert rcon.commands == []


def test_malformed_envelope_is_bad_args(executor: CommandExecutor) -> None:
    base = _command("kick", {"steam64": OTHER_STEAM, "reason": "x"})
    for broken in (
        None,
        {},
        {**base, "id": ""},
        {**base, "kind": ""},
        {**base, "args": []},
        {**base, "issued_by": ""},
        {**base, "issued_at": "ayer"},
        {**base, "expires_at": ""},
    ):
        result = executor.handle(broken)
        assert result["ok"] is False
        assert result["detail"] == "bad_args"


def test_expired_is_rejected_even_with_bad_args(executor: CommandExecutor) -> None:
    command = _command("kick", {"steam64": "nope"}, expires_in=-1)
    assert validate_command(command, now=NOW) == "expired"


def test_rcon_failure_is_reported(executor: CommandExecutor) -> None:
    executor.cfg.rcon.port = 1  # nada escucha ahí
    executor.cfg.rcon.timeout = 0.1
    result = executor.handle(_command("bans_list", {}))

    assert result["ok"] is False
    assert result["detail"].startswith("rcon_error: ")


# -- memoría de ids ---------------------------------------------------------


def test_repeated_id_is_not_executed_twice(executor: CommandExecutor, rcon: FakeRconServer) -> None:
    command = _command("kick", {"steam64": STEAM64, "reason": "test"})
    first = executor.handle(command)
    kicks = [entry for entry in rcon.commands if entry.startswith("kick ")]
    second = executor.handle(command)

    assert first == second
    assert [entry for entry in rcon.commands if entry.startswith("kick ")] == kicks
    assert len(executor) == 1


def test_remembers_only_the_last_1000_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_kick(cfg, groups_state, steam64, reason, actor):
        calls.append(steam64)
        return {"kicked": "Dev"}

    monkeypatch.setattr(agent_commands.actions, "kick_player", fake_kick)
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=FIXTURES)
    executor = CommandExecutor(cfg, clock=lambda: NOW, groups_reader=lambda: None)

    for index in range(1001):
        result = executor.handle(
            _command("kick", {"steam64": OTHER_STEAM, "reason": "x"}, cid=f"c_{index:04d}")
        )
        assert result["ok"] is True

    assert len(calls) == 1001
    assert len(executor) == agent_commands.REMEMBERED_IDS == 1000
    # El id más viejo ya no se recuerda: se vuelve a ejecutar (el central ya
    # no puede reentregarlo sin resultado; la memoria es solo la ventana).
    executor.handle(_command("kick", {"steam64": OTHER_STEAM, "reason": "x"}, cid="c_0000"))
    assert len(calls) == 1002


def test_actor_is_issued_by(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_kick(cfg, groups_state, steam64, reason, actor):
        seen.append(actor)
        return {}

    monkeypatch.setattr(agent_commands.actions, "kick_player", fake_kick)
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=FIXTURES)
    executor = CommandExecutor(cfg, clock=lambda: NOW, groups_reader=lambda: None)

    executor.handle(_command("kick", {"steam64": OTHER_STEAM, "reason": "x"}, issued_by=ISSUER))

    assert seen == [ISSUER]
