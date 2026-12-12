"""Mapa V1.6 (SPEC §2): ejes, filtrado de coordenadas, imagen y endpoints."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from sgpanel.__main__ import main
from sgpanel.app import create_app
from sgpanel.auth import hash_password
from sgpanel.config import ConfigError, load_config
from sgpanel.sources import adm, mapdata
from sgpanel.sources import groups as groups_source
from sgpanel.sources.adm import AdmEvent
from sgpanel.sources.groups import Group, GroupsState

from .conftest import BE_GUID, FIXTURES, PLAYER_UID, STEAM64, FakeRconServer, logged_client, make_config, players_text

GSTATE = groups_source.read_groups(FIXTURES)
NEXO_ID = "grp_167104_167104_96732_000001"


def _latest_from_fixture() -> dict[str, AdmEvent]:
    events = adm.parse_adm((FIXTURES / "sample.ADM").read_text(encoding="utf-8"))
    latest: dict[str, AdmEvent] = {}
    for event in events:
        latest[event.uid] = event
    return latest


# -- transformación de ejes y campos --------------------------------------

def test_axis_transformation_flags_and_players(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    latest = _latest_from_fixture()
    now = latest[PLAYER_UID].at.timestamp() + 100.0

    result = mapdata.build_map(cfg, GSTATE, latest, set(), now=now)

    assert result["ok"] is True
    assert result["world_size"] == 15360
    assert result["has_image"] is False

    # groups.json: [x, altura, z] -> el segundo valor NO es z.
    flag = result["flags"][0]
    assert flag["group_id"] == NEXO_ID
    assert flag["name"] == "Nexo"
    assert flag["tier"] == 3
    assert flag["x"] == pytest.approx(12913.6787109375)
    assert flag["z"] == pytest.approx(9299.7041015625)
    assert flag["members"] == 1
    assert flag["online_members"] == 0

    by_name = {player["name"]: player for player in result["players"]}
    player = by_name["TestPlayerA"]
    # .ADM: pos=<x, z, altura> -> z es el SEGUNDO valor, no el tercero.
    assert player["x"] == pytest.approx(4319.0)
    assert player["z"] == pytest.approx(4915.0)
    assert player["z"] != pytest.approx(266.8)
    assert player["uid"] == PLAYER_UID
    assert player["steam64"] == STEAM64
    assert player["group_id"] == NEXO_ID
    assert player["event"] == "disconnected"
    assert player["age_seconds"] == pytest.approx(100.0)
    assert player["online"] is False

    # Jugador del ADM que no está en ningún grupo: sin Steam64 ni estado online.
    other = by_name["TestPlayerB"]
    assert other["steam64"] is None
    assert other["group_id"] is None
    assert other["online"] is None


def test_online_comes_from_rcon_guid(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    latest = _latest_from_fixture()

    result = mapdata.build_map(cfg, GSTATE, latest, {BE_GUID}, now=latest[PLAYER_UID].at.timestamp())

    assert result["flags"][0]["online_members"] == 1
    player = next(item for item in result["players"] if item["name"] == "TestPlayerA")
    assert player["online"] is True


def test_rcon_unknown_makes_online_null(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    latest = _latest_from_fixture()

    result = mapdata.build_map(cfg, GSTATE, latest, None, now=latest[PLAYER_UID].at.timestamp())

    assert result["flags"][0]["online_members"] is None
    assert all(player["online"] is None for player in result["players"])


def test_out_of_range_coordinates_are_discarded(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    groups = GroupsState(
        status="ok",
        groups=[
            Group(id="g1", name="Valido", leader_uid="", flag_position=[100.0, 5.0, 200.0]),
            Group(id="g2", name="X fuera", leader_uid="", flag_position=[20000.0, 5.0, 100.0]),
            Group(id="g3", name="Z negativa", leader_uid="", flag_position=[100.0, 5.0, -1.0]),
            Group(id="g4", name="Sin bandera", leader_uid="", flag_position=None),
        ],
    )
    at = dt.datetime(2026, 12, 3, 12, 0, 0)
    latest = {
        "uidA": AdmEvent(at=at, name="A", uid="uidA", kind="connected", text="", position=(100.0, 200.0, 5.0)),
        "uidB": AdmEvent(at=at, name="B", uid="uidB", kind="connected", text="", position=(100.0, 99999.0, 5.0)),
        "uidC": AdmEvent(at=at, name="C", uid="uidC", kind="connected", text="", position=(-3.0, 10.0, 5.0)),
        "uidD": AdmEvent(at=at, name="D", uid="uidD", kind="connected", text="", position=None),
        "uidE": AdmEvent(
            at=at, name="E", uid="uidE", kind="connected", text="", position=(float("nan"), 100.0, 5.0)
        ),
    }

    result = mapdata.build_map(cfg, groups, latest, set(), now=at.timestamp())

    assert [flag["name"] for flag in result["flags"]] == ["Valido"]
    assert [player["name"] for player in result["players"]] == ["A"]
    assert result["players"][0]["x"] == pytest.approx(100.0)
    assert result["players"][0]["z"] == pytest.approx(200.0)


def test_player_age_uses_the_adm_timezone(tmp_path: Path):
    """`age_seconds` se calcula con `[dayz] adm_timezone`, no con el huso de la máquina."""
    cfg = make_config(tmp_path, rcon_port=1)
    # Tokio (UTC+9) para que el resultado difiera del huso de la máquina de tests.
    cfg.dayz.adm_timezone = "Asia/Tokyo"
    zone = ZoneInfo("Asia/Tokyo")
    at = dt.datetime(2026, 12, 3, 12, 0, 0)  # hora de pared del .ADM
    now = at.replace(tzinfo=zone).timestamp() + 300.0
    latest = {
        "uidA": AdmEvent(at=at, name="A", uid="uidA", kind="connected", text="", position=(100.0, 200.0, 5.0))
    }

    result = mapdata.build_map(cfg, GroupsState(status="ok", groups=[]), latest, None, now=now)

    assert result["players"][0]["age_seconds"] == pytest.approx(300.0)


def test_unreadable_groups_leave_only_players(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    latest = _latest_from_fixture()
    result = mapdata.build_map(
        cfg, GroupsState(status="unreadable"), latest, None, now=latest[PLAYER_UID].at.timestamp()
    )
    assert result["flags"] == []
    assert len(result["players"]) == 2


# -- endpoints HTTP --------------------------------------------------------

def test_map_endpoints_require_session(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    with TestClient(create_app(cfg), base_url="https://testserver") as client:
        assert client.get("/api/map").status_code == 401
        assert client.get("/api/map/image").status_code == 401


def test_http_map_rcon_down_is_200_with_online_null(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    with logged_client(cfg) as client:
        response = client.get("/api/map")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["world_size"] == 15360
    assert all(player["online"] is None for player in body["players"])
    assert all(flag["online_members"] is None for flag in body["flags"])


def test_http_map_with_rcon_online(tmp_path: Path):
    with FakeRconServer(players_text=players_text((BE_GUID, "Dev"))) as fake:
        cfg = make_config(tmp_path, rcon_port=fake.port)
        with logged_client(cfg) as client:
            response = client.get("/api/map")
    assert response.status_code == 200
    body = response.json()
    assert body["flags"][0]["online_members"] == 1
    player = next(item for item in body["players"] if item["uid"] == PLAYER_UID)
    assert player["online"] is True


def test_map_image_404_when_not_configured(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    with logged_client(cfg) as client:
        assert client.get("/api/map/image").status_code == 404
        assert client.get("/api/map").json()["has_image"] is False


@pytest.mark.parametrize(
    ("name", "media_type"),
    [("mapa.png", "image/png"), ("mapa.jpg", "image/jpeg"), ("mapa.webp", "image/webp")],
)
def test_map_image_served_with_its_type(tmp_path: Path, name: str, media_type: str):
    image = tmp_path / name
    payload = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    image.write_bytes(payload)
    cfg = make_config(tmp_path, rcon_port=1)
    cfg.map.image = image

    with logged_client(cfg) as client:
        response = client.get("/api/map/image")
        assert client.get("/api/map").json()["has_image"] is True

    assert response.status_code == 200
    assert response.headers["content-type"] == media_type
    assert response.content == payload
    assert response.headers["cache-control"] == "private, max-age=300"


def test_map_image_disallowed_extension_404(tmp_path: Path):
    image = tmp_path / "mapa.tiff"
    image.write_bytes(b"II*\x00")
    cfg = make_config(tmp_path, rcon_port=1)
    cfg.map.image = image

    with logged_client(cfg) as client:
        assert client.get("/api/map/image").status_code == 404
        assert client.get("/api/map").json()["has_image"] is False


# -- configuración ---------------------------------------------------------

def _write_toml(tmp_path: Path, image: str, world_size: int = 15360) -> Path:
    path = tmp_path / "panel.toml"
    path.write_text(
        "\n".join(
            [
                "[server]",
                'bind = "127.0.0.1"',
                "port = 18443",
                f'data_dir = "{(tmp_path / "data").as_posix()}"',
                "",
                "[auth]",
                f'password_hash = "{hash_password("x-valid-password")}"',
                "",
                "[dayz]",
                f'profile_dir = "{FIXTURES.as_posix()}"',
                f'players_db = "{(FIXTURES / "players.db").as_posix()}"',
                "",
                "[rcon]",
                'password = "test-rcon-not-real"',
                "",
                "[map]",
                f"world_size = {world_size}",
                f'image = "{image}"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


def test_check_config_reports_missing_map_image(tmp_path: Path, capsys):
    path = _write_toml(tmp_path, "no-existe.png")
    assert main(["check-config", "--config", str(path)]) == 2
    err = capsys.readouterr().err
    assert "ERROR de configuración" in err
    assert "map.image" in err


def test_check_config_accepts_existing_map_image(tmp_path: Path, capsys):
    (tmp_path / "mapa.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    path = _write_toml(tmp_path, "mapa.png")
    assert main(["check-config", "--config", str(path)]) == 0
    assert "válida" in capsys.readouterr().out


def test_load_config_resolves_map_image_relative_to_panel_toml(tmp_path: Path):
    (tmp_path / "mapa.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    path = _write_toml(tmp_path, "mapa.png", world_size=12000)
    cfg = load_config(path)
    assert cfg.map.world_size == 12000
    assert cfg.map.image == (tmp_path / "mapa.png").resolve()
    cfg.validate()  # no lanza


def test_validate_rejects_non_positive_world_size(tmp_path: Path):
    path = _write_toml(tmp_path, "", world_size=0)
    cfg = load_config(path)
    with pytest.raises(ConfigError) as exc:
        cfg.validate()
    assert "map.world_size" in str(exc.value)


def test_default_map_config(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    assert cfg.map.world_size == 15360
    assert cfg.map.world_size_set is False
    assert cfg.map.image is None


def test_load_config_marks_an_explicit_world_size(tmp_path: Path):
    """BRIEF §3: solo la config que lo fija manda sobre el mundo del latido."""
    path = _write_toml(tmp_path, "", world_size=12000)
    cfg = load_config(path)
    assert cfg.map.world_size_set is True
    assert cfg.map.world_size == 12000


# -- tamaño del mundo según el latido (BRIEF §3) ----------------------------


@pytest.mark.parametrize(
    ("world", "expected"),
    [
        ("chernarusplus", 15360),
        ("enoch", 12800),
        ("namalsk", 12800),
        ("Livonia", 12800),
        ("dayzOffline.namalsk", 12800),
        ("  ENOCH ", 12800),
        ("sakhal", None),
        ("", None),
    ],
)
def test_world_size_table(world: str, expected: int | None):
    assert mapdata.world_size_for(world) == expected


def test_world_size_without_config_comes_from_the_world(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    size, warning = mapdata.resolve_world_size(cfg, "namalsk")
    assert size == 12800 and warning == ""


def test_unknown_world_without_config_warns(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    size, warning = mapdata.resolve_world_size(cfg, "sakhal")
    assert size == 15360
    assert warning == "configura [map] world_size para el mundo sakhal"


def test_config_world_size_wins(tmp_path: Path):
    cfg = make_config(tmp_path, rcon_port=1)
    cfg.map.world_size = 10000
    # Sin `world_size_set` (como una config sin la clave) manda el mundo.
    assert mapdata.resolve_world_size(cfg, "namalsk") == (12800, "")
    cfg.map.world_size_set = True
    assert mapdata.resolve_world_size(cfg, "namalsk") == (10000, "")


def test_namalsk_drops_coordinates_out_of_its_world(tmp_path: Path):
    """En Namalsk (12800) una posición de Chernarus se descarta como fuera de rango."""
    cfg = make_config(tmp_path, rcon_port=1)
    latest = _latest_from_fixture()

    in_chernarus = mapdata.build_map(cfg, GSTATE, latest, set(), world="chernarusplus")
    in_namalsk = mapdata.build_map(cfg, GSTATE, latest, set(), world="namalsk")

    assert in_chernarus["world_size"] == 15360
    assert in_namalsk["world_size"] == 12800
    # La bandera del fixture está en x=12913: cabe en Chernarus y no en Namalsk.
    assert in_chernarus["flags"]
    assert in_namalsk["flags"] == []

    assert cfg.map.image is None
