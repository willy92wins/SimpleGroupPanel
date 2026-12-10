"""identitymap.py: mapa UID -> Steam64 persistido (SPEC-V3 §9 y §13).

Sin red y sin reloj real: `now` se inyecta y la BD es un fichero temporal.
Los Steam64 son sintéticos (7656119000000000x), como en el resto del repo.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from sgpanel import identity, identitymap

STEAM64 = "76561190000000001"
STEAM64_B = "76561190000000002"
NOW = 1_797_000_000.0  # 2026-12-10, fijo


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "panel.db"


def _rows(db: Path) -> list[tuple[str, str, str, float]]:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute("SELECT uid, steam64, source, seen_at FROM uid_map ORDER BY uid").fetchall()
    finally:
        conn.close()


def test_roundtrip_uid_and_back(db: Path) -> None:
    uid = identitymap.remember(db, STEAM64, "group", NOW)
    assert uid == identity.steam64_to_uid(STEAM64)
    assert identity.is_uid(uid)
    assert identitymap.steam64_for(db, uid) == STEAM64


def test_two_players_two_uids(db: Path) -> None:
    uid_a = identitymap.remember(db, STEAM64, "group", NOW)
    uid_b = identitymap.remember(db, STEAM64_B, "event", NOW + 60)
    assert uid_a != uid_b
    assert identitymap.steam64_for(db, uid_a) == STEAM64
    assert identitymap.steam64_for(db, uid_b) == STEAM64_B
    assert len(_rows(db)) == 2


def test_uid_map_table_matches_spec(db: Path) -> None:
    identitymap.init(db)
    conn = sqlite3.connect(str(db))
    try:
        columns = conn.execute("PRAGMA table_info(uid_map)").fetchall()
    finally:
        conn.close()
    # (cid, name, type, notnull, default, pk) — §9, EXACT.
    shape = [(row[1], row[2], row[3], row[5]) for row in columns]
    assert shape == [
        ("uid", "TEXT", 0, 1),
        ("steam64", "TEXT", 1, 0),
        ("source", "TEXT", 1, 0),
        ("seen_at", "REAL", 1, 0),
    ]


def test_init_is_idempotent_and_keeps_rows(db: Path) -> None:
    uid = identitymap.remember(db, STEAM64, "user", NOW)
    identitymap.init(db)
    identitymap.init(db)
    assert identitymap.steam64_for(db, uid) == STEAM64
    assert len(_rows(db)) == 1


def test_remember_upserts_seen_at_and_source(db: Path) -> None:
    uid = identitymap.remember(db, STEAM64, "group", NOW)
    same = identitymap.remember(db, STEAM64, "event", NOW + 3600)
    assert same == uid
    rows = _rows(db)
    assert rows == [(uid, STEAM64, "event", NOW + 3600)]
    assert identitymap.steam64_for(db, uid) == STEAM64


@pytest.mark.parametrize("source", identitymap.SOURCES)
def test_documented_sources_accepted(db: Path, source: str) -> None:
    uid = identitymap.remember(db, STEAM64, source, NOW)
    assert _rows(db) == [(uid, STEAM64, source, NOW)]


def test_unknown_uid_returns_none(db: Path) -> None:
    identitymap.remember(db, STEAM64, "group", NOW)
    other = identity.steam64_to_uid(STEAM64_B)
    assert identitymap.steam64_for(db, other) is None
    assert identitymap.steam64_for(db, "") is None
    assert identitymap.steam64_for(db, "no-es-un-uid") is None


@pytest.mark.parametrize(
    "bad",
    ["", "abc", "0", "-1", "7656119000000000 1", "1.5", str(2**64), True, None],
)
def test_invalid_steam64_rejected(db: Path, bad: Any) -> None:
    with pytest.raises(ValueError):
        identitymap.remember(db, bad, "group", NOW)


def test_invalid_steam64_writes_nothing(db: Path) -> None:
    identitymap.init(db)
    for bad in ("", "abc", "0"):
        with pytest.raises(ValueError):
            identitymap.remember(db, bad, "group", NOW)
    assert _rows(db) == []
    # La tabla sigue utilizable después de los rechazos.
    uid = identitymap.remember(db, STEAM64, "group", NOW)
    assert identitymap.steam64_for(db, uid) == STEAM64


@pytest.mark.parametrize("source", ["", "   ", None])
def test_empty_source_rejected(db: Path, source: Any) -> None:
    with pytest.raises(ValueError):
        identitymap.remember(db, STEAM64, source, NOW)
    identitymap.init(db)
    assert _rows(db) == []


def test_steam64_stored_canonical(db: Path) -> None:
    # Guarda el decimal canónico que normaliza identity.normalize_steam64
    # (sgpanel/identity.py:20): sin espacios y sin ceros a la izquierda.
    uid = identitymap.remember(db, f" {STEAM64} ", "snapshot", NOW)
    assert _rows(db) == [(uid, STEAM64, "snapshot", NOW)]
    zero_padded = identitymap.remember(db, f"0{STEAM64_B}", "snapshot", NOW)
    assert identitymap.steam64_for(db, zero_padded) == STEAM64_B


def test_strong_reference_to_identity_formula(db: Path) -> None:
    # El UID guardado es exactamente el que calcula identity.steam64_to_uid
    # (el par verificado está en tests/test_identity.py).
    uid = identitymap.remember(db, STEAM64_B, "user", NOW)
    assert uid == "aCmkbGGjbvoEOXGJd7ayb9tbbk1JaGudM2p8oG7rLwg="
    assert identitymap.steam64_for(db, uid) == STEAM64_B
