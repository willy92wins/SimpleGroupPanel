"""sources/playersdb.py: lectura ro, backups y reset sobre copias (SPEC 4.3/5.3)."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from sgpanel.sources import playersdb

from .conftest import FIXTURES, PLAYER_UID


def _make_db(path: Path, alive: int = 1) -> Path:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE Players (Id INTEGER PRIMARY KEY, Alive INTEGER NOT NULL, UID CHAR(64) UNIQUE NOT NULL, Data BLOB NULL)")
    conn.execute("INSERT INTO Players (Id, Alive, UID, Data) VALUES (1, ?, ?, ?)", (alive, PLAYER_UID, b"blob"))
    conn.commit()
    conn.close()
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_list_fixture_readonly(players_db_copy: Path):
    before = _digest(players_db_copy)
    rows = playersdb.list_players(players_db_copy)
    assert rows[PLAYER_UID].alive == 0 and rows[PLAYER_UID].data_bytes == 0
    assert _digest(players_db_copy) == before  # la lectura nunca escribe


def test_list_missing_and_none():
    with pytest.raises(playersdb.PlayerDbError):
        playersdb.list_players(FIXTURES / "no-existe.db")
    with pytest.raises(playersdb.PlayerDbError):
        playersdb.list_players(None)


def test_backup_rotation(tmp_path: Path):
    db = _make_db(tmp_path / "players.db")
    backups = tmp_path / "backups"
    for _ in range(3):
        playersdb.backup_players_db(db, backups, keep=2)
    assert len(list(backups.glob("players-*.db"))) == 2


def test_reset_delete_removes_row(tmp_path: Path):
    db = _make_db(tmp_path / "players.db")
    assert playersdb.reset_uid(db, PLAYER_UID, "delete") == 1
    assert playersdb.list_players(db) == {}


def test_reset_alive0_keeps_row_and_blob(tmp_path: Path):
    db = _make_db(tmp_path / "players.db")
    assert playersdb.reset_uid(db, PLAYER_UID, "alive0") == 1
    row = playersdb.list_players(db)[PLAYER_UID]
    assert row.alive == 0 and row.data_bytes == 4  # el blob nunca se toca


def test_reset_update_is_alive0_alias(tmp_path: Path):
    db = _make_db(tmp_path / "players.db")
    assert playersdb.reset_uid(db, PLAYER_UID, "update") == 1
    assert playersdb.list_players(db)[PLAYER_UID].alive == 0


def test_reset_invalid_mode(tmp_path: Path):
    db = _make_db(tmp_path / "players.db")
    with pytest.raises(ValueError):
        playersdb.reset_uid(db, PLAYER_UID, "pending")
