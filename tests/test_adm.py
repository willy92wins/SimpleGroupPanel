"""sources/adm.py: parser y tailer del .ADM (SPEC 4.4)."""

from __future__ import annotations

from pathlib import Path

from sgpanel.sources import adm, playersdb

from .conftest import FIXTURES, PLAYER_UID


def test_parse_fixture_events():
    events = adm.parse_adm((FIXTURES / "sample.ADM").read_text(encoding="utf-8"))
    assert len(events) == 7
    first = events[0]
    assert (first.kind, first.uid, first.name) == ("connecting", PLAYER_UID, "TestPlayerA")
    assert str(first.at.date()) == "2026-12-03"
    connected = events[1]
    assert connected.kind == "connected"
    assert connected.position == (13387.8, 5864.0, 5.6)
    assert events[2].kind == "action" and "EmoteThroat" in events[2].text
    assert events[3].kind == "disconnected"
    # Segundo bloque: su propia cabecera manda sobre la fecha.
    assert str(events[4].at.date()) == "2026-12-02"


def test_adm_uid_matches_players_db_uid():
    rows = playersdb.list_players(FIXTURES / "players.db")
    events = adm.parse_adm((FIXTURES / "sample.ADM").read_text(encoding="utf-8"))
    assert PLAYER_UID in rows and events[0].uid == PLAYER_UID


def test_day_rollover_when_time_goes_backwards():
    text = (
        "AdminLog started on 2026-12-03 at 23:00:00\n"
        f'23:59:00 | Player "A" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
        f'00:01:00 | Player "A" (id={PLAYER_UID} pos=<1, 2, 3>) has been disconnected\n'
    )
    events = adm.parse_adm(text)
    assert [str(e.at.date()) for e in events] == ["2026-12-03", "2026-12-04"]


def test_lines_without_header_are_not_dated():
    text = f'18:00:00 | Player "A" (id={PLAYER_UID}) is connected\n'
    assert adm.parse_adm(text) == []


def test_tailer_latest_and_no_duplicates(tmp_path: Path):
    (tmp_path / "server.ADM").write_text((FIXTURES / "sample.ADM").read_text(encoding="utf-8"))
    tailer = adm.AdmTailer(tmp_path, "*.ADM", None)
    state = tailer.poll()
    assert state.status == "ok" and len(state.events) == 7
    assert state.latest[PLAYER_UID].kind == "disconnected"
    assert tailer.poll().events == state.events  # sin duplicados al re-sondear


def test_tailer_picks_up_appended_lines(tmp_path: Path):
    path = tmp_path / "server.ADM"
    path.write_text((FIXTURES / "sample.ADM").read_text(encoding="utf-8"))
    tailer = adm.AdmTailer(tmp_path, "*.ADM", None)
    tailer.poll()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f'18:40:00 | Player "TestPlayerA" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n')
    state = tailer.poll()
    assert state.latest[PLAYER_UID].kind == "connected"


def test_tailer_missing_dir(tmp_path: Path):
    assert adm.AdmTailer(tmp_path / "nope", "*.ADM", None).poll().status == "missing"
    assert adm.AdmTailer(tmp_path, "*.ADM", None).poll().status == "missing"
