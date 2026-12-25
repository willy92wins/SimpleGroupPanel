"""V2c: ingesta del registro de eventos y bandeja de incidencias (`docs/SPEC-V2.md` §3-§4).

Puerta 2 de §6: el fixture `tests/fixtures/events/all-types.jsonl` (todos los
tipos) produce las incidencias esperadas y una línea corrupta se salta sin
parar la ingesta.

Los tests copian el fixture a `<profile>/events/events-<AAAAMMDD>.jsonl` (el
nombre que globa el tailer): el fixture del repo no se llama así para que la
limpieza de 30 días nunca pueda borrarlo de `tests/fixtures`.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sgpanel import audit, incidents
from sgpanel.app import create_app
from sgpanel.config import Config
from sgpanel.rcon import RconPlayer
from sgpanel.sources import events as events_source
from sgpanel.sources.groups import adler32_digest

from .conftest import (
    FIXTURES,
    STEAM64,
    FakeRconServer,
    api_post,
    logged_client,
    make_config,
)
from .groups_helpers import TEMP

GROUP_ID = "grp_167104_167104_96732_000001"
STEAM2 = "76561190000000002"

# Instante fijo al que se evalúan las reglas: 2026-12-10T12:00:00Z, el mismo día
# UTC que el fixture.
NOW = dt.datetime(2026, 12, 10, 12, 0, 0, tzinfo=dt.timezone.utc).timestamp()
DAY = "20261210"

ALL_TYPES = (FIXTURES / "events" / "all-types.jsonl").read_text(encoding="utf-8").splitlines()


def _iso(stamp: float) -> str:
    return dt.datetime.fromtimestamp(stamp, dt.timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def _guid(steam64: str) -> str:
    from sgpanel import identity

    return identity.steam64_to_guid(steam64)


# -- escritura de ficheros del mod -------------------------------------------


def write_events(profile: Path, lines: list[str], *, name: str | None = None) -> Path:
    directory = profile / "events"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name or f"events-{DAY}.jsonl")
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for line in lines:
            handle.write(line + "\n")
    return path


def append_text(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def write_groups(
    profile: Path,
    *,
    flag_expires: int | None = None,
    members: tuple[str, ...] = (STEAM64,),
    mtime: float | None = None,
    name: str = "groups.json",
    group_name: str = "Nexo",
) -> Path:
    """`groups.json` v2 válido (envelope + digest), con `m_FlagExpiresAt` opcional."""
    group: dict[str, object] = {
        "m_GroupID": GROUP_ID,
        "m_GroupName": group_name,
        "m_LeaderUID": STEAM64,
        "m_Members": [
            {"m_PlayerUID": uid, "m_PlayerName": "Dev" if uid == STEAM64 else "Otro", "m_JoinTimestamp": 167104}
            for uid in members
        ],
        "m_Tier": 3,
        "m_DeployedCount": 0,
        "m_GardenPlotCount": 0,
        "m_FlagPosition": [12913.67, 5.23, 9299.70],
    }
    if flag_expires is not None:
        group["m_FlagExpiresAt"] = flag_expires
    payload = json.dumps({"m_Version": 1, "m_Groups": [group]}, separators=(",", ":"))
    raw = payload.encode("utf-8")
    envelope = {
        "m_Version": 2,
        "m_ExpectedGroups": 1,
        "m_Digest": adler32_digest(raw),
        "m_PayloadBytes": len(raw),
        "m_PayloadParts": [payload],
    }
    path = profile / name
    path.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def copy_fixture(profile: Path, *, name: str = f"events-{DAY}.jsonl") -> Path:
    return write_events(profile, ALL_TYPES, name=name)


def make_engine(
    cfg: Config,
    *,
    players: list[RconPlayer] | None = None,
    rcon_error: str = "",
    now: float = NOW,
) -> incidents.Engine:
    tailer = events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path)
    return incidents.Engine(
        cfg,
        events=tailer,
        rcon=lambda: (players or [], rcon_error),
        clock=lambda: now,
    )


def _event(**fields: object) -> str:
    base = {"v": 1, "t": _iso(NOW - 600), "type": "build_blocked", "uid": STEAM64, "group": GROUP_ID}
    base.update(fields)
    return json.dumps(base, ensure_ascii=False)


def _incidents(cfg: Config, rule: str | None = None) -> list[dict]:
    return audit.active_incidents(cfg.db_path, rule)


def _wait(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


# -- ingesta -----------------------------------------------------------------


def test_fixture_all_types_yields_expected_incidents(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy, mtime=NOW - 4 * 3600)  # 08:00Z: sin guardado tras el evento
    copy_fixture(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)

    summary = engine.evaluate(NOW)
    assert summary["ingest"]["status"] == "ok"
    assert summary["opened"] == 3
    assert audit.event_stats(cfg.db_path)["count"] == len(ALL_TYPES)

    by_rule = {item["rule"]: item for item in _incidents(cfg)}
    assert set(by_rule) == {"mod_read_only", "save_failed", "build_blocked_daily"}

    read_only = by_rule["mod_read_only"]
    assert read_only["severity"] == "critical"
    assert read_only["entity_kind"] == "mod"
    assert incidents.incident_json(read_only)["entity"] == {"kind": "mod", "id": "mod"}
    assert read_only["evidence"]["event"]["payload"]["type"] == "read_only"

    save = by_rule["save_failed"]
    assert save["severity"] == "critical"
    assert save["evidence"]["count"] == 2
    assert save["evidence"]["last_iso"] == "2026-12-10T09:06:00+00:00"

    build = by_rule["build_blocked_daily"]
    assert build["severity"] == "warning"
    assert build["evidence"]["steam64"] == STEAM64
    assert build["evidence"]["total"] == 22
    assert build["evidence"]["date"] == "2026-12-10"

    # 76561190000000002 solo suma 3, por debajo del umbral por defecto (20).
    assert len(_incidents(cfg, "build_blocked_daily")) == 1
    # Ningún grupo trae m_FlagExpiresAt: la regla está no disponible y lo dice.
    flag_rule = next(item for item in engine.rules() if item["rule"] == "flag_expiring")
    assert flag_rule["available"] is False
    assert "m_FlagExpiresAt" in flag_rule["reason"]


def test_unknown_event_type_is_stored_without_incident(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    write_events(
        profile_copy,
        [_event(type="member_added", uid=STEAM2, by="system")],
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    make_engine(cfg).evaluate(NOW)
    assert audit.event_stats(cfg.db_path)["count"] == 1
    assert _incidents(cfg) == []


def test_corrupt_line_is_skipped_counted_and_ingest_continues(
    tmp_path: Path, profile_copy: Path
):
    write_groups(profile_copy)
    good = _event(count=1)
    write_events(
        profile_copy,
        [
            good,
            "{esto no es json",
            '{"v": 2, "t": "2026-12-10T10:00:00Z", "type": "build_blocked"}',
            _event(type="save_failed", detail="x"),
        ],
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    summary = engine.evaluate(NOW)

    assert summary["ingest"]["skipped"] == 2
    assert summary["ingest"]["status"] == "ok"
    assert audit.event_stats(cfg.db_path)["count"] == 2
    assert len(_incidents(cfg, "save_failed")) == 1
    # El contador de saltadas se conserva en kv (sobrevive a un reinicio).
    assert audit.get_state(cfg.db_path, events_source.SKIPPED_KEY) == "2"


def test_invalid_fields_are_skipped(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    write_events(
        profile_copy,
        [
            '{"t": "2026-12-10T10:00:00Z", "type": "build_blocked"}',  # sin v
            '{"v": 1, "type": "build_blocked"}',  # sin t
            '{"v": 1, "t": "2026-12-10T10:00:00Z", "type": 7}',  # type no textual
            '{"v": 1, "t": "ayer", "type": "build_blocked"}',  # t no ISO
            '{"v": 1, "t": "2026-12-10T10:00:00Z", "type": "x", "uid": 5}',  # uid no textual
            '["no", "es", "objeto"]',
            _event(count=1),
        ],
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    summary = make_engine(cfg).evaluate(NOW)
    assert summary["ingest"]["skipped"] == 6
    assert audit.event_stats(cfg.db_path)["count"] == 1


def test_half_written_line_waits_for_the_newline(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    first = _event(count=1)
    path = write_events(profile_copy, [first])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    tailer = events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path)

    second = _event(count=2)
    append_text(path, second[:20])
    tailer.poll(NOW)
    assert audit.event_stats(cfg.db_path)["count"] == 1

    append_text(path, second[20:] + "\n")
    tailer.poll(NOW)
    assert audit.event_stats(cfg.db_path)["count"] == 2
    assert tailer.skipped == 0


def test_truncated_file_is_reread_from_zero(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    path = write_events(profile_copy, [_event(count=1), _event(count=2)])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    tailer = events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path)
    tailer.poll(NOW)
    assert audit.event_stats(cfg.db_path)["count"] == 2

    path.write_text(_event(count=9) + "\n", encoding="utf-8", newline="\n")
    state = tailer.poll(NOW)
    assert audit.event_stats(cfg.db_path)["count"] == 1  # filas viejas del fichero, fuera
    assert state.files[0]["offset"] == path.stat().st_size


def test_missing_events_dir_is_not_an_error(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    assert not (profile_copy / "events").exists()
    state = events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path).poll(NOW)
    assert state.status == "missing"
    assert state.error == ""
    assert state.files == []


def test_cleanup_removes_files_older_than_30_days_and_their_offsets(
    tmp_path: Path, profile_copy: Path
):
    write_groups(profile_copy)
    old = write_events(profile_copy, [_event(count=1)], name="events-20261001.jsonl")
    recent = write_events(profile_copy, [_event(count=2)], name="events-20261201.jsonl")
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    tailer = events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path)
    early = dt.datetime(2026, 10, 20, tzinfo=dt.timezone.utc).timestamp()
    tailer.poll(early)  # todavía dentro de los 30 días: se ingesta y se guarda el offset
    assert old.exists() and recent.exists()
    assert audit.get_state(cfg.db_path, f"events_offset:{old.name}") != ""

    removed = tailer.cleanup(today=dt.date(2026, 12, 10))
    assert removed == [old.name]
    assert not old.exists()
    assert recent.exists()
    assert audit.get_state(cfg.db_path, f"events_offset:{old.name}") == "0"
    # Las filas de `events` son historial: no se borran.
    assert audit.event_stats(cfg.db_path)["count"] == 2


def test_offsets_survive_a_new_tailer(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    copy_fixture(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path).poll(NOW)
    assert audit.event_stats(cfg.db_path)["count"] == len(ALL_TYPES)

    fresh = events_source.EventsTailer(cfg.dayz.profile_dir, cfg.db_path)
    state = fresh.poll(NOW)
    assert audit.event_stats(cfg.db_path)["count"] == len(ALL_TYPES)  # sin duplicados
    assert state.files[0]["offset"] > 0


def test_nested_simplegroup_layout_is_followed(tmp_path: Path, profile_copy: Path):
    """Layout real del mod: `<perfil>/SimpleGroup/{groups.json,events/}`."""
    nested = profile_copy / "SimpleGroup"
    (nested / "events").mkdir(parents=True)
    write_groups(nested, mtime=NOW - 4 * 3600)
    (nested / "events" / f"events-{DAY}.jsonl").write_text(
        _event(type="save_failed", detail="sin espacio") + "\n", encoding="utf-8", newline="\n"
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    summary = engine.evaluate(NOW)
    assert summary["ingest"]["files"][0]["file"] == f"events-{DAY}.jsonl"
    assert summary["ingest"]["dir"].endswith(str(Path("SimpleGroup") / "events"))
    assert len(_incidents(cfg, "save_failed")) == 1


# -- reglas ------------------------------------------------------------------


@pytest.mark.parametrize("count, expected", [(19, 0), (20, 1)], ids=["debajo", "umbral"])
def test_build_blocked_threshold(tmp_path: Path, profile_copy: Path, count: int, expected: int):
    write_groups(profile_copy)
    write_events(profile_copy, [_event(type="build_blocked", count=count)])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    make_engine(cfg).evaluate(NOW)
    found = _incidents(cfg, "build_blocked_daily")
    assert len(found) == expected
    if expected:
        assert found[0]["evidence"]["total"] == count
        assert found[0]["evidence"]["threshold"] == 20


def test_build_blocked_is_one_incident_per_player_and_day(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    write_events(
        profile_copy,
        [
            _event(count=15),
            _event(count=10, t=_iso(NOW - 300)),
            _event(count=30, t=_iso(NOW - 2 * 86400)),  # otro día: no suma hoy
        ],
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    engine.evaluate(NOW)
    first = _incidents(cfg, "build_blocked_daily")
    assert len(first) == 1
    assert first[0]["evidence"]["total"] == 25

    engine.evaluate(NOW + 30)
    again = _incidents(cfg, "build_blocked_daily")
    assert len(again) == 1
    assert again[0]["id"] == first[0]["id"]


def test_dedup_still_holds_when_the_incident_is_seen(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    write_events(profile_copy, [_event(count=20)])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    engine.evaluate(NOW)
    first = _incidents(cfg, "build_blocked_daily")
    assert len(first) == 1

    audit.mark_incident_seen(cfg.db_path, first[0]["id"])
    engine.evaluate(NOW + 30)
    again = _incidents(cfg, "build_blocked_daily")
    assert len(again) == 1
    assert again[0]["id"] == first[0]["id"]
    assert again[0]["state"] == "seen"


def test_a_closed_build_incident_is_not_reopened(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    write_events(profile_copy, [_event(count=20)])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    engine.evaluate(NOW)
    first = _incidents(cfg, "build_blocked_daily")
    assert len(first) == 1

    audit.close_incident(cfg.db_path, first[0]["id"], by="admin", note="revisado", at=NOW + 10)
    engine.evaluate(NOW + 60)
    assert _incidents(cfg, "build_blocked_daily") == []
    closed = audit.list_incidents(cfg.db_path, state="closed")
    assert [item["id"] for item in closed] == [first[0]["id"]]


def test_save_failed_events_aggregate_in_the_open_incident(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    path = write_events(
        profile_copy, [_event(type="save_failed", detail="SaveGroups fallo")]
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    engine.evaluate(NOW)
    first = _incidents(cfg, "save_failed")
    assert len(first) == 1
    assert first[0]["evidence"]["count"] == 1

    append_text(
        path,
        "\n".join(
            [
                _event(type="save_failed", detail="SaveGroups fallo: acceso denegado", t=_iso(NOW + 10)),
                _event(type="save_failed", detail="SaveGroups fallo: acceso denegado", t=_iso(NOW + 20)),
                "",
            ]
        ),
    )
    engine.evaluate(NOW + 30)
    again = _incidents(cfg, "save_failed")
    assert len(again) == 1
    assert again[0]["id"] == first[0]["id"]
    assert again[0]["evidence"]["count"] == 3
    assert again[0]["evidence"]["last_detail"] == "SaveGroups fallo: acceso denegado"


def test_event_rule_reports_the_event_time_not_the_panel_start(
    tmp_path: Path, profile_copy: Path
):
    """Un evento anterior al arranque del panel: la incidencia dice cuándo fue."""
    write_groups(profile_copy)
    event_at = NOW - 5 * 3600
    write_events(profile_copy, [_event(type="save_failed", detail="x", t=_iso(event_at))])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    make_engine(cfg).evaluate(NOW)

    body = incidents.incident_json(_incidents(cfg, "save_failed")[0])
    assert body["opened_iso"] == incidents.iso(NOW)  # el panel lo abrió ahora
    assert body["updated_iso"] == incidents.iso(NOW)
    assert body["first_event_iso"] == incidents.iso(event_at)
    assert body["last_event_iso"] == incidents.iso(event_at)


def test_late_out_of_order_events_move_the_first_event_time_back(
    tmp_path: Path, profile_copy: Path
):
    write_groups(profile_copy)
    path = write_events(
        profile_copy,
        [
            _event(type="save_failed", detail="x", t=_iso(NOW - 600)),
            _event(type="save_failed", detail="y", t=_iso(NOW + 20)),
        ],
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    engine.evaluate(NOW + 30)
    first = incidents.incident_json(_incidents(cfg, "save_failed")[0])
    assert first["first_event_iso"] == incidents.iso(NOW - 600)
    assert first["last_event_iso"] == incidents.iso(NOW + 20)

    # Dos horas antes, pero ingerido en el sondeo siguiente: no puede dejar el
    # «primera vez» donde estaba.
    append_text(
        path, _event(type="save_failed", detail="z", t=_iso(NOW - 7200)) + "\n"
    )
    engine.evaluate(NOW + 60)
    again = incidents.incident_json(_incidents(cfg, "save_failed")[0])
    assert again["id"] == first["id"]
    assert again["evidence"]["count"] == 3
    assert again["first_event_iso"] == incidents.iso(NOW - 7200)
    assert again["last_event_iso"] == incidents.iso(NOW + 20)
    assert again["evidence"]["first_iso"] == incidents.iso(NOW - 7200)


def test_build_blocked_keeps_the_first_and_last_event_time(
    tmp_path: Path, profile_copy: Path
):
    write_groups(profile_copy)
    path = write_events(
        profile_copy,
        [
            _event(count=12, t=_iso(NOW - 7200)),
            _event(count=10, t=_iso(NOW - 600)),
        ],
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    engine.evaluate(NOW)
    first = incidents.incident_json(_incidents(cfg, "build_blocked_daily")[0])
    assert first["first_event_iso"] == incidents.iso(NOW - 7200)
    assert first["last_event_iso"] == incidents.iso(NOW - 600)

    append_text(path, _event(count=5, t=_iso(NOW - 10800)) + "\n")
    engine.evaluate(NOW + 60)
    again = incidents.incident_json(_incidents(cfg, "build_blocked_daily")[0])
    assert again["id"] == first["id"]
    assert again["evidence"]["total"] == 27
    assert again["first_event_iso"] == incidents.iso(NOW - 10800)
    assert again["last_event_iso"] == incidents.iso(NOW - 600)


def test_state_rule_tracks_first_and_last_detection(tmp_path: Path, profile_copy: Path):
    (profile_copy / "groups.json").write_text("{no es json", encoding="utf-8")
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    engine.evaluate(NOW)
    first = incidents.incident_json(_incidents(cfg, "mod_read_only")[0])
    assert first["first_event_iso"] == incidents.iso(NOW)
    assert first["last_event_iso"] == incidents.iso(NOW)

    engine.evaluate(NOW + 90)
    again = incidents.incident_json(_incidents(cfg, "mod_read_only")[0])
    assert again["id"] == first["id"]
    assert again["first_event_iso"] == incidents.iso(NOW)  # la primera, no se mueve
    assert again["last_event_iso"] == incidents.iso(NOW + 90)
    assert again["opened_iso"] == incidents.iso(NOW)


def test_flag_expiring_tracks_first_and_last_detection(
    tmp_path: Path, profile_copy: Path
):
    write_groups(profile_copy, flag_expires=int(NOW + 23 * 3600))
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg, players=[])
    engine.evaluate(NOW)
    engine.evaluate(NOW + 120)
    body = incidents.incident_json(_incidents(cfg, "flag_expiring")[0])
    assert body["first_event_iso"] == incidents.iso(NOW)
    assert body["last_event_iso"] == incidents.iso(NOW + 120)


def test_flag_expiring_warns_without_online_members(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy, flag_expires=int(NOW + 23 * 3600))
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg, players=[])
    engine.evaluate(NOW)
    found = _incidents(cfg, "flag_expiring")
    assert len(found) == 1
    assert found[0]["severity"] == "warning"
    assert incidents.incident_json(found[0])["entity"] == {"kind": "group", "id": GROUP_ID}
    assert found[0]["evidence"]["hours_left"] == pytest.approx(23.0)
    flag_rule = next(item for item in engine.rules() if item["rule"] == "flag_expiring")
    assert flag_rule == {
        "rule": "flag_expiring",
        "severity": "warning",
        "available": True,
        "reason": "",
    }


@pytest.mark.parametrize(("name", "shown"), [(TEMP, "Grupo sin nombre"), ("", GROUP_ID)])
def test_flag_expiring_does_not_call_a_group_by_its_placeholder(
    tmp_path: Path, profile_copy: Path, name: str, shown: str
):
    write_groups(profile_copy, flag_expires=int(NOW + 2 * 3600), group_name=name)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    # La dejó abierta una versión anterior: cambia de título en el primer ciclo, sin abrir otra.
    old = audit.create_incident(
        cfg.db_path,
        rule="flag_expiring",
        severity="warning",
        entity_kind="group",
        entity_key=f"group:{GROUP_ID}",
        title=f"La bandera de {TEMP} caduca en 3 h y no hay miembros conectados",
        evidence={"group_name": TEMP},
        at=NOW - 3600,
    )
    make_engine(cfg, players=[]).evaluate(NOW)
    found = _incidents(cfg, "flag_expiring")
    assert [(item["id"], item["title"]) for item in found] == [
        (old, f"La bandera de {shown} caduca en 2 h y no hay miembros conectados")
    ]
    # El dato lleva el nombre guardado: la interfaz traduce a partir de él.
    assert found[0]["evidence"]["group_name"] == name


def test_flag_expiring_is_silent_when_a_member_is_online(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy, flag_expires=int(NOW + 23 * 3600))
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    player = RconPlayer(num=1, ip="127.0.0.1", port=2304, ping=None, guid=_guid(STEAM64), name="Dev")
    make_engine(cfg, players=[player]).evaluate(NOW)
    assert _incidents(cfg, "flag_expiring") == []


def test_flag_rule_is_unavailable_without_m_flag_expires_at(
    tmp_path: Path, profile_copy: Path
):
    write_groups(profile_copy)  # sin m_FlagExpiresAt
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg, players=[])
    engine.evaluate(NOW)
    rule = next(item for item in engine.rules() if item["rule"] == "flag_expiring")
    assert rule["available"] is False
    assert "m_FlagExpiresAt" in rule["reason"]
    assert _incidents(cfg, "flag_expiring") == []


def test_flag_rule_is_not_evaluated_when_rcon_is_down(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy, flag_expires=int(NOW + 2 * 3600))
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg, rcon_error="timeout")
    engine.evaluate(NOW)
    assert _incidents(cfg, "flag_expiring") == []
    rule = next(item for item in engine.rules() if item["rule"] == "flag_expiring")
    assert rule["available"] is True
    assert "RCon caído" in rule["reason"]

    # Una incidencia ya abierta no se cierra si RCon falla (la regla no se evalúa).
    audit.create_incident(
        cfg.db_path,
        rule="flag_expiring",
        severity="warning",
        entity_kind="group",
        entity_key=f"group:{GROUP_ID}",
        title="abierta antes",
        evidence={},
        at=NOW,
    )
    make_engine(cfg, rcon_error="timeout").evaluate(NOW + 60)
    assert len(_incidents(cfg, "flag_expiring")) == 1


def test_mod_read_only_closes_itself_when_groups_are_saved_again(
    tmp_path: Path, profile_copy: Path
):
    path = write_groups(profile_copy, mtime=NOW - 4 * 3600)
    write_events(profile_copy, [_event(type="read_only", t=_iso(NOW - 3600))])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg)
    engine.evaluate(NOW)
    found = _incidents(cfg, "mod_read_only")
    assert len(found) == 1

    os.utime(path, (NOW + 60, NOW + 60))  # el mod guardó los grupos después del evento
    engine.evaluate(NOW + 120)
    assert _incidents(cfg, "mod_read_only") == []
    closed = audit.list_incidents(cfg.db_path, state="closed")
    assert closed[0]["rule"] == "mod_read_only"
    assert closed[0]["closed_by"] == "system"
    assert closed[0]["closed_at"] is not None


def test_the_last_read_only_counts_behind_a_thousand_older_ones(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    audit.init_db(cfg.db_path)
    times = [*(NOW - 100_000 + n for n in range(1000)), NOW - 60]
    conn = audit.connect(cfg.db_path)
    conn.executemany(
        "INSERT INTO events (file, pos, at, t, type, payload) VALUES ('viejo.jsonl', ?, ?, ?, 'read_only', '{}')",
        [(n, at, _iso(at)) for n, at in enumerate(times)],
    )
    conn.commit()
    conn.close()
    write_groups(profile_copy, mtime=NOW - 50_000)  # se guardó después de los viejos, no del último
    make_engine(cfg).evaluate(NOW)
    assert len(_incidents(cfg, "mod_read_only")) == 1


def test_flag_expiring_closes_itself_when_the_condition_disappears(
    tmp_path: Path, profile_copy: Path
):
    write_groups(profile_copy, flag_expires=int(NOW + 2 * 3600))
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    engine = make_engine(cfg, players=[])
    engine.evaluate(NOW)
    assert len(_incidents(cfg, "flag_expiring")) == 1

    write_groups(profile_copy, flag_expires=int(NOW + 48 * 3600))  # refrescada
    engine.evaluate(NOW + 60)
    assert _incidents(cfg, "flag_expiring") == []
    closed = audit.list_incidents(cfg.db_path, state="closed")
    assert closed[0]["closed_by"] == "system"


def test_corrupt_groups_open_a_critical_incident_without_events(
    tmp_path: Path, profile_copy: Path
):
    (profile_copy / "groups.json").write_text("{no es json", encoding="utf-8")
    (profile_copy / "groups.json.corrupt").write_text("marker", encoding="utf-8")
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    make_engine(cfg).evaluate(NOW)
    found = _incidents(cfg, "mod_read_only")
    assert len(found) == 1
    assert found[0]["severity"] == "critical"
    assert found[0]["evidence"]["health"]["corrupt_marker"] is True
    assert "salud V1" in found[0]["title"]


# -- migración de la tabla de incidencias -----------------------------------


def test_incidents_migration_adds_the_event_time_columns(tmp_path: Path):
    db = tmp_path / "panel.db"
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(
            "CREATE TABLE incidents ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT, rule TEXT NOT NULL,"
            " severity TEXT NOT NULL, entity_kind TEXT NOT NULL DEFAULT '',"
            " entity_key TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',"
            " evidence TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'open',"
            " opened_at REAL NOT NULL, updated_at REAL NOT NULL, closed_at REAL,"
            " closed_by TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '');"
            f"INSERT INTO incidents (rule, severity, entity_kind, entity_key, opened_at, updated_at)"
            f" VALUES ('legacy', 'critical', 'mod', 'mod:mod', {NOW}, {NOW});"
        )
        conn.commit()
    finally:
        conn.close()

    audit.init_db(db)  # migra: añade first_event_at/last_event_at
    legacy = audit.get_incident(db, 1)
    assert legacy is not None
    assert legacy["first_event_at"] is None and legacy["last_event_at"] is None
    assert incidents.incident_json(legacy)["first_event_iso"] is None

    # Una incidencia nueva sí escribe la hora del evento.
    incident_id = audit.create_incident(
        db,
        rule="save_failed",
        severity="critical",
        entity_kind="mod",
        entity_key="mod:mod",
        title="Fallo al guardar los grupos",
        evidence={},
        at=NOW,
        first_event_at=NOW - 600,
        last_event_at=NOW,
    )
    fresh = audit.get_incident(db, incident_id)
    assert fresh is not None
    body = incidents.incident_json(fresh)
    assert body["first_event_iso"] == incidents.iso(NOW - 600)
    assert body["last_event_iso"] == incidents.iso(NOW)
    assert body["opened_iso"] == incidents.iso(NOW)


# -- API ---------------------------------------------------------------------


def _seed(
    cfg: Config,
    *,
    rule: str = "save_failed",
    severity: str = "critical",
    kind: str = "mod",
    key: str = "mod:mod",
    title: str = "Fallo al guardar los grupos",
) -> int:
    return audit.create_incident(
        cfg.db_path,
        rule=rule,
        severity=severity,
        entity_kind=kind,
        entity_key=key,
        title=title,
        evidence={"count": 1},
        at=NOW,
    )


def test_incidents_api_requires_session(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with TestClient(create_app(cfg, incidents_interval=0), base_url="https://testserver") as client:
        assert client.get("/api/incidents").status_code == 401
        assert client.post("/api/incidents/1/seen").status_code == 401
        assert client.post("/api/incidents/1/close", json={"note": "x"}).status_code == 401


def test_incidents_writes_require_csrf(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg, incidents_interval=0) as client:
        incident_id = _seed(cfg)
        assert client.post(f"/api/incidents/{incident_id}/seen").status_code == 403
        assert (
            client.post(f"/api/incidents/{incident_id}/close", json={"note": "visto"}).status_code
            == 403
        )
    assert audit.get_incident(cfg.db_path, incident_id)["state"] == "open"


def test_get_incidents_lists_rules_and_ingest_state(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy, mtime=NOW - 4 * 3600)
    copy_fixture(profile_copy)
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg, incidents_interval=0) as client:
        client.app.state.panel.evaluate_incidents(NOW)
        body = client.get("/api/incidents").json()

    assert body["ingest"]["status"] == "ok"
    assert body["ingest"]["files"][0]["file"] == f"events-{DAY}.jsonl"
    assert body["ingest"]["skipped"] == 0
    assert body["ingest"]["last_event"] == "2026-12-10T11:50:00+00:00"
    assert [item["rule"] for item in body["rules"]][0] == "mod_read_only"
    assert len(body["rules"]) == 5
    assert body["count"] == 3
    assert {item["rule"] for item in body["incidents"]} == {
        "mod_read_only",
        "save_failed",
        "build_blocked_daily",
    }
    assert body["counts"] == {"open_critical": 2, "open_warning": 1, "open_info": 0}
    by_rule = {item["rule"]: item for item in body["incidents"]}
    # Horas del evento (§ V2t): las del `.jsonl`, no las del panel.
    assert by_rule["save_failed"]["first_event_iso"] == "2026-12-10T09:05:00+00:00"
    assert by_rule["save_failed"]["last_event_iso"] == "2026-12-10T09:06:00+00:00"
    assert by_rule["build_blocked_daily"]["first_event_iso"] == "2026-12-10T10:00:00+00:00"
    assert by_rule["build_blocked_daily"]["last_event_iso"] == "2026-12-10T10:05:00+00:00"
    # Regla de estado: detección (una sola evaluación, a NOW).
    assert by_rule["mod_read_only"]["first_event_iso"] == incidents.iso(NOW)
    assert by_rule["mod_read_only"]["last_event_iso"] == incidents.iso(NOW)
    sample = body["incidents"][0]
    for field in (
        "id",
        "rule",
        "severity",
        "entity",
        "title",
        "evidence",
        "state",
        "opened_at",
        "opened_iso",
        "updated_at",
        "updated_iso",
        "closed_at",
        "closed_iso",
        "closed_by",
        "note",
        "first_event_at",
        "first_event_iso",
        "last_event_at",
        "last_event_iso",
    ):
        assert field in sample


def test_get_incidents_filters_and_validation(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg, incidents_interval=0) as client:
        critical = _seed(cfg)
        warning = _seed(
            cfg,
            rule="build_blocked_daily",
            severity="warning",
            kind="player",
            key=f"player:{STEAM64}@2026-12-10",
            title="Construcciones bloqueadas",
        )
        audit.close_incident(cfg.db_path, warning, by="admin", note="revisado", at=NOW + 10)

        active = client.get("/api/incidents").json()
        assert [item["id"] for item in active["incidents"]] == [critical]

        seen = client.get("/api/incidents", params={"state": "seen"}).json()
        assert seen["count"] == 0

        closed = client.get("/api/incidents", params={"state": "closed"}).json()
        assert [item["id"] for item in closed["incidents"]] == [warning]
        assert closed["incidents"][0]["note"] == "revisado"

        everything = client.get("/api/incidents", params={"state": "all"}).json()
        assert everything["count"] == 2

        only_warning = client.get("/api/incidents", params={"state": "all", "severity": "warning"})
        assert [item["id"] for item in only_warning.json()["incidents"]] == [warning]

        limited = client.get("/api/incidents", params={"state": "all", "limit": 1}).json()
        assert limited["count"] == 1

        assert client.get("/api/incidents", params={"state": "bogus"}).status_code == 400
        assert client.get("/api/incidents", params={"severity": "bogus"}).status_code == 400
        # Un filtro vacío (lo manda la interfaz al limpiar) no es un error.
        assert client.get("/api/incidents", params={"severity": ""}).status_code == 200


def test_seen_marks_the_incident_as_seen(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg, incidents_interval=0) as client:
        incident_id = _seed(cfg)
        response = api_post(client, f"/api/incidents/{incident_id}/seen", {})
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["incident"]["state"] == "seen"
        assert body["incident"]["closed_at"] is None
        # Idempotente: volver a marcarla vista no falla.
        assert api_post(client, f"/api/incidents/{incident_id}/seen", {}).status_code == 200
        assert api_post(client, "/api/incidents/999/seen", {}).status_code == 404

    actions = [row["action"] for row in audit.recent(cfg.db_path)]
    assert actions.count("incident_seen") == 1


def test_close_requires_a_valid_note(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg, incidents_interval=0) as client:
        incident_id = _seed(cfg)
        url = f"/api/incidents/{incident_id}/close"
        assert api_post(client, url, {}).status_code == 400
        assert api_post(client, url, {"note": "   "}).status_code == 400
        assert api_post(client, url, {"note": "x" * 501}).status_code == 400
        assert api_post(client, url, {"note": 42}).status_code == 400
        assert audit.get_incident(cfg.db_path, incident_id)["state"] == "open"

        response = api_post(client, url, {"note": "  resuelto tras reiniciar  "})
        assert response.status_code == 200
        incident = response.json()["incident"]
        assert incident["state"] == "closed"
        assert incident["note"] == "resuelto tras reiniciar"
        assert "session=" in incident["closed_by"]
        assert incident["closed_at"] is not None
        assert incident["closed_iso"] is not None

        assert api_post(client, url, {"note": "otra vez"}).status_code == 409

    entries = [row for row in audit.recent(cfg.db_path) if row["action"] == "incident_close"]
    assert len(entries) == 1
    assert f"incident:{incident_id}" == entries[0]["target"]


def test_incident_list_keeps_the_player_entity(tmp_path: Path, profile_copy: Path):
    """Hallazgo P2 de la ronda 2: `project` serializaba dos veces y perdía la entidad."""
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg, incidents_interval=0) as client:
        _seed(
            cfg,
            rule="build_blocked_daily",
            severity="warning",
            kind="player",
            key=f"player:{STEAM64}@2026-12-10",
            title="Construcciones bloqueadas",
        )
        body = client.get("/api/incidents").json()

    assert body["count"] == 1
    assert body["incidents"][0]["entity"] == {"kind": "player", "steam64": STEAM64}


def test_incident_mutations_keep_the_group_entity(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg, incidents_interval=0) as client:
        incident_id = _seed(
            cfg,
            rule="flag_expiring",
            severity="warning",
            kind="group",
            key=f"group:{GROUP_ID}",
            title="Bandera a punto de expirar",
        )
        seen = api_post(client, f"/api/incidents/{incident_id}/seen", {})
        closed = api_post(client, f"/api/incidents/{incident_id}/close", {"note": "revisado"})

    expected = {"kind": "group", "id": GROUP_ID}
    assert seen.status_code == 200, seen.text
    assert seen.json()["incident"]["entity"] == expected
    assert closed.status_code == 200, closed.text
    assert closed.json()["incident"]["entity"] == expected


def test_state_exposes_the_header_counters(tmp_path: Path, profile_copy: Path):
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    with logged_client(cfg, incidents_interval=0) as client:
        body = client.get("/api/state").json()
        assert body["incidents"] == {"open_critical": 0, "open_warning": 0, "open_info": 0}

        _seed(cfg)
        _seed(
            cfg,
            rule="build_blocked_daily",
            severity="warning",
            kind="player",
            key=f"player:{STEAM64}@2026-12-10",
        )
        body = client.get("/api/state").json()
        assert body["incidents"] == {"open_critical": 1, "open_warning": 1, "open_info": 0}


# -- tarea de fondo ----------------------------------------------------------


def test_background_poller_opens_and_closes_without_intervention(
    tmp_path: Path, profile_copy: Path
):
    now = time.time()
    write_groups(profile_copy, flag_expires=int(now + 3600))
    with FakeRconServer(players_text="") as server:
        cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=server.port)
        with logged_client(cfg, incidents_interval=0.05):
            assert _wait(lambda: len(_incidents(cfg, "flag_expiring")) == 1), "no abrió"

            # La bandera se refresca (48 h): la condición desaparece sin tocar la API.
            write_groups(profile_copy, flag_expires=int(now + 48 * 3600))
            assert _wait(lambda: _incidents(cfg, "flag_expiring") == []), "no cerró"

        closed = audit.list_incidents(cfg.db_path, state="closed")
        assert [item["rule"] for item in closed] == ["flag_expiring"]
        assert closed[0]["closed_by"] == "system"


def test_background_poller_ingests_events(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    with FakeRconServer(players_text="") as server:
        cfg = make_config(tmp_path, profile_dir=profile_copy, rcon_port=server.port)
        with logged_client(cfg, incidents_interval=0.05):
            write_events(profile_copy, [_event(type="save_failed", detail="fallo en caliente")])
            assert _wait(lambda: len(_incidents(cfg, "save_failed")) == 1), "no ingirió"
            assert audit.event_stats(cfg.db_path)["count"] == 1


# -- soltados frente a colocaciones (prueba de DayZ del 2026-12-10) ------------


@pytest.mark.parametrize("kind", ["build", "deploy", "otro"])
def test_placements_count_against_build_threshold_not_drop(
    tmp_path: Path, profile_copy: Path, kind: str
):
    write_groups(profile_copy)
    write_events(profile_copy, [_event(type="build_blocked", count=20, kind=kind)])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    make_engine(cfg).evaluate(NOW)
    assert len(_incidents(cfg, "build_blocked_daily")) == 1
    assert _incidents(cfg, "drop_blocked_daily") == []


@pytest.mark.parametrize("count, expected", [(59, 0), (60, 1)], ids=["debajo", "umbral"])
def test_drops_have_their_own_threshold(
    tmp_path: Path, profile_copy: Path, count: int, expected: int
):
    write_groups(profile_copy)
    write_events(profile_copy, [_event(type="build_blocked", count=count, kind="drop")])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    make_engine(cfg).evaluate(NOW)
    assert _incidents(cfg, "build_blocked_daily") == []  # 20+ soltados no son colocaciones
    found = _incidents(cfg, "drop_blocked_daily")
    assert len(found) == expected
    if expected:
        assert found[0]["evidence"]["total"] == count
        assert found[0]["evidence"]["threshold"] == 60
        assert found[0]["severity"] == "warning"


def test_drop_and_build_totals_do_not_mix(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    write_events(
        profile_copy,
        [
            _event(type="build_blocked", count=15, kind="drop"),
            _event(type="build_blocked", count=15, kind="deploy"),
        ],
    )
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    make_engine(cfg).evaluate(NOW)
    assert _incidents(cfg, "build_blocked_daily") == []
    assert _incidents(cfg, "drop_blocked_daily") == []


def test_drop_threshold_is_configurable(tmp_path: Path, profile_copy: Path):
    write_groups(profile_copy)
    write_events(profile_copy, [_event(type="build_blocked", count=5, kind="drop")])
    cfg = make_config(tmp_path, profile_dir=profile_copy)
    cfg.incidents.drop_blocked_per_day = 5
    make_engine(cfg).evaluate(NOW)
    assert len(_incidents(cfg, "drop_blocked_daily")) == 1
