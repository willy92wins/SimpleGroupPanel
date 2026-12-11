"""Latido de StorageLogger (BRIEF H7 §1): frescura, `stopping`, -1 y tolerancia."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sgpanel.sources import heartbeat

NOW = datetime(2026, 12, 11, 12, 0, 10, tzinfo=timezone.utc)


def _write(profile: Path, doc: dict | str | bytes) -> Path:
    path = profile / "StorageLogger" / "status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(doc, (dict, list)):
        path.write_text(json.dumps(doc), encoding="utf-8")
    elif isinstance(doc, str):
        path.write_text(doc, encoding="utf-8")
    else:
        path.write_bytes(doc)
    return path


def _beat(**overrides) -> dict:
    doc = {
        "schema": 1,
        "state": "running",
        "seq": 42,
        "ts_utc": "2026-12-11T12:00:05Z",
        "uptime_s": 420,
        "fps_avg": 58.3,
        "fps_min": 41.0,
        "players": 3,
        "identities": 3,
        "world": "chernarusplus",
        "interval_s": 10,
    }
    doc.update(overrides)
    return doc


def test_missing_file_is_unknown_and_never_raises(tmp_path: Path):
    state = heartbeat.read_heartbeat(tmp_path, now=NOW)
    assert state.status == "unknown"
    assert "no existe" in state.error
    assert state.to_json()["status"] == "unknown"


def test_no_profile_dir_is_unknown():
    state = heartbeat.read_heartbeat(None, now=NOW)
    assert state.status == "unknown"
    assert "profile_dir" in state.error


def test_fresh_running_is_online_with_all_fields(tmp_path: Path):
    _write(tmp_path, _beat())

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.status == "online" and state.online
    assert state.state == "running"
    assert state.seq == 42
    assert state.age_s == 5.0
    assert state.uptime_s == 420
    assert state.fps_avg == 58.3
    assert state.fps_min == 41.0
    assert state.players == 3
    assert state.world == "chernarusplus"
    assert state.interval_s == 10
    assert state.error == ""


def test_players_comes_from_identities_not_from_the_stopping_quirk(tmp_path: Path):
    # La spec F2: en `stopping` el mod deja players=1 incluso sin clientes.
    _write(tmp_path, _beat(state="running", players=1, identities=0))

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.players == 0
    assert state.identities == 0


def test_old_running_is_stale(tmp_path: Path):
    old = (NOW - timedelta(seconds=31)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write(tmp_path, _beat(ts_utc=old))

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.status == "stale"
    assert state.age_s == 31.0


def test_stopping_is_stopped_even_if_fresh(tmp_path: Path):
    _write(tmp_path, _beat(state="stopping"))

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.status == "stopped"
    assert state.state == "stopping"


def test_fps_minus_one_is_none(tmp_path: Path):
    _write(tmp_path, _beat(fps_avg=-1, fps_min=-1))

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.fps_avg is None
    assert state.fps_min is None


def test_ts_utc_missing_falls_back_to_the_file_mtime(tmp_path: Path):
    path = _write(tmp_path, _beat(ts_utc=""))
    stamp = (NOW - timedelta(seconds=4)).timestamp()
    os.utime(path, (stamp, stamp))

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.status == "online"
    assert state.age_s is not None and 3.0 <= state.age_s <= 5.0


def test_broken_json_is_unknown_and_retries_next_poll(tmp_path: Path):
    path = _write(tmp_path, '{"schema":1,"state":"runn')

    first = heartbeat.read_heartbeat(tmp_path, now=NOW)
    assert first.status == "unknown"
    assert "ilegible" in first.error

    path.write_text(json.dumps(_beat()), encoding="utf-8")
    second = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert second.status == "online"
    assert second.seq == 42


def test_broken_json_after_a_good_read_keeps_the_previous_reading(tmp_path: Path):
    path = _write(tmp_path, _beat())
    good = heartbeat.read_heartbeat(tmp_path, now=NOW)
    assert good.status == "online"

    path.write_text('{"schema":1,"state":', encoding="utf-8")
    degraded = heartbeat.read_heartbeat(tmp_path, now=NOW + timedelta(seconds=1))

    assert degraded.status == "online"
    assert degraded.seq == 42
    assert degraded.error and "ilegible" in degraded.error


def test_unsupported_schema_is_unknown(tmp_path: Path):
    _write(tmp_path, _beat(schema=2))

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.status == "unknown"
    assert "schema" in state.error


def test_stopping_hides_fps_because_it_includes_the_shutdown(tmp_path: Path):
    # StorageLogger: en la escritura `stopping` el FPS incluye el cierre y no es representativo.
    _write(tmp_path, _beat(state="stopping", fps_avg=12.5, fps_min=0))

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.status == "stopped"
    assert state.fps_avg is None
    assert state.fps_min is None


def test_boot_gap_is_not_a_crash(tmp_path: Path):
    # StorageLogger (run 316b3341): al arrancar, el 2.º latido llegó 27 s después del 1.º con intervalo 10.
    # Durante el arranque se da margen hasta BOOT_GRACE_S antes de hablar de caída.
    _write(tmp_path, _beat(seq=1, uptime_s=5, ts_utc="2026-12-11T11:59:35Z"))  # 35 s de edad

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.status == "online"


def test_boot_grace_has_an_end(tmp_path: Path):
    _write(tmp_path, _beat(seq=1, uptime_s=5, ts_utc="2026-12-11T11:58:00Z"))  # 130 s de edad

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.status == "stale"


def test_no_grace_once_the_server_is_up(tmp_path: Path):
    _write(tmp_path, _beat(seq=42, uptime_s=420, ts_utc="2026-12-11T11:59:35Z"))  # 35 s de edad

    state = heartbeat.read_heartbeat(tmp_path, now=NOW)

    assert state.status == "stale"
