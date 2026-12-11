"""sources/adm.py: parser y tailer del .ADM (SPEC 4.4)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from sgpanel.config import Config, DayzConfig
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


# -- hora del ADM: hora local del servidor (BRIEF h4-admtime) ----------------
#
# El .ADM no trae zona y DayZ lo escribe en hora local de la máquina del
# servidor. Todo el panel convierte con `adm.to_epoch`; aquí se fija la zona
# inyectada para que el test no dependa del huso de la máquina que lo corre.

UTC = dt.timezone.utc
MADRID = ZoneInfo("Europe/Madrid")
#: Zona distinta del huso de la máquina de tests: si alguien ignora la zona
#: inyectada y usa la local, los tests que la usan fallan igual.
NEW_YORK = ZoneInfo("America/New_York")


def _epoch(*args: int) -> float:
    """Epoch de una hora UTC explícita (la referencia esperada)."""
    return dt.datetime(*args, tzinfo=UTC).timestamp()


def test_to_epoch_reads_a_zone_different_from_the_machine():
    # 08:00 en Nueva York (UTC-5 en diciembre) = 13:00 UTC.
    assert adm.to_epoch(dt.datetime(2026, 12, 4, 8, 0, 0), NEW_YORK) == _epoch(2026, 12, 4, 13, 0, 0)


def test_to_epoch_reads_winter_local_time_in_madrid():
    # Caso medido en el ADM real: cabecera 04:57:06 con la máquina en UTC+1.
    naive = dt.datetime(2026, 12, 4, 4, 57, 6)
    assert adm.to_epoch(naive, MADRID) == _epoch(2026, 12, 4, 3, 57, 6)


def test_to_epoch_reads_summer_local_time_in_madrid():
    # Julio: UTC+2. La misma hora de pared cae dos horas antes en UTC.
    naive = dt.datetime(2026, 7, 4, 4, 57, 6)
    assert adm.to_epoch(naive, MADRID) == _epoch(2026, 7, 4, 2, 57, 6)


def test_to_epoch_ambiguous_hour_takes_the_first_occurrence():
    """Al retrasar el reloj (25-oct-2026) las 02:30 existen dos veces: fold=0."""
    naive = dt.datetime(2026, 10, 25, 2, 30, 0)
    first = adm.to_epoch(naive, MADRID)
    assert first == _epoch(2026, 10, 25, 0, 30, 0)  # todavía en horario de verano
    # La segunda ocurrencia (fold=1) sería una hora más tarde; no se usa.
    second = naive.replace(tzinfo=MADRID, fold=1).timestamp()
    assert second - first == 3600


def test_to_epoch_nonexistent_hour_uses_zoneinfo_offset():
    """Al adelantar el reloj (29-mar-2026) las 02:30 no existen.

    `zoneinfo` con `fold=0` aplica el desfase previo al salto (UTC+1), así que
    02:30 se lee como 01:30 UTC, que en hora local ya es 03:30 (UTC+2).
    """
    naive = dt.datetime(2026, 3, 29, 2, 30, 0)
    assert adm.to_epoch(naive, MADRID) == _epoch(2026, 3, 29, 1, 30, 0)
    local = dt.datetime.fromtimestamp(adm.to_epoch(naive, MADRID), MADRID)
    assert (local.hour, local.minute) == (3, 30)  # se «salta» a la hora que sí existe


def test_to_epoch_without_zone_is_the_local_time_of_the_machine():
    """`adm_timezone = "local"` (por defecto): la zona del sistema, DST incluido.

    Se comprueba la definición (`datetime` naive -> `timestamp()` local), que no
    depende de qué huso tenga la máquina de tests.
    """
    naive = dt.datetime(2026, 12, 4, 4, 57, 6)
    assert adm.zone_from_spec("local") is None
    assert adm.to_epoch(naive, None) == naive.timestamp()
    # Sin zona y con zona local explícita dan lo mismo.
    assert adm.zone_from_spec(" local ") is None


def test_to_epoch_respects_an_aware_datetime():
    aware = dt.datetime(2026, 12, 4, 4, 57, 6, tzinfo=UTC)
    assert adm.to_epoch(aware, MADRID) == _epoch(2026, 12, 4, 4, 57, 6)


def test_zone_from_spec_resolves_iana_names():
    zone = adm.zone_from_spec("Europe/Madrid")
    assert zone is not None
    assert dt.datetime(2026, 1, 15, 12, 0, tzinfo=zone).utcoffset() == dt.timedelta(hours=1)
    assert dt.datetime(2026, 7, 15, 12, 0, tzinfo=zone).utcoffset() == dt.timedelta(hours=2)


def test_zone_from_spec_rejects_an_unknown_name_with_a_clear_message():
    with pytest.raises(ValueError) as error:
        adm.zone_from_spec("Europa/Madriz")
    message = str(error.value)
    assert "Europa/Madriz" in message and "adm_timezone" in message


def test_zone_for_reads_the_config():
    cfg = Config()
    cfg.dayz = DayzConfig(adm_timezone="Europe/Madrid")
    assert adm.zone_for(cfg) is not None
    assert adm.zone_for(Config()) is None  # por defecto: local


def test_tailer_age_seconds_uses_the_configured_zone(tmp_path: Path):
    """`AdmState.age_seconds` ya no sale desplazado por el huso (antes: UTC)."""
    path = tmp_path / "server.ADM"
    path.write_text(
        "AdminLog started on 2026-12-04 at 04:00:00\n"
        f'04:57:06 | Player "A" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n',
        encoding="utf-8",
    )
    # Un minuto después de las 04:57:06 en Nueva York (09:57:06Z).
    now = _epoch(2026, 12, 4, 9, 58, 6)
    state = adm.AdmTailer(tmp_path, "*.ADM", None, zone=NEW_YORK).poll(now)
    assert state.age_seconds == pytest.approx(60.0)
    # Sin zona (local) y con la máquina en otro huso el valor sería otro; lo que
    # se comprueba es que la zona inyectada manda.
    assert state.last_event == dt.datetime(2026, 12, 4, 4, 57, 6)
