"""Lector de `players.json` e `identities.json` de StorageLogger (BRIEF §2).

Contrato del mod: lectura a medias (reintento y lectura anterior), frescura de
3 × `interval_s`, esquema 1 y nombres con comillas tal cual los elige el jugador.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sgpanel.sources import slplayers

from .conftest import FIXTURES

NOW = datetime(2026, 12, 12, 10, 0, 30, tzinfo=timezone.utc)
SL_FIXTURES = FIXTURES / "sl"


def _folder(tmp_path: Path) -> Path:
    return tmp_path / "StorageLogger"


def _write(folder: Path, name: str, doc: dict | str | bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if isinstance(doc, dict):
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    elif isinstance(doc, str):
        path.write_text(doc, encoding="utf-8")
    else:
        path.write_bytes(doc)
    return path


def _players_doc(**overrides) -> dict:
    doc = json.loads((SL_FIXTURES / "players.json").read_text(encoding="utf-8"))
    doc["ts_utc"] = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    doc.update(overrides)
    return doc


def _identities_doc(**overrides) -> dict:
    doc = json.loads((SL_FIXTURES / "identities.json").read_text(encoding="utf-8"))
    doc["ts_utc"] = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    doc.update(overrides)
    return doc


def _read(tmp_path: Path, *, interval_s: int = 10, now: datetime | None = None):
    return slplayers.read_slplayers(
        tmp_path, interval_s=interval_s, now=now or NOW, retry_delay=0.0, sleep=lambda _s: None
    )


def test_missing_files_is_missing_and_never_raises(tmp_path: Path) -> None:
    state = _read(tmp_path)

    assert state.status == "missing"
    assert state.players == [] and state.identities == []
    assert state.to_health() == {
        "status": "missing",
        "players": 0,
        "identities": 0,
    }
    assert "players.json" in state.error


def test_fresh_players_and_identities(tmp_path: Path) -> None:
    _write(_folder(tmp_path), "players.json", _players_doc())
    _write(_folder(tmp_path), "identities.json", _identities_doc())

    state = _read(tmp_path)

    assert state.status == "ok" and state.ok is True
    assert [player.steam64 for player in state.players] == [
        "76561190000000001",
        "76561190000000002",
    ]
    assert state.players[0].uid == "WZp_byq7TJ985mzZG0hKuPk86Hve32JiIAxUJDAAmQE="
    assert state.players[0].alive is True
    assert state.players[0].pos == (7500.1, 250.2, 8100.3)
    assert state.players[0].position_xz == (7500.1, 8100.3)
    assert state.players[1].pos is None
    assert state.to_health()["players"] == 2
    assert state.to_health()["identities"] == 3
    assert state.steam_by_uid()["uid-brujo"] == "76561190000000002"
    assert state.name_by_uid()["uid-veterano"] == "Veterano"
    assert state.uid_by_steam()["76561190000000004"] == "uid-veterano"
    assert state.connected_steam64() == {"76561190000000001", "76561190000000002"}


def test_name_with_quotes_survives_the_round_trip(tmp_path: Path) -> None:
    _write(_folder(tmp_path), "players.json", _players_doc())
    _write(_folder(tmp_path), "identities.json", _identities_doc())

    state = _read(tmp_path)

    assert state.players[1].name == 'Contrabandista "El Rápido"'
    assert state.name_by_uid()["uid-brujo"] == 'Contrabandista "El Rápido"'


def test_stale_players_are_ignored_but_identities_stay(tmp_path: Path) -> None:
    old = (NOW - timedelta(seconds=31)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write(_folder(tmp_path), "players.json", _players_doc(ts_utc=old))
    _write(_folder(tmp_path), "identities.json", _identities_doc())

    state = _read(tmp_path)

    assert state.status == "stale"
    assert state.ok is False
    assert state.age_s is not None and state.age_s >= 31
    # Las identidades son históricas: no caducan con `players.json`.
    assert len(state.identities) == 3


def test_partial_read_retries_once_then_talks_to_a_complete_file(tmp_path: Path) -> None:
    folder = _folder(tmp_path)
    folder.mkdir(parents=True)
    path = folder / "players.json"
    complete = json.dumps(_players_doc()).encode("utf-8")
    path.write_bytes(complete[: len(complete) // 2])
    calls: list[float] = []

    def sleep(seconds: float) -> None:
        calls.append(seconds)
        path.write_bytes(complete)  # el mod termina de escribir en ese segundo

    state = slplayers.read_slplayers(
        tmp_path, interval_s=10, now=NOW, retry_delay=1.0, sleep=sleep
    )

    assert calls == [1.0], "players.json a medias se reintenta una vez tras 1 s"
    assert state.status == "ok"
    assert len(state.players) == 2


def test_partial_read_keeps_the_previous_reading(tmp_path: Path) -> None:
    folder = _folder(tmp_path)
    _write(folder, "players.json", _players_doc())
    _write(folder, "identities.json", _identities_doc())
    assert _read(tmp_path).status == "ok"

    # El mod reescribe y el panel lo pilla por la mitad.
    (folder / "players.json").write_text('{"schema":1,"ts_utc":"2026-12-', encoding="utf-8")
    state = _read(tmp_path)

    assert state.status == "ok", "un JSON a medias no convierte al servidor en «sin datos»"
    assert len(state.players) == 2
    assert "ilegible" in state.error


def test_corrupt_without_previous_is_error(tmp_path: Path) -> None:
    _write(_folder(tmp_path), "players.json", "{esto no es json")
    _write(_folder(tmp_path), "identities.json", _identities_doc())

    state = _read(tmp_path)

    assert state.status == "error"
    assert state.players == []
    # Las identidades se leen aunque `players.json` esté roto.
    assert len(state.identities) == 3


def test_an_old_corrupt_file_is_not_retried_every_poll(tmp_path: Path) -> None:
    """Un JSON roto de hace minutos no se arregla esperando 1 s: no se espera."""
    import os
    import time

    path = _write(_folder(tmp_path), "players.json", "{roto")
    old = time.time() - 600
    os.utime(path, (old, old))
    calls: list[float] = []

    state = slplayers.read_slplayers(
        tmp_path, interval_s=10, now=NOW, retry_delay=1.0, sleep=calls.append
    )

    assert calls == []
    assert state.status == "error"


def test_unsupported_schema_is_an_error(tmp_path: Path) -> None:
    _write(_folder(tmp_path), "players.json", _players_doc(schema=2))

    state = _read(tmp_path)

    assert state.status == "error"
    assert "schema" in state.error


def test_identities_alone_are_usable_without_players_json(tmp_path: Path) -> None:
    _write(_folder(tmp_path), "identities.json", _identities_doc())

    state = _read(tmp_path)

    assert state.status == "missing"
    assert state.players == []
    assert state.steam_by_uid()["uid-veterano"] == "76561190000000004"


def test_entries_without_identifiers_are_skipped(tmp_path: Path) -> None:
    doc = _players_doc(
        players=[
            {"steam64": "", "uid": "", "name": "fantasma"},
            {"steam64": "76561190000000009", "uid": "uid-9", "name": "Nueve", "pos": [1, 2]},
        ]
    )
    _write(_folder(tmp_path), "players.json", doc)

    state = _read(tmp_path)

    assert [player.steam64 for player in state.players] == ["76561190000000009"]
    assert state.players[0].pos is None  # posición incompleta: no se adivina
