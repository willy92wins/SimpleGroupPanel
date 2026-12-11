"""v3ingest: productor persistente del ADM e identidad (SPEC-V3 §9).

Reloj y ficheros inyectados: no hay red, ni ``time.sleep``, ni el reloj real
salvo para el ``mtime`` que se fija con ``os.utime``. Steam64 sintéticos.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sqlite3
from pathlib import Path

from sgpanel import identity, identitymap, v3ingest
from sgpanel.config import Config, DayzConfig
from sgpanel.sources import adm, admstore

from .conftest import FIXTURES

STEAM_A = "76561190000000001"  # el de tests/fixtures/groups.json
STEAM_B = "76561190000000002"
STEAM_C = "76561190000000003"
STEAM_D = "76561190000000004"

UID_A = "WZp_byq7TJ985mzZG0hKuPk86Hve32JiIAxUJDAAmQE="
UID_B = "JL2qQ5PYSSI7tCs28PtW5a3amGbqF4Oam2oiye4sQXc="

HEADER = "AdminLog started on 2026-12-03 at 18:00:00"
T = dt.datetime(2026, 12, 3, 18, 0, 0, tzinfo=dt.timezone.utc).timestamp()


def _cfg(profile: Path) -> Config:
    cfg = Config()
    cfg.dayz = DayzConfig(profile_dir=profile, adm_glob="*.ADM")
    return cfg


def _write_adm(path: Path, header: str, lines: list[str], mtime: float) -> None:
    body = "******************************************************************************\n"
    body += header + "\n"
    body += "\n".join(lines) + "\n"
    path.write_text(body, encoding="utf-8")
    os.utime(path, (mtime, mtime))


def _connected(uid: str = UID_A, name: str = "PlayerA", pos: str = "1.0, 2.0, 3.0") -> str:
    return f'18:05:00 | Player "{name}" (id={uid} pos=<{pos}>) is connected'


def _disconnected(uid: str = UID_A, name: str = "PlayerA", pos: str = "4.0, 5.0, 6.0") -> str:
    return f'18:20:00 | Player "{name}" (id={uid} pos=<{pos}>) has been disconnected'


def _count(db: Path, sql: str = "SELECT COUNT(*) FROM adm_events") -> int:
    conn = sqlite3.connect(str(db))
    try:
        return int(conn.execute(sql).fetchone()[0])
    finally:
        conn.close()


DISCONNECTED_AGAIN = f'18:40:00 | Player "PlayerA" (id={UID_A} pos=<7.0, 8.0, 9.0>) has been disconnected'


def test_ingest_cycle_persists_only_the_new_batch(tmp_path: Path):
    profile = tmp_path / "profile"
    profile.mkdir()
    db = tmp_path / "panel.db"
    nonzero = '18:10:00 | Player "PlayerA" (id=' + UID_A + ") performed EmoteWave"
    _write_adm(
        profile / "server.ADM",
        HEADER,
        [_connected(), nonzero, _disconnected()],
        T,
    )
    tailer = adm.AdmTailer(profile, "*.ADM", None)
    cfg = _cfg(profile)
    now = T + 60

    first = v3ingest.ingest_cycle(cfg, db, tailer, now)
    assert first["status"] == "ok" and first["reason"] == ""
    assert first["file"] == "server.ADM"
    assert first["header"] == HEADER
    assert first["generation"] == admstore.generation_of("server.ADM", HEADER)
    # Solo connected/disconnected: la acción no entra en el lote.
    assert (first["new_events"], first["inserted"]) == (2, 2)

    # Reenviar el mismo estado no duplica: el tailer no trae lote nuevo.
    second = v3ingest.ingest_cycle(cfg, db, tailer, now)
    assert (second["new_events"], second["inserted"]) == (0, 0)
    assert _count(db) == 2

    with (profile / "server.ADM").open("a", encoding="utf-8") as handle:
        handle.write(DISCONNECTED_AGAIN + "\n")
    os.utime(profile / "server.ADM", (now, now))

    third = v3ingest.ingest_cycle(cfg, db, tailer, now + 30)
    assert third["generation"] == first["generation"]
    assert (third["new_events"], third["inserted"]) == (1, 1)
    assert _count(db) == 3
    # La posición viaja con el evento hasta la fila persistida.
    last = admstore.last_disconnect(db, UID_A)
    assert last is not None and last["pos"] == [7.0, 8.0, 9.0]


def test_ingest_cycle_stores_the_adm_hour_in_the_configured_zone(tmp_path: Path):
    """`[dayz] adm_timezone` manda: la hora del ADM es local del servidor."""
    profile = tmp_path / "profile"
    profile.mkdir()
    db = tmp_path / "panel.db"
    cfg = _cfg(profile)
    # Tokio (UTC+9) para que el resultado no coincida con el huso de la máquina.
    cfg.dayz.adm_timezone = "Asia/Tokyo"
    _write_adm(profile / "server.ADM", HEADER, [_connected()], T)
    tailer = adm.AdmTailer(profile, "*.ADM", None, zone=adm.zone_from_spec("Asia/Tokyo"))

    result = v3ingest.ingest_cycle(cfg, db, tailer, T + 120)
    assert result["status"] == "ok" and result["inserted"] == 1

    # 18:05 escrito por DayZ en Tokio = 09:05 UTC. Con la interpretación vieja
    # (UTC) sería 18:05Z y con la local de la máquina, otra: manda la config.
    assert admstore.stats(db, UID_A, T + 120)["coverage_since"] == "2026-12-03T09:05:00Z"


def test_new_adm_file_starts_a_new_generation(tmp_path: Path):
    profile = tmp_path / "profile"
    profile.mkdir()
    db = tmp_path / "panel.db"
    cfg = _cfg(profile)
    _write_adm(profile / "dayz_1.ADM", HEADER, [_connected()], T)
    tailer = adm.AdmTailer(profile, "*.ADM", None)

    first = v3ingest.ingest_cycle(cfg, db, tailer, T + 60)
    assert first["status"] == "ok" and first["inserted"] == 1

    # El servidor reinicia: fichero nuevo (más reciente) con otra cabecera.
    header2 = "AdminLog started on 2026-12-04 at 09:30:00"
    _write_adm(
        profile / "dayz_2.ADM",
        header2,
        [_connected(uid=UID_B, name="PlayerB")],
        T + 120,
    )
    second = v3ingest.ingest_cycle(cfg, db, tailer, T + 180)
    assert second["status"] == "ok"
    assert second["file"] == "dayz_2.ADM"
    assert second["header"] == header2
    assert second["generation"] != first["generation"]
    assert second["inserted"] == 1
    # Las filas de la generación anterior no se tocan.
    assert _count(db) == 2
    assert admstore.last_state(db, UID_A, first["generation"]) == "connected"
    assert admstore.last_state(db, UID_B, second["generation"]) == "connected"


def test_missing_source_is_not_a_disconnect(tmp_path: Path):
    profile = tmp_path / "profile"
    profile.mkdir()
    db = tmp_path / "panel.db"
    cfg = _cfg(profile)
    path = profile / "server.ADM"
    _write_adm(path, HEADER, [_connected()], T)
    tailer = adm.AdmTailer(profile, "*.ADM", None)

    first = v3ingest.ingest_cycle(cfg, db, tailer, T + 60)
    assert first["status"] == "ok" and first["inserted"] == 1

    path.unlink()
    gone = v3ingest.ingest_cycle(cfg, db, tailer, T + 120)
    assert gone["status"] == "missing"
    assert gone["reason"]  # con motivo
    assert (gone["new_events"], gone["inserted"]) == (0, 0)
    # «Fuente caída» no es «desconectado»: el último estado conocido se queda.
    assert _count(db) == 1
    assert admstore.last_state(db, UID_A, first["generation"]) == "connected"
    assert admstore.last_disconnect(db, UID_A) is None


def test_quiet_adm_is_reported_stale_but_keeps_events(tmp_path: Path):
    profile = tmp_path / "profile"
    profile.mkdir()
    db = tmp_path / "panel.db"
    cfg = _cfg(profile)
    _write_adm(profile / "server.ADM", HEADER, [_connected()], T)
    tailer = adm.AdmTailer(profile, "*.ADM", None)

    # El evento `connected` de las 18:05 es la marca más reciente de la fuente.
    event_at = T + 300
    fresh = v3ingest.ingest_cycle(cfg, db, tailer, event_at + 60)
    assert fresh["status"] == "ok" and fresh["inserted"] == 1

    late = event_at + v3ingest.STALE_AFTER_SECONDS + 1
    stale = v3ingest.ingest_cycle(cfg, db, tailer, late)
    assert stale["status"] == "stale"
    assert "sin actividad" in stale["reason"]
    assert stale["inserted"] == 0
    assert _count(db) == 1  # nada perdido ni inventado


def _make_identity_sources(profile: Path, db: Path) -> None:
    nested = profile / "SimpleGroup"
    (nested / "admin" / "snapshots").mkdir(parents=True)
    shutil.copy2(FIXTURES / "groups.json", nested / "groups.json")
    (nested / "admin" / "snapshots" / f"{STEAM_C}.json").write_text("{}", encoding="utf-8")
    (nested / "admin" / "snapshots" / "no-es-un-steam64.json").write_text("{}", encoding="utf-8")

    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(
            "CREATE TABLE users (steam64 TEXT PRIMARY KEY);"
            "CREATE TABLE events (uid TEXT NOT NULL DEFAULT '');"
        )
        conn.execute("INSERT INTO users (steam64) VALUES (?)", (STEAM_B,))
        conn.execute("INSERT INTO events (uid) VALUES (?)", (STEAM_D,))
        conn.execute("INSERT INTO events (uid) VALUES (?)", ("no-es-un-steam64",))
        conn.commit()
    finally:
        conn.close()


def test_feed_identity_from_every_source(tmp_path: Path):
    profile = tmp_path / "profile"
    profile.mkdir()
    db = tmp_path / "panel.db"
    _make_identity_sources(profile, db)
    cfg = _cfg(profile)

    assert v3ingest.feed_identity(cfg, db, T) == 4

    sources = {}
    conn = sqlite3.connect(str(db))
    try:
        for steam64 in (STEAM_A, STEAM_B, STEAM_C, STEAM_D):
            uid = identity.steam64_to_uid(steam64)
            assert identitymap.steam64_for(db, uid) == steam64
            sources[steam64] = conn.execute(
                "SELECT source FROM uid_map WHERE uid = ?", (uid,)
            ).fetchone()[0]
        total = conn.execute("SELECT COUNT(*) FROM uid_map").fetchone()[0]
    finally:
        conn.close()
    assert sources == {
        STEAM_A: "group",
        STEAM_B: "user",
        STEAM_C: "snapshot",
        STEAM_D: "event",
    }
    assert total == 4
    # Idempotente: repetir no duplica ni cambia el recuento devuelto.
    assert v3ingest.feed_identity(cfg, db, T + 3600) == 4


def test_feed_identity_without_profile_is_a_noop(tmp_path: Path):
    cfg = Config()
    cfg.dayz = DayzConfig(profile_dir=None)
    db = tmp_path / "panel.db"
    assert v3ingest.feed_identity(cfg, db, T) == 0
    assert not db.exists()  # no se crea una BD vacía por mirar fuentes que no hay
