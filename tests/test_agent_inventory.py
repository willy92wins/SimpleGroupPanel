"""Órdenes de inventario del agente (`inventory_photo`, `inventory_snapshot`).

El agente lee su propio perfil (nunca una ruta que venga del central) y el
Steam64 pasa por el patrón del contrato. La foto nueva llega por el `outbox` del
mod, como en el flujo 1.x.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from sgpanel import inventory
from sgpanel.agent import commands as agent_commands
from sgpanel.agent.commands import CommandExecutor
from sgpanel.agent.snapshot import iso_z
from sgpanel.sources import adminqueue, inventorysource

from .conftest import STEAM64, make_config
from .fakemod import FakeMod, realistic_inventory

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 12, 18, 0, 0, tzinfo=UTC).timestamp()
OTHER = "76561190000000002"


def _command(kind: str, args: dict, *, cid: str = "c_inv") -> dict[str, Any]:
    return {
        "id": cid,
        "kind": kind,
        "args": args,
        "issued_by": "76561190000000003",
        "issued_at": iso_z(NOW),
        "expires_at": iso_z(NOW + 60),
    }


def _profile(tmp_path: Path) -> Path:
    profile = tmp_path / "profile"
    profile.mkdir()
    return profile


def _write_photo(profile: Path, *, base: Path, data: dict[str, Any] | None = None) -> Path:
    directory = base / "snapshots"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{STEAM64}.json"
    path.write_text(json.dumps(data or realistic_inventory(STEAM64)), encoding="utf-8")
    return path


@pytest.fixture()
def executor(tmp_path: Path) -> CommandExecutor:
    cfg = make_config(tmp_path, profile_dir=_profile(tmp_path))
    return CommandExecutor(cfg, clock=lambda: NOW, groups_reader=lambda: None)


def test_inventory_photo_returns_the_saved_photo(executor: CommandExecutor) -> None:
    profile = executor.cfg.dayz.profile_dir
    _write_photo(profile, base=profile / "StorageLogger" / "admin")

    result = executor.handle(_command("inventory_photo", {"steam64": STEAM64}))

    assert result["ok"] is True, result
    assert result["id"] == "c_inv"
    assert set(result["data"]) == {"photo", "source_mod", "taken_at", "can_refresh"}
    data = result["data"]
    assert data["source_mod"] == "storagelogger"
    assert data["taken_at"] == "2026-12-12T18:00:00Z"
    # Sin `status.json` no hay canal: se ve la foto pero no se puede refrescar.
    assert data["can_refresh"] is False
    assert inventory.validate_snapshot(data["photo"]) == 14
    assert data["photo"]["hands"]["type"] == "AKM"


def test_inventory_photo_is_null_without_a_saved_photo(executor: CommandExecutor) -> None:
    result = executor.handle(_command("inventory_photo", {"steam64": STEAM64}))

    assert result["ok"] is True, result
    assert result["data"] == {
        "photo": None,
        "source_mod": None,
        "taken_at": None,
        "can_refresh": False,
    }


def test_inventory_photo_reports_can_refresh_from_the_channel(executor: CommandExecutor) -> None:
    profile = executor.cfg.dayz.profile_dir
    base = profile / "StorageLogger" / "admin"
    base.mkdir(parents=True)
    (base / "status.json").write_text(
        json.dumps(
            {
                "m_Version": 2,
                "m_PollSeconds": 5,
                "m_Actions": list(adminqueue.V2_ACTIONS),
            }
        ),
        encoding="utf-8",
    )

    result = executor.handle(_command("inventory_photo", {"steam64": STEAM64}))

    assert result["data"]["can_refresh"] is True
    assert result["data"]["photo"] is None


@pytest.mark.parametrize(
    "steam64",
    ["123", f"../{STEAM64}", "76561190000000", "", {"steam64": STEAM64}, None],
)
def test_inventory_commands_reject_a_bad_steam64(
    executor: CommandExecutor, steam64: Any
) -> None:
    for kind in ("inventory_photo", "inventory_snapshot"):
        result = executor.handle(_command(kind, {"steam64": steam64}))

        assert result["ok"] is False
        assert result["detail"] == "bad_args"
        assert result["data"] == {}


def test_inventory_commands_reject_extra_args(executor: CommandExecutor) -> None:
    result = executor.handle(
        _command("inventory_photo", {"steam64": STEAM64, "path": "/etc/passwd"})
    )

    assert result["ok"] is False
    assert result["detail"] == "bad_args"


def test_inventory_snapshot_without_channel(executor: CommandExecutor) -> None:
    result = executor.handle(_command("inventory_snapshot", {"steam64": STEAM64}))

    assert result["ok"] is False
    assert result["detail"].startswith("no_channel:")
    assert "no hay canal de inventario" in result["detail"]


def test_inventory_snapshot_returns_the_photo_from_the_mod(executor: CommandExecutor) -> None:
    profile = executor.cfg.dayz.profile_dir
    with FakeMod(
        profile,
        players={STEAM64: {"state": "online", "inventory": realistic_inventory(STEAM64)}},
    ) as mod:
        mod.start()
        result = executor.handle(_command("inventory_snapshot", {"steam64": STEAM64}))

    assert result["ok"] is True, result
    data = result["data"]
    assert data["source_mod"] == "simplegroup"
    assert data["pending"] is False
    assert adminqueue.valid_id(data["order_id"])
    assert data["photo"]["player"]["steam64"] == STEAM64
    assert mod.executed[0]["m_Action"] == adminqueue.SNAPSHOT_ACTION
    # El `outbox` del mod quedó consumido por el agente.
    assert list((adminqueue.outbox_dir(profile)).glob("*.json")) == []


def test_inventory_results_are_not_persisted_and_are_deduplicated(executor: CommandExecutor) -> None:
    """Una foto de 256 KB no engorda `agent_command_results`; el dedup sigue en RAM."""
    profile = executor.cfg.dayz.profile_dir
    _write_photo(profile, base=profile / "SimpleGroup" / "admin")
    command = _command("inventory_photo", {"steam64": STEAM64})

    first = executor.handle(command)
    assert first["ok"] is True, first
    _write_photo(profile, base=profile / "SimpleGroup" / "admin", data=realistic_inventory(STEAM64, name="Otro"))
    second = executor.handle(command)

    assert second == first
    assert second["data"]["photo"]["player"]["name"] == "Dev"
    conn = sqlite3.connect(str(executor.cfg.db_path))
    try:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'agent_command_results'"
        ).fetchone()
        rows = (
            conn.execute("SELECT COUNT(*) FROM agent_command_results").fetchone()[0]
            if table
            else 0
        )
    finally:
        conn.close()
    assert rows == 0
    assert agent_commands.INVENTORY_KINDS == frozenset({"inventory_photo", "inventory_snapshot"})
    assert "inventory_photo" in agent_commands.ALLOWED_KINDS
    assert "inventory_snapshot" in agent_commands.ALLOWED_KINDS
    # La foto va sin la anotación interna del lector.
    assert "_count" not in first["data"]["photo"]
    assert inventorysource.MAX_PHOTO_BYTES == 262144
