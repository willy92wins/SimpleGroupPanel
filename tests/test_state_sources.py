"""Prioridad de fuentes en `Panel.build_state` (BRIEF §2) y tamaño del mundo (§3).

`players.json` fresco manda sobre RCon para conectados; RCon manda sin los
ficheros; el latido (`identities`) evita que `counts.online` se quede en 0
cuando RCon falla; `identities.json` pone nombre y Steam64 a los personajes que
SimpleGroup no conoce.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sgpanel import identity
from sgpanel.app import Panel
from sgpanel.config import MapConfig
from sgpanel.identity import steam64_to_uid

from .conftest import BE_GUID, FIXTURES, PLAYER_UID, STEAM64, FakeRconServer, make_config, players_text

SL_FIXTURES = FIXTURES / "sl"
OTHER_STEAM64 = "76561190000000002"


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _profile(
    tmp_path: Path,
    *,
    groups: bool = True,
    adm: bool = True,
    sl: bool = True,
    identities_file: bool = True,
    world: str = "chernarusplus",
    identities: int | None = 5,
    players_online: list[str] | None = None,
) -> Path:
    """Perfil de DayZ en `tmp` con las piezas que lee `build_state`."""
    profile = tmp_path / "profiles"
    profile.mkdir(parents=True, exist_ok=True)
    if groups:
        shutil.copy(FIXTURES / "groups.json", profile / "groups.json")
    if adm:
        shutil.copy(FIXTURES / "sample.ADM", profile / "sample.ADM")
    if sl or identities_file or world or identities is not None:
        folder = profile / "StorageLogger"
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        (folder / "status.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "state": "running",
                    "seq": 12,
                    "ts_utc": _iso(now - timedelta(seconds=2)),
                    "uptime_s": 900,
                    "fps_avg": 57.5,
                    "fps_min": 39.0,
                    "players": len(players_online or []),
                    "identities": identities,
                    "world": world,
                    "interval_s": 10,
                }
            ),
            encoding="utf-8",
        )
        if sl:
            doc = json.loads((SL_FIXTURES / "players.json").read_text(encoding="utf-8"))
            doc["ts_utc"] = _iso(now - timedelta(seconds=3))
            if players_online is not None:
                doc["players"] = [
                    item for item in doc["players"] if item["steam64"] in players_online
                ]
            (folder / "players.json").write_text(json.dumps(doc), encoding="utf-8")
        if identities_file:
            ident = json.loads((SL_FIXTURES / "identities.json").read_text(encoding="utf-8"))
            (folder / "identities.json").write_text(json.dumps(ident), encoding="utf-8")
    return profile


def _panel(cfg) -> Panel:
    return Panel(cfg)


def _player(state: dict, steam64: str) -> dict | None:
    return next((item for item in state["players"] if item["steam64"] == steam64), None)


# -- §2: jugadores desde StorageLogger --------------------------------------


def test_players_json_wins_over_rcon_for_online_count_and_position(tmp_path: Path) -> None:
    profile = _profile(tmp_path, players_online=[STEAM64, OTHER_STEAM64])
    # RCon contesta, pero no ve a nadie (el fallo real: «0 jugadores»).
    with FakeRconServer(players_text="") as server:
        cfg = make_config(tmp_path, rcon_port=server.port, profile_dir=profile)
        state = _panel(cfg).build_state()

    assert state["counts"]["online"] == 2
    assert state["health"]["online_source"] == "slplayers"
    assert state["health"]["slplayers"] == {
        "status": "ok",
        "players": 2,
        "identities": 3,
    }
    assert state["health"]["rcon"]["ok"] is True

    dev = _player(state, STEAM64)
    assert dev is not None and dev["online"] is True
    assert dev["position"] == [7500.1, 250.2, 8100.3]  # [x, altura, z] del mod
    brujo = _player(state, OTHER_STEAM64)
    assert brujo is not None and brujo["online"] is True
    assert brujo["name"] == 'Contrabandista "El Rápido"'
    # `alive: false` del mod manda sobre la fila de `players.db`.
    assert brujo["dead"] is True
    assert dev["dead"] is False


def test_without_the_files_rcon_is_authoritative(tmp_path: Path) -> None:
    profile = _profile(tmp_path, sl=False, identities=None)
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as server:
        cfg = make_config(tmp_path, rcon_port=server.port, profile_dir=profile)
        state = _panel(cfg).build_state()

    assert state["health"]["slplayers"]["status"] == "missing"
    assert state["health"]["online_source"] == "rcon"
    assert state["counts"]["online"] == 1
    dev = _player(state, STEAM64)
    assert dev is not None and dev["online"] is True


def test_without_the_files_and_rcon_down_online_comes_from_the_heartbeat(tmp_path: Path) -> None:
    """`counts.online` no se queda en 0: sale de `identities` del latido."""
    profile = _profile(tmp_path, sl=False, identities=7)
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=profile)
    state = _panel(cfg).build_state()

    assert state["health"]["rcon"]["ok"] is False
    assert state["health"]["rcon"]["error"], "el error de RCon no se come en silencio"
    assert state["health"]["slplayers"]["status"] == "missing"
    assert state["health"]["online_source"] == "heartbeat"
    assert state["counts"]["online"] == 7
    # Ningún jugador concreto se marca en línea: queda «sin confirmar».
    assert all(item["online"] is False for item in state["players"])
    assert "sin confirmar" in state["health"]["identities"]["text"]


def test_rcon_saying_zero_players_falls_back_to_the_heartbeat(tmp_path: Path) -> None:
    """El fallo real: RCon contesta «0 jugadores» con 30-40 conectados.

    Sin `players.json` el total sale del latido y ningún jugador concreto se da
    por conectado («sin confirmar»); no se publica «RCon correcto, 0 jugadores».
    """
    profile = _profile(tmp_path, sl=False, identities=34)
    with FakeRconServer(players_text="") as server:
        cfg = make_config(tmp_path, rcon_port=server.port, profile_dir=profile)
        state = _panel(cfg).build_state()

    health = state["health"]
    assert health["rcon"]["ok"] is True and health["rcon"]["players"] == 0
    assert health["online_source"] == "heartbeat"
    assert state["counts"]["online"] == 34
    assert all(item["online"] is False for item in state["players"])
    assert "sin confirmar" in health["identities"]["text"]


def test_rcon_error_never_becomes_zero_players_silently(tmp_path: Path) -> None:
    profile = _profile(tmp_path, sl=False, identities=3)
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=profile)
    state = _panel(cfg).build_state()

    health = state["health"]
    assert health["rcon"] == {"ok": False, "error": health["rcon"]["error"], "players": 0}
    assert "RCon" in health["rcon"]["error"]
    assert health["online_source"] == "heartbeat"
    assert state["counts"]["online"] == 3


def test_identities_give_steam64_and_name_without_simplegroup(tmp_path: Path) -> None:
    """Un servidor sin SimpleGroup deja de tener personajes sin identificar."""
    profile = _profile(tmp_path, groups=False, sl=False, identities=None)
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=profile)
    state = _panel(cfg).build_state()

    entry = _player(state, STEAM64)
    assert entry is not None, "el Steam64 tiene que salir de identities.json"
    assert entry["uid"] == PLAYER_UID
    assert entry["name"] == "Dev"  # identities.json gana al ADM
    assert entry["group_id"] == ""


def test_identities_come_before_the_adm_for_the_name(tmp_path: Path) -> None:
    profile = _profile(tmp_path, groups=False, sl=False, identities=None)
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=profile)
    state = _panel(cfg).build_state()

    dev = _player(state, STEAM64)
    assert dev is not None
    # El .ADM del fixture llama al personaje de otra forma; manda identities.json.
    assert dev["name"] == "Dev"
    assert dev["last_event"] is not None


@pytest.mark.parametrize(
    ("zone", "at"),
    [("Europe/Madrid", "2026-12-03T17:31:18Z"), ("America/New_York", "2026-12-03T23:31:18Z")],
)
def test_last_event_is_an_instant_and_not_the_server_wall_clock(tmp_path: Path, zone: str, at: str) -> None:
    """El `.ADM` escribe la hora local del servidor (18:31:18) sin decir su zona.

    Si sale tal cual, el navegador no puede pasarla a la hora de quien mira: sale en UTC
    con `Z`, leída con `[dayz] adm_timezone`, como el resto de las horas del contrato.
    """
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=_profile(tmp_path, sl=False))
    cfg.dayz.adm_timezone = zone
    dev = _player(_panel(cfg).build_state(), STEAM64)
    assert dev is not None
    assert dev["last_event"]["kind"] == "disconnected"
    assert dev["last_event"]["at"] == at


# -- §3: tamaño del mundo ---------------------------------------------------


@pytest.mark.parametrize(
    ("world", "expected"),
    [("chernarusplus", 15360), ("enoch", 12800), ("namalsk", 12800)],
)
def test_world_size_comes_from_the_heartbeat_world(
    tmp_path: Path, world: str, expected: int
) -> None:
    profile = _profile(tmp_path, sl=False, world=world, identities=0)
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=profile)
    state = _panel(cfg).build_state()

    assert state["health"]["map"] == {"world_size": expected, "world": world, "warning": ""}


def test_unknown_world_keeps_the_default_and_warns(tmp_path: Path) -> None:
    profile = _profile(tmp_path, sl=False, world="sakhal", identities=0)
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=profile)
    state = _panel(cfg).build_state()

    health = state["health"]["map"]
    assert health["world_size"] == 15360
    assert "world_size" in health["warning"]
    assert "sakhal" in health["warning"]


def test_world_size_from_the_config_wins_over_the_world(tmp_path: Path) -> None:
    profile = _profile(tmp_path, sl=False, world="namalsk", identities=0)
    cfg = make_config(tmp_path, rcon_port=1, profile_dir=profile)
    cfg.map = MapConfig(world_size=13000, world_size_set=True)
    state = _panel(cfg).build_state()

    assert state["health"]["map"]["world_size"] == 13000
    assert state["health"]["map"]["warning"] == ""


def test_uid_of_the_fixture_is_the_one_from_the_contract() -> None:
    # El fixture de identidades y el de players.db hablan del mismo personaje.
    assert steam64_to_uid(STEAM64) == PLAYER_UID


# -- tiempo conectado -----------------------------------------------------------


def test_online_since_comes_from_players_json_and_orders_by_time(tmp_path: Path) -> None:
    profile = _profile(tmp_path, players_online=[STEAM64, OTHER_STEAM64])
    with FakeRconServer(players_text="") as server:
        cfg = make_config(tmp_path, rcon_port=server.port, profile_dir=profile)
        state = _panel(cfg).build_state()

    dev = _player(state, STEAM64)
    brujo = _player(state, OTHER_STEAM64)
    # `connected_utc` del fixture del mod, tal cual.
    assert dev["online_since"] == "2026-12-12T09:41:10Z"
    assert brujo["online_since"] == "2026-12-12T09:58:02Z"
    # Conectados primero y, entre ellos, de más a menos tiempo en el servidor.
    order = [item["steam64"] for item in state["players"]]
    assert order[:2] == [STEAM64, OTHER_STEAM64]
    assert all(item["online_since"] is None for item in state["players"] if not item["online"])


def test_online_without_connected_utc_goes_after_the_timed_ones(tmp_path: Path) -> None:
    profile = _profile(tmp_path, players_online=[STEAM64, OTHER_STEAM64])
    path = profile / "StorageLogger" / "players.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    for item in doc["players"]:
        if item["steam64"] == STEAM64:
            item["connected_utc"] = ""
    path.write_text(json.dumps(doc), encoding="utf-8")
    with FakeRconServer(players_text="") as server:
        cfg = make_config(tmp_path, rcon_port=server.port, profile_dir=profile)
        state = _panel(cfg).build_state()

    assert _player(state, STEAM64)["online"] is True
    assert _player(state, STEAM64)["online_since"] is None
    order = [item["steam64"] for item in state["players"]]
    assert order[:2] == [OTHER_STEAM64, STEAM64]


def test_online_since_falls_back_to_the_adm_when_going_by_rcon(tmp_path: Path) -> None:
    from sgpanel.sources import adm, admstore

    profile = _profile(tmp_path, sl=False, adm=False, identities=None)
    header = "AdminLog started on 2026-12-03 at 18:22:22"
    text = (
        header + "\n"
        f'18:23:57 | Player "Dev" (id={PLAYER_UID} pos=<13387.8, 5864.0, 5.6>) is connected\n'
    )
    (profile / "live.ADM").write_text(text, encoding="utf-8")
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as server:
        cfg = make_config(tmp_path, rcon_port=server.port, profile_dir=profile)
        zone = adm.zone_for(cfg)
        events = adm.parse_adm(text, zone)
        admstore.ingest(
            cfg.db_path, "live.ADM", admstore.generation_of("live.ADM", header), events, zone=zone
        )
        state = _panel(cfg).build_state()

    dev = _player(state, STEAM64)
    assert dev is not None and dev["online"] is True
    expected = datetime.fromtimestamp(adm.to_epoch(events[0].at, zone), timezone.utc)
    assert dev["online_since"] == _iso(expected)


# -- lo que cuesta un servidor grande ----------------------------------------


@pytest.fixture
def hashes(monkeypatch) -> list[str]:
    """Los Steam64 de los que se calcula el UID: es lo caro de cruzar identidades."""
    asked: list[str] = []
    monkeypatch.setattr(identity, "steam64_to_uid", lambda steam: asked.append(steam) or steam64_to_uid(steam))
    return asked


def test_el_estado_no_recorre_los_miembros_por_cada_personaje(tmp_path, hashes):
    """Con 300 jugadores en grupos y 1.500 personajes tardaba segundo y medio, en la máquina del juego."""
    db = tmp_path / "players.db"
    shutil.copy(FIXTURES / "players.db", db)
    panel = Panel(make_config(tmp_path, profile_dir=_profile(tmp_path), players_db=db))
    panel.build_state()  # La primera lee además el registro entero.
    hashes.clear()
    before = panel.build_state()
    few = len(hashes)
    strangers = [steam64_to_uid(f"765611900000001{n:02d}") for n in range(40)]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executemany("INSERT INTO Players (Alive, UID) VALUES (1, ?)", [(uid,) for uid in strangers])

    hashes.clear()
    after = panel.build_state()

    assert len(after["players"]) == len(before["players"]) + 40
    assert len(hashes) == few


def test_las_lineas_de_quien_no_tiene_grupo_no_recorren_los_miembros(tmp_path, hashes):
    """Un registro de 30 MB tarda minutos en leerse si cada línea suya repasa todos los grupos."""
    panel = Panel(make_config(tmp_path, profile_dir=_profile(tmp_path)))
    uid = steam64_to_uid("76561190000000199")
    lines = [
        (datetime(2026, 12, 25, 10, 0, n), f'10:00:{n:02d} | Player "Alguien" (id={uid} pos=<1.0, 2.0, 3.0>) is connected')
        for n in range(30)
    ]
    hashes.clear()
    panel._feed_serverlog(lines[:1])
    one = len(hashes)

    hashes.clear()
    panel._feed_serverlog(lines)

    assert [event.uid for event in panel.serverlog._events].count(uid) == 30
    assert len(hashes) == one
