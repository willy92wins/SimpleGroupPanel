"""sources/admstore.py: ADM persistido y estadísticas (SPEC-V3 §9 y §8).

Los tres fixtures de `tests/fixtures/adm/` se parsean con el parser real
(`sources/adm.py`) para que lo que entra en la base sea exactamente lo que
entrega el productor:

- `DayZServer_2026-11-05_09-00-00.ADM`: generación antigua (35 días antes del
  «ahora» de los tests): una sesión de 1800 s de Alice. Sirve para la ventana de
  30 días y para `coverage_since`.
- `DayZServer_2026-12-10_10-00-00.ADM`: generación A. Alice con una sesión
  cerrada de 1800 s y otra abierta al final; Bob conectado sin cierre; Carol
  conectada; Dave con un `disconnected` sin `connected` previo; una línea
  `performed ...` que no debe guardarse.
- `DayZServer_2026-12-10_14-00-00.ADM`: generación B (rotación). Bob con una
  sesión cerrada de 1798 s y sin posición; Alice (ya como «AlicePrime»)
  conectada y sin cierre. Carol no aparece: su `connected` de A no cuenta aquí.

Reloj inyectado (`NOW`): nunca se llama a `time.time()`; no hay red ni esperas.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from sgpanel.sources import adm, admstore
from sgpanel.sources.adm import AdmEvent

from .conftest import FIXTURES

ADM_DIR = FIXTURES / "adm"

GEN_OLD = "DayZServer_2026-11-05_09-00-00.ADM"
GEN_A = "DayZServer_2026-12-10_10-00-00.ADM"
GEN_B = "DayZServer_2026-12-10_14-00-00.ADM"

# UIDs sintéticos (nunca Steam64 reales).
UID_A = "AliceAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
UID_B = "BobBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB="
UID_C = "CarolCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC="
UID_D = "DaveDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD="

NOW = dt.datetime(2026, 12, 10, 16, 0, 0, tzinfo=dt.timezone.utc).timestamp()

UTC = dt.timezone.utc
MADRID = ZoneInfo("Europe/Madrid")
#: Zona de los tests de hora: distinta del huso de la máquina de tests y con
#: cambio de hora (EST/EDT), así el test no puede pasar «por casualidad».
NEW_YORK = ZoneInfo("America/New_York")

DAY = 86400.0


# -- utilidades ---------------------------------------------------------------


def _payload(name: str) -> tuple[list[AdmEvent], str]:
    """Eventos del fixture y su generación, calculada como la calculará el productor."""
    text = (ADM_DIR / name).read_text(encoding="utf-8")
    header = adm.HEADER_RE.search(text)
    assert header is not None, f"{name} sin cabecera"
    return adm.parse_adm(text), admstore.generation_of(name, header.group(0))


def _ingest(db: Path, name: str, zone: dt.tzinfo | None = UTC) -> tuple[int, str]:
    """Ingesta del fixture; `zone=UTC` fija el epoch esperado de los tests.

    Los fixtures están escritos con horas «UTC» para que las cuentas de
    duración no dependan del huso: la zona se inyecta, no se hereda.
    """
    events, generation = _payload(name)
    return admstore.ingest(db, name, generation, events, zone=zone), generation


def _rows(db: Path, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _count(db: Path) -> int:
    return int(_rows(db, "SELECT COUNT(*) AS n FROM adm_events")[0]["n"])


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "panel.db"
    admstore.init(path)
    return path


@pytest.fixture
def stored(db: Path) -> dict[str, str]:
    """Las tres generaciones ingestadas; devuelve nombre de fichero -> generación."""
    return {name: _ingest(db, name)[1] for name in (GEN_OLD, GEN_A, GEN_B)}


def _event(
    at: dt.datetime, uid: str, kind: str, *, name: str = "Synth", position=None
) -> AdmEvent:
    return AdmEvent(at=at, name=name, uid=uid, kind=kind, text=kind, position=position)


# -- generación e ingesta -----------------------------------------------------


def test_generation_of_is_stable_and_rotates():
    header = "AdminLog started on 2026-12-10 at 10:00:00"
    first = admstore.generation_of(GEN_A, header)
    # Misma pareja (fichero, cabecera): mismo id, con o sin prefijo ni espacios.
    assert admstore.generation_of(GEN_A, "  2026-12-10 at 10:00:00  ") == first
    # Cabecera distinta: el servidor rearrancó, es otra generación.
    rotated = admstore.generation_of(GEN_B, "AdminLog started on 2026-12-10 at 14:00:00")
    assert rotated != first
    # Mismo fichero y cabecera no colisiona entre ficheros distintos.
    assert admstore.generation_of("otro.ADM", header) != first


def test_ingest_is_idempotent(db: Path):
    inserted, _ = _ingest(db, GEN_A)
    assert inserted == 6  # 4 connected + 2 disconnected del fixture
    assert _count(db) == inserted
    assert _ingest(db, GEN_A)[0] == 0  # reingerir el mismo fichero no duplica
    assert _count(db) == inserted


def test_ingest_stores_only_connected_and_disconnected(db: Path):
    _ingest(db, GEN_A)
    kinds = {row["kind"] for row in _rows(db, "SELECT DISTINCT kind FROM adm_events")}
    assert kinds == {"connected", "disconnected"}
    # `is connecting` y `performed ...` no dejan fila: Bob solo tiene su connected.
    bob = _rows(db, "SELECT kind FROM adm_events WHERE uid = ?", (UID_B,))
    assert [row["kind"] for row in bob] == ["connected"]


def test_ingest_creates_the_table_without_init(tmp_path: Path):
    fresh = tmp_path / "nunca-inicializada.db"
    events, generation = _payload(GEN_A)
    assert admstore.ingest(fresh, GEN_A, generation, events, zone=UTC) == 6
    assert admstore.last_state(fresh, UID_C, generation) == "connected"


def test_duplicate_lines_in_the_same_batch_collapse(db: Path):
    generation = admstore.generation_of("dup.ADM", "AdminLog started on 2026-12-10 at 10:00:00")
    at = dt.datetime(2026, 12, 10, 12, 0, 0, tzinfo=dt.timezone.utc)
    event = _event(at, UID_A, "connected")
    assert admstore.ingest(db, "dup.ADM", generation, [event, event], zone=UTC) == 1


# -- rotación y generación vigente --------------------------------------------


def test_rotation_keeps_both_generations(stored: dict[str, str], db: Path):
    assert stored[GEN_A] != stored[GEN_B]
    files = {row["file"] for row in _rows(db, "SELECT DISTINCT file FROM adm_events")}
    assert files == {GEN_OLD, GEN_A, GEN_B}
    # El mismo UID cambia de estado según la generación que se mire.
    assert admstore.last_state(db, UID_B, stored[GEN_A]) == "connected"
    assert admstore.last_state(db, UID_B, stored[GEN_B]) == "disconnected"
    assert admstore.online_uids(db, stored[GEN_A]) == {UID_A, UID_B, UID_C}
    assert admstore.online_uids(db, stored[GEN_B]) == {UID_A}


def test_previous_generation_connected_does_not_count_as_online(
    stored: dict[str, str], db: Path
):
    # Carol solo existe en la generación A y allí quedó conectada.
    assert admstore.last_state(db, UID_C, stored[GEN_A]) == "connected"
    # En la vigente (B) no hay nada de ella: ni estado ni «jugando».
    assert admstore.last_state(db, UID_C, stored[GEN_B]) is None
    assert UID_C not in admstore.online_uids(db, stored[GEN_B])
    # Y en una generación que no existe tampoco.
    assert admstore.last_state(db, UID_C, "generacion-inexistente") is None
    assert admstore.online_uids(db, "generacion-inexistente") == set()


# -- sesiones y tiempos -------------------------------------------------------


def test_connected_disconnected_pairs_sum_play_time(stored, db: Path):
    alice = admstore.stats(db, UID_A, NOW)
    # 09:00:10-09:30:10 (gen antigua) + 10:00:05-10:30:05 (A) = 3600 s.
    assert alice["played_seconds_total"] == 3600
    assert alice["played_seconds_30d"] == 1800  # la antigua queda fuera
    bob = admstore.stats(db, UID_B, NOW)
    assert bob["played_seconds_total"] == 1798  # 14:00:02 -> 14:30:00


def test_connected_without_close_adds_no_time(stored, db: Path):
    # Carol está conectada y nunca se desconecta: 0 s, pero sí cuenta conexión.
    carol = admstore.stats(db, UID_C, NOW)
    assert carol["played_seconds_total"] == 0
    assert carol["played_seconds_30d"] == 0
    assert carol["connections_30d"] == 1
    # Bob sigue conectado al final de la generación A: ese tramo no suma; solo
    # la sesión cerrada de la generación B tras la rotación.
    assert admstore.stats(db, UID_B, NOW)["played_seconds_total"] == 1798
    # El `connected` de Alice al final de A y de B tampoco suma.
    assert admstore.stats(db, UID_A, NOW)["played_seconds_total"] == 3600


def test_stray_disconnect_opens_no_session(stored, db: Path):
    dave = admstore.stats(db, UID_D, NOW)
    assert dave["played_seconds_total"] == 0
    assert dave["played_seconds_30d"] == 0
    assert dave["connections_30d"] == 0
    assert dave["names"] == ["Dave"]
    assert dave["first_seen"] == dave["last_seen"] == "2026-12-10T12:00:00Z"


def test_stats_window_30_days(stored, db: Path):
    alice = admstore.stats(db, UID_A, NOW)
    assert alice["played_seconds_30d"] == 1800
    assert alice["played_seconds_total"] == 3600
    # Conexiones iniciadas dentro de la ventana: 10:00:05, 11:00:00 y 14:40:00;
    # la del 5 de noviembre queda fuera.
    assert alice["connections_30d"] == 3
    assert admstore.stats(db, UID_B, NOW)["connections_30d"] == 2


def test_stats_window_clips_sessions_crossing_the_edge(db: Path):
    generation = admstore.generation_of("sintetico.ADM", "AdminLog started on 2026-12-10 at 00:00:00")
    base = dt.datetime.fromtimestamp(NOW, dt.timezone.utc)

    def at(days: float) -> dt.datetime:
        return base - dt.timedelta(seconds=days * DAY)

    events = [
        # Entera fuera de la ventana.
        _event(at(45), UID_A, "connected"),
        _event(at(42), UID_A, "disconnected"),
        # Cruza el borde: empieza hace 31 días y acaba hace 29.
        _event(at(31), UID_A, "connected"),
        _event(at(29), UID_A, "disconnected"),
        # Entera dentro: 1 día menos 1 hora.
        _event(at(1), UID_A, "connected"),
        _event(at(1 / 24), UID_A, "disconnected"),
    ]
    assert admstore.ingest(db, "sintetico.ADM", generation, events, zone=UTC) == 6

    result = admstore.stats(db, UID_A, NOW)
    assert result["played_seconds_total"] == 3 * DAY + 2 * DAY + (DAY - 3600)
    # La sesión que cruza el borde empieza hace 31 días: dentro de la ventana
    # solo quedan los 86400 s que van del día -30 (borde) al -29 (cierre).
    assert result["played_seconds_30d"] == DAY + (DAY - 3600)
    # `connections_30d` cuenta conexiones *iniciadas* en la ventana: solo la última.
    assert result["connections_30d"] == 1

    # Y con otro `now` la ventana se mueve: 5 días más tarde la sesión de
    # hace 31/29 días ya salió; queda entera la reciente.
    later = admstore.stats(db, UID_A, NOW + 5 * DAY)
    assert later["played_seconds_30d"] == DAY - 3600
    assert later["connections_30d"] == 1
    # 40 días más tarde no queda nada en la ventana, pero el total no cambia.
    long_after = admstore.stats(db, UID_A, NOW + 40 * DAY)
    assert long_after["played_seconds_30d"] == 0
    assert long_after["connections_30d"] == 0
    assert long_after["played_seconds_total"] == result["played_seconds_total"]


def test_naive_datetimes_are_read_in_the_configured_zone(db: Path):
    """La hora naive del ADM se lee en `zone`, no como UTC fijo ni como local."""
    generation = admstore.generation_of("naive.ADM", "AdminLog started on 2026-12-10 at 08:00:00")
    naive = dt.datetime(2026, 12, 10, 8, 0, 0)  # 08:00 escrito por DayZ (local)
    events = [
        _event(naive, UID_A, "connected"),
        _event(naive + dt.timedelta(minutes=15), UID_A, "disconnected"),
    ]
    admstore.ingest(db, "naive.ADM", generation, events, zone=NEW_YORK)
    result = admstore.stats(db, UID_A, NOW)
    # Diciembre en Nueva York es UTC-5: 08:00 local -> 13:00Z y 08:15 -> 13:15Z,
    # pero la duración de la sesión (900 s) es la misma.
    assert result["first_seen"] == "2026-12-10T13:00:00Z"
    assert result["last_seen"] == "2026-12-10T13:15:00Z"
    assert result["played_seconds_total"] == 900
    last = admstore.last_disconnect(db, UID_A)
    assert last is not None and last["at"] == "2026-12-10T13:15:00Z"


def test_naive_datetimes_use_dst_of_the_configured_zone(db: Path):
    """Verano en Nueva York (UTC-4): la misma hora local cae una hora antes en UTC."""
    generation = admstore.generation_of("verano.ADM", "AdminLog started on 2026-07-10 at 08:00:00")
    at = dt.datetime(2026, 7, 10, 8, 0, 0)
    admstore.ingest(db, "verano.ADM", generation, [_event(at, UID_A, "connected")], zone=NEW_YORK)
    assert admstore.stats(db, UID_A, NOW)["first_seen"] == "2026-07-10T12:00:00Z"


def _legacy_key(file: str, at: dt.datetime, uid: str, kind: str, text: str) -> str:
    """Clave de la versión anterior: la hora del ADM leída como UTC."""
    stamp = at.replace(tzinfo=dt.timezone.utc).timestamp()
    iso = dt.datetime.fromtimestamp(stamp, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw = "|".join((file, iso, uid, kind, text))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def test_reingesting_on_a_database_written_by_the_old_version_updates_at_in_place(db: Path):
    """La clave sigue siendo la vieja: no duplica, pero corrige el `at` guardado.

    Se escribe la BD como la dejaba la versión anterior (hora del ADM leída como
    UTC, clave con esa hora) y se reingiere el mismo fichero con la versión
    nueva (aquí Madrid): la clave coincide, no hay filas nuevas y el `at` se
    actualiza a la interpretación correcta (NEON-R1 P1 #5), para que la
    generación activa quede en orden cronológico.
    """
    events, generation = _payload(GEN_A)
    persistable = [event for event in events if event.kind in admstore.KINDS and event.uid]
    assert len(persistable) == 6

    conn = sqlite3.connect(str(db))
    try:
        for event in persistable:
            conn.execute(
                "INSERT INTO adm_events (key, file, generation, at, uid, name, kind)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    _legacy_key(GEN_A, event.at, event.uid, event.kind, event.text),
                    GEN_A,
                    generation,
                    event.at.replace(tzinfo=dt.timezone.utc).timestamp(),
                    event.uid,
                    event.name,
                    event.kind,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    before = [tuple(row) for row in _rows(db, "SELECT key, at FROM adm_events ORDER BY id")]

    assert admstore.ingest(db, GEN_A, generation, events, zone=MADRID) == 0
    assert _count(db) == len(persistable)
    after = [tuple(row) for row in _rows(db, "SELECT key, at FROM adm_events ORDER BY id")]
    # Las claves no cambian; el `at` sí (UTC viejo -> Madrid).
    assert [key for key, _at in after] == [key for key, _at in before]
    assert [at for _key, at in after] != [at for _key, at in before]
    assert admstore.stats(db, UID_A, NOW)["first_seen"] == "2026-12-10T09:00:05Z"


def test_reingesta_con_la_misma_zona_no_cambia_nada(db: Path):
    events, generation = _payload(GEN_A)
    admstore.ingest(db, GEN_A, generation, events, zone=MADRID)
    before = [tuple(row) for row in _rows(db, "SELECT key, at FROM adm_events ORDER BY id")]

    assert admstore.ingest(db, GEN_A, generation, events, zone=MADRID) == 0
    assert [tuple(row) for row in _rows(db, "SELECT key, at FROM adm_events ORDER BY id")] == before


def test_reingesta_corrige_el_at_antiguo_y_deja_la_generacion_en_orden(db: Path):
    """NEON-R1 P1 #5: un `connected` viejo no puede ganar al `disconnected` nuevo."""
    generation = admstore.generation_of(
        "zona.ADM", "AdminLog started on 2026-07-01 at 13:00:00"
    )
    connected = _event(dt.datetime(2026, 7, 1, 14, 0, 0), UID_A, "connected")
    disconnected = _event(dt.datetime(2026, 7, 1, 14, 40, 0), UID_A, "disconnected")

    # BD escrita antes del cambio: la hora del ADM se leyó como UTC.
    assert admstore.ingest(db, "zona.ADM", generation, [connected], zone=UTC) == 1
    assert admstore.last_state(db, UID_A, generation) == "connected"

    # Al reingerir a las 14:00 con Madrid (+02:00), el `connected` ya existe y
    # su `at` se corrige; el `disconnected` es la única fila nueva.
    assert admstore.ingest(db, "zona.ADM", generation, [connected, disconnected], zone=MADRID) == 1
    assert _count(db) == 2
    assert admstore.last_state(db, UID_A, generation) == "disconnected"
    assert admstore.online_uids(db, generation) == set()

    result = admstore.stats(db, UID_A, NOW)
    assert result["played_seconds_total"] == 2400  # 14:00 -> 14:40 en Madrid
    assert result["first_seen"] == "2026-07-01T12:00:00Z"
    assert result["last_seen"] == "2026-07-01T12:40:00Z"

    # Y reingerir con la misma zona no vuelve a tocar nada.
    assert admstore.ingest(db, "zona.ADM", generation, [connected, disconnected], zone=MADRID) == 0
    assert admstore.stats(db, UID_A, NOW)["played_seconds_total"] == 2400


def test_la_hora_repetida_no_colapsa_dos_eventos_distintos(db: Path):
    """NEON-R1 P1 #4/P1 #5: `fold=1` distingue el par conectado/desconectado."""
    generation = admstore.generation_of("fold.ADM", "AdminLog started on 2026-10-25 at 00:10:00")
    connected = _event(dt.datetime(2026, 10, 25, 2, 30, 0), UID_A, "connected")
    disconnected = _event(dt.datetime(2026, 10, 25, 2, 30, 0, fold=1), UID_A, "disconnected")

    assert admstore.ingest(db, "fold.ADM", generation, [connected, disconnected], zone=MADRID) == 2
    assert _count(db) == 2
    assert admstore.last_state(db, UID_A, generation) == "disconnected"
    assert admstore.stats(db, UID_A, NOW)["played_seconds_total"] == 3600


def test_la_clave_de_un_evento_sin_fold_sigue_siendo_la_vieja():
    """Solo `fold=1` añade un sufijo: las claves ya guardadas no cambian."""
    file = "viejo.ADM"
    at = dt.datetime(2026, 12, 10, 10, 0, 5)
    event = _event(at, UID_A, "connected")

    assert admstore._key(file, "connected", event) == _legacy_key(
        file, at, UID_A, "connected", event.text
    )
    folded = AdmEvent(at=at.replace(fold=1), name="Synth", uid=UID_A, kind="connected", text="connected")
    assert admstore._key(file, "connected", folded) != admstore._key(file, "connected", event)


def test_stats_names_first_last_and_coverage(stored, db: Path):
    alice = admstore.stats(db, UID_A, NOW)
    # Nombre más reciente primero (cambió a «AlicePrime» en la generación B).
    assert alice["names"] == ["AlicePrime", "Alice"]
    assert alice["first_seen"] == "2026-11-05T09:00:10Z"
    assert alice["last_seen"] == "2026-12-10T14:40:00Z"
    # coverage_since = primer evento ADM guardado (de cualquier jugador).
    assert alice["coverage_since"] == "2026-11-05T09:00:10Z"
    assert admstore.stats(db, UID_B, NOW)["names"] == ["Bob"]


def test_stats_of_unknown_uid_is_empty(db: Path):
    _ingest(db, GEN_A)
    result = admstore.stats(db, "uid-que-no-existe", NOW)
    assert result == {
        "connections_30d": 0,
        "played_seconds_30d": 0,
        "played_seconds_total": 0,
        "first_seen": None,
        "last_seen": None,
        "names": [],
        "coverage_since": "2026-12-10T10:00:05Z",  # el store sí tiene datos
    }
    # Sin tabla, la consulta no revienta y todo está vacío.
    empty = db.parent / "vacia.db"
    assert admstore.stats(empty, UID_A, NOW)["coverage_since"] is None


# -- última desconexión -------------------------------------------------------


def test_last_disconnect_with_position(stored, db: Path):
    assert admstore.last_disconnect(db, UID_A) == {
        "at": "2026-12-10T10:30:05Z",
        "pos": [110.0, 210.0, 5.0],
    }


def test_last_disconnect_without_position(stored, db: Path):
    # La línea de Bob en la generación B no trae `pos=`.
    assert admstore.last_disconnect(db, UID_B) == {"at": "2026-12-10T14:30:00Z", "pos": None}


def test_last_disconnect_none_when_never_disconnected(stored, db: Path):
    assert admstore.last_disconnect(db, UID_C) is None
    assert admstore.last_disconnect(db, "uid-que-no-existe") is None
