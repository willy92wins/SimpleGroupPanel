"""sources/adm.py: parser y tailer del .ADM (SPEC 4.4)."""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast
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
    tailer = adm.AdmTailer(tmp_path, "*.ADM")
    state = tailer.poll()
    assert state.status == "ok" and len(state.events) == 7
    assert state.latest[PLAYER_UID].kind == "disconnected"
    assert tailer.poll().events == state.events  # sin duplicados al re-sondear


def test_tailer_picks_up_appended_lines(tmp_path: Path):
    path = tmp_path / "server.ADM"
    path.write_text((FIXTURES / "sample.ADM").read_text(encoding="utf-8"))
    tailer = adm.AdmTailer(tmp_path, "*.ADM")
    tailer.poll()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f'18:40:00 | Player "TestPlayerA" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n')
    state = tailer.poll()
    assert state.latest[PLAYER_UID].kind == "connected"


def test_tailer_missing_dir(tmp_path: Path):
    assert adm.AdmTailer(tmp_path / "nope", "*.ADM").poll().status == "missing"
    assert adm.AdmTailer(tmp_path, "*.ADM").poll().status == "missing"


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
    state = adm.AdmTailer(tmp_path, "*.ADM", zone=NEW_YORK).poll(now)
    assert state.age_seconds == pytest.approx(60.0)
    # Sin zona (local) y con la máquina en otro huso el valor sería otro; lo que
    # se comprueba es que la zona inyectada manda.
    assert state.last_event == dt.datetime(2026, 12, 4, 4, 57, 6)


# -- cambio de hora de otoño: la hora repetida no es un cambio de día --------
#
# NEON-R1 P1 #4: 02:59:59 CEST -> 02:00:00 CET en Europe/Madrid. Un retroceso
# pequeño no adelanta la fecha: la hora repetida se marca con `fold=1` hasta
# que el reloj vuelve a pasar la hora del retroceso.


def _dst_text() -> str:
    return (
        "AdminLog started on 2026-10-25 at 00:10:00\n"
        f'02:55:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
        f'02:05:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) has been disconnected\n'
    )


def test_cambio_de_hora_repetida_conserva_la_fecha_y_marca_fold():
    events = adm.parse_adm(_dst_text(), MADRID)

    assert [event.at.date() for event in events] == [dt.date(2026, 10, 25)] * 2
    assert [event.at.fold for event in events] == [0, 1]
    # 02:55 CEST -> 02:05 CET son 10 minutos, no 24 h 10 min.
    first, second = (adm.to_epoch(event.at, MADRID) for event in events)
    assert second - first == 10 * 60
    assert second == _epoch(2026, 10, 25, 1, 5, 0)


def test_la_hora_repetida_dura_hasta_pasar_la_hora_del_retroceso():
    text = (
        "AdminLog started on 2026-10-25 at 00:10:00\n"
        f'02:59:59 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
        f'02:00:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) has been disconnected\n'
        f'02:30:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) performed EmoteThroat\n'
        f'03:00:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
    )

    events = adm.parse_adm(text, MADRID)

    assert [event.at.fold for event in events] == [0, 1, 1, 0]
    assert {event.at.date() for event in events} == {dt.date(2026, 10, 25)}


def test_medianoche_antes_del_primer_evento_usa_la_hora_de_la_cabecera():
    """NEON-R1 P2: un log que arranca a las 23:55 no fecha a las 00:02 un día antes."""
    text = (
        "AdminLog started on 2026-12-10 at 23:55:00\n"
        f'00:02:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
    )

    (event,) = adm.parse_adm(text, MADRID)

    assert event.at == dt.datetime(2026, 12, 11, 0, 2, 0)


def test_adm_y_serverlog_fechas_iguales_en_la_hora_repetida(tmp_path: Path):
    """La misma línea del `.ADM` tiene que dar la misma fecha en las dos fuentes."""
    from sgpanel.sources import serverlog

    path = tmp_path / "server.ADM"
    path.write_text(
        "AdminLog started on 2026-10-25 at 00:10:00\n"
        f'01:50:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
        f'02:55:00 | [StorageLog] [SPAWN] [{PLAYER_UID}] "Ana" [<1, 2, 3>] new\n'
        f'02:05:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) has been disconnected\n',
        encoding="utf-8",
    )
    raw: list[adm.RawLine] = []
    tailer = adm.AdmTailer(tmp_path, "*.ADM", raw_sink=raw.extend, zone=MADRID)
    state = tailer.poll()

    registry = serverlog.ServerLog(zone=MADRID)
    registry.feed(raw)
    logged = cast("list[dict[str, Any]]", registry.snapshot(limit=50)["events"])
    disconnect_log = next(event for event in logged if event["kind"] == "disconnected")
    adm_disconnect = state.latest[PLAYER_UID]

    assert adm_disconnect.kind == "disconnected"
    assert adm_disconnect.at.date() == dt.date(2026, 10, 25)
    assert disconnect_log["t"] == adm.to_epoch(adm_disconnect.at, MADRID)
    logged_at = dt.datetime.fromtimestamp(float(disconnect_log["t"]), MADRID)
    assert logged_at.date() == adm_disconnect.at.date()
    assert (logged_at.hour, logged_at.minute) == (2, 5)


# -- ronda 2 de Neon: dos P1 nuevos sobre la hora repetida --------------------


def test_fold_dura_toda_la_hora_aunque_la_ultima_linea_previa_sea_anterior():
    """R2 P1 #1: el retroceso se detecta con la última línea, no con 02:59:59.

    La hora repetida es la hora entera (02:00–02:59): 02:15 sigue siendo la
    segunda ocurrencia aunque la última línea antes del salto fuera 02:10.
    """
    text = (
        "AdminLog started on 2026-10-25 at 00:10:00\n"
        f'02:10:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
        f'02:05:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
        f'02:15:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) has been disconnected\n'
        f'02:20:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) has been disconnected\n'
    )

    events = adm.parse_adm(text, MADRID)

    assert [event.at.fold for event in events] == [0, 1, 1, 1]
    assert [adm.to_epoch(event.at, MADRID) for event in events] == [
        _epoch(2026, 10, 25, 0, 10, 0),
        _epoch(2026, 10, 25, 1, 5, 0),
        _epoch(2026, 10, 25, 1, 15, 0),
        _epoch(2026, 10, 25, 1, 20, 0),
    ]


def test_hueco_nocturno_normal_cambia_de_dia_y_no_de_hora():
    """R2 P1 #2: 20:00 -> 09:00 es el día siguiente, no la hora repetida."""
    text = (
        "AdminLog started on 2026-07-01 at 18:00:00\n"
        f'19:00:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
        f'20:00:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) has been disconnected\n'
        f'09:00:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
    )

    events = adm.parse_adm(text, MADRID)

    assert [event.at.date() for event in events] == [
        dt.date(2026, 7, 1),
        dt.date(2026, 7, 1),
        dt.date(2026, 7, 2),
    ]
    assert events[-1].at.fold == 0
    assert adm.to_epoch(events[-1].at, MADRID) == _epoch(2026, 7, 2, 7, 0, 0)


def test_un_hueco_de_una_hora_de_noche_tambien_cambia_de_dia():
    """R2 P1 #2, caso límite: 04:00 -> 03:00 del día siguiente no es DST."""
    text = (
        "AdminLog started on 2026-07-01 at 04:00:00\n"
        f'04:30:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n'
        f'03:00:00 | Player "Ana" (id={PLAYER_UID} pos=<1, 2, 3>) has been disconnected\n'
    )

    events = adm.parse_adm(text, MADRID)

    assert [event.at.date() for event in events] == [dt.date(2026, 7, 1), dt.date(2026, 7, 2)]
    assert events[-1].at.fold == 0


def _linea(hora: str, nombre: str, que: str) -> str:
    return f'{hora} | Player "{nombre}" (id={PLAYER_UID} pos=<1, 2, 3>) {que}\n'


def _momentos(cabecera: str, *horas: str) -> list[dt.datetime]:
    lineas = "".join(_linea(hora, "Ana", "is connected") for hora in horas)
    return [event.at for event in adm.parse_adm(f"AdminLog started on {cabecera}\n{lineas}", MADRID)]


def test_dos_lineas_en_el_mismo_segundo_de_la_hora_repetida():
    """Bastaba una pareja así para fechar al día siguiente todo lo que quedaba de partida."""
    momentos = _momentos(
        "2026-10-25 at 00:10:00",
        "01:50:00", "02:10:00", "02:10:00", "02:50:00", "02:05:00", "02:05:00", "02:40:00", "03:10:00",
    )

    assert {momento.date() for momento in momentos} == {dt.date(2026, 10, 25)}
    assert [momento.fold for momento in momentos] == [0, 0, 0, 0, 1, 1, 1, 0]


@pytest.mark.parametrize("dia", ["2026-12-20", "2026-10-25"])
def test_una_correccion_del_reloj_no_es_otro_dia(dia: str):
    """Windows corrige la hora con saltos de segundos, y con uno de dos quedaba fechado mañana todo lo demás."""
    momentos = _momentos(f"{dia} at 00:10:00", "02:30:05", "02:30:03", "02:31:00", "12:00:05", "12:00:03", "12:01:00")

    assert {momento.date().isoformat() for momento in momentos} == {dia}
    assert [momento.fold for momento in momentos] == [0] * 6


def test_cada_sondeo_lee_solo_lo_nuevo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """El `.ADM` de un día pasa de 30 MB: releerlo en cada sondeo se lo quita a DayZ."""
    log = tmp_path / "server.ADM"
    log.write_text((FIXTURES / "sample.ADM").read_text(encoding="utf-8"), encoding="utf-8", newline="")
    tailer = adm.AdmTailer(tmp_path, "*.ADM")
    before = len(tailer.poll().events)

    read: list[int] = []
    real_open = Path.open

    def spy(path: Path, *args: Any, **kwargs: Any) -> Any:
        handle = real_open(path, *args, **kwargs)
        real_read = handle.read

        def counted(*size: int) -> Any:
            data = real_read(*size)
            read.append(len(data))
            return data

        handle.read = counted  # type: ignore[method-assign]
        return handle

    line = _linea("20:00:00", "Ñandú", "is connected")
    with log.open("a", encoding="utf-8", newline="") as file:
        file.write(line)
    monkeypatch.setattr(Path, "open", spy)
    assert len(tailer.poll().events) == before + 1 and read == [len(line.encode("utf-8"))]
    assert len(tailer.poll().events) == before + 1 and read[1:] == [0]


def test_la_linea_a_medias_espera_tambien_en_el_primer_sondeo(tmp_path: Path):
    """DayZ escribe a trozos: el fichero puede acabar en mitad de una línea, y hasta de una letra."""
    log = tmp_path / "server.ADM"
    data = ("AdminLog started on 2026-12-25 at 10:00:00\n" + _linea("10:00:01", "Íñigo", "is connected")).encode("utf-8")
    cut = data.index("Í".encode()) + 1
    log.write_bytes(data[:cut])
    tailer = adm.AdmTailer(tmp_path, "*.ADM")
    assert tailer.poll().events == []
    log.write_bytes(data)
    assert [event.name for event in tailer.poll().events] == ["Íñigo"]


def test_al_truncarse_se_lee_desde_el_principio(tmp_path: Path):
    log = tmp_path / "server.ADM"
    log.write_text((FIXTURES / "sample.ADM").read_text(encoding="utf-8"), encoding="utf-8")
    tailer = adm.AdmTailer(tmp_path, "*.ADM")
    tailer.poll()
    log.write_text(
        "AdminLog started on 2026-12-25 at 10:00:00\n" + _linea("10:00:01", "Nuevo", "is connected"),
        encoding="utf-8",
    )
    assert [event.name for event in tailer.poll().events] == ["Nuevo"]


def test_al_rotar_se_acaba_antes_el_fichero_anterior(tmp_path: Path):
    """Lo último que escribe el servidor al parar son las desconexiones: no se pierden, y salen con su fichero."""
    old, new = tmp_path / "a.ADM", tmp_path / "b.ADM"
    old.write_text(
        "AdminLog started on 2026-12-25 at 00:00:00\n" + _linea("00:10:00", "Ana", "is connected"),
        encoding="utf-8",
    )
    seen: list[str] = []
    tailer = adm.AdmTailer(tmp_path, "*.ADM", raw_sink=lambda raw: seen.extend(line for _at, line in raw))
    tailer.poll()

    with old.open("a", encoding="utf-8") as file:
        file.write(_linea("00:20:00", "Ana", "has been disconnected") + "00:20:01 | a medi")
    new.write_text(
        "AdminLog started on 2026-12-25 at 01:00:00\n" + _linea("01:00:05", "Berto", "is connected"),
        encoding="utf-8",
    )
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))
    seen.clear()

    first, second, third = tailer.poll(), tailer.poll(), tailer.poll()
    assert (first.file, [event.kind for event in first.new_events]) == ("a.ADM", ["disconnected"])
    assert (second.file, [event.name for event in second.new_events]) == ("b.ADM", ["Berto"])
    assert (third.file, third.new_events) == ("b.ADM", [])
    assert len(seen) == 2


def test_si_el_fichero_anterior_ya_no_esta_se_pasa_al_nuevo(tmp_path: Path):
    old, new = tmp_path / "a.ADM", tmp_path / "b.ADM"
    old.write_text(_linea("00:10:00", "Ana", "is connected"), encoding="utf-8")
    tailer = adm.AdmTailer(tmp_path, "*.ADM")
    tailer.poll()
    old.unlink()
    new.write_text(
        "AdminLog started on 2026-12-25 at 01:00:00\n" + _linea("01:00:05", "Berto", "is connected"),
        encoding="utf-8",
    )
    assert [event.name for event in tailer.poll().events] == ["Berto"]


def test_two_polls_at_once_do_not_repeat_events(tmp_path: Path):
    """El mapa lo pide el bucle de eventos y la ficha de un jugador, el hilo de las acciones."""
    log = tmp_path / "server.ADM"
    log.write_text((FIXTURES / "sample.ADM").read_text(encoding="utf-8"), encoding="utf-8")
    tailer = adm.AdmTailer(tmp_path, "*.ADM")
    before = len(tailer.poll().events)
    with log.open("a", encoding="utf-8") as file:
        file.write(f'20:00:00 | Player "B" (id={PLAYER_UID} pos=<1, 2, 3>) is connected\n')
    both_inside = threading.Barrier(2)
    feed = tailer._parser.feed

    def slow_feed(*args):
        with contextlib.suppress(threading.BrokenBarrierError):
            both_inside.wait(0.3)
        return feed(*args)

    tailer._parser.feed = slow_feed
    with ThreadPoolExecutor(2) as pool:
        states = [job.result(10) for job in [pool.submit(tailer.poll), pool.submit(tailer.poll)]]
    assert [len(state.events) for state in states] == [before + 1, before + 1]
