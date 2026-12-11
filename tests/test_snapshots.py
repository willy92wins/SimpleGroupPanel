"""Lectura de la foto guardada por el mod (SPEC-V3 §8, §13; SPEC-V2 §1.5).

Solo se prueba el lector `snapshots.read_saved`: fichero bueno (con y sin BOM),
foto ajena, foto inválida, fichero demasiado grande, fichero a medio escribir,
Steam64 con traversal, carpeta ausente y la garantía de que leer no toca nada
dentro del perfil del servidor.
"""

from __future__ import annotations

import codecs
import json
import logging
from pathlib import Path

from sgpanel import inventory
from sgpanel.sources import snapshots

from .conftest import STEAM64
from .fakemod import photo_inventory

OTHER_STEAM64 = "76561190000000002"
LOGGER = "sgpanel.sources.snapshots"


# -- utilidades -------------------------------------------------------------


def _snapshots_dir(profile: Path) -> Path:
    return profile / "SimpleGroup" / "admin" / "snapshots"


def _write_photo(
    profile: Path,
    *,
    steam64: str = STEAM64,
    data: dict | None = None,
    raw: bytes | None = None,
    bom: bool = False,
    directory: Path | None = None,
) -> Path:
    """Escribe una foto en el layout del mod y devuelve su ruta."""
    target_dir = directory if directory is not None else _snapshots_dir(profile)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{steam64}.json"
    if raw is None:
        raw = json.dumps(data if data is not None else photo_inventory(steam64)).encode("utf-8")
    if bom:
        raw = codecs.BOM_UTF8 + raw
    path.write_bytes(raw)
    return path


def _tree(root: Path) -> dict[str, tuple[int, int]]:
    """Estado observable del árbol: tamaño y mtime de cada entrada."""
    entries: dict[str, tuple[int, int]] = {}
    for path in sorted(root.rglob("*")):
        stat = path.stat()
        entries[str(path.relative_to(root))] = (stat.st_size, stat.st_mtime_ns)
    return entries


def _warnings(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOGGER and record.levelno == logging.WARNING
    ]


# -- lectura válida ---------------------------------------------------------


def test_reads_valid_saved_photo(tmp_path: Path, caplog) -> None:
    profile = tmp_path / "profile"
    _write_photo(profile)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        photo = snapshots.read_saved(profile, STEAM64)

    assert photo is not None
    expected = photo_inventory(STEAM64)
    count = inventory.validate_snapshot(expected)
    assert photo["_count"] == count == 6  # manos, 2 adjuntos y 3 objetos de carga
    assert photo["player"]["steam64"] == STEAM64
    assert {key: value for key, value in photo.items() if key != "_count"} == expected
    assert _warnings(caplog) == []


def test_accepts_utf8_bom(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    _write_photo(profile, bom=True)

    photo = snapshots.read_saved(profile, STEAM64)

    assert photo is not None
    assert photo["player"]["steam64"] == STEAM64
    assert photo["_count"] == inventory.validate_snapshot(photo_inventory(STEAM64))


def test_accepts_flat_profile_layout(tmp_path: Path) -> None:
    """Sin `SimpleGroup/` el mod usa `<profile>/admin` (como `adminqueue.admin_dir`)."""
    profile = tmp_path / "profile"
    _write_photo(profile, directory=profile / "admin" / "snapshots")

    photo = snapshots.read_saved(profile, STEAM64)

    assert photo is not None
    assert photo["player"]["steam64"] == STEAM64


# -- rechazos ---------------------------------------------------------------


def test_photo_of_another_player_is_refused(tmp_path: Path, caplog) -> None:
    profile = tmp_path / "profile"
    # Fichero con el nombre del jugador pedido, pero con la foto de otro.
    _write_photo(profile, steam64=STEAM64, data=photo_inventory(OTHER_STEAM64))

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert snapshots.read_saved(profile, STEAM64) is None

    assert any(OTHER_STEAM64 in message for message in _warnings(caplog))


def test_invalid_photo_is_refused(tmp_path: Path, caplog) -> None:
    profile = tmp_path / "profile"
    broken = photo_inventory(STEAM64)
    broken["taken_at_tick"] = -1  # `validate_snapshot` exige entero no negativo

    _write_photo(profile, data=broken)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert snapshots.read_saved(profile, STEAM64) is None

    assert any("inválido" in message for message in _warnings(caplog))


def test_missing_required_field_is_refused(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    broken = photo_inventory(STEAM64)
    del broken["hands"]

    _write_photo(profile, data=broken)

    assert snapshots.read_saved(profile, STEAM64) is None


def test_too_large_file_is_refused(tmp_path: Path, caplog) -> None:
    profile = tmp_path / "profile"
    raw = json.dumps(photo_inventory(STEAM64)).encode("utf-8")
    path = _write_photo(profile, raw=raw)
    before = path.stat()

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert snapshots.read_saved(profile, STEAM64, max_bytes=len(raw) - 1) is None

    assert any("bytes" in message for message in _warnings(caplog))
    # No se ha tocado el fichero al rechazarlo.
    assert path.stat().st_size == before.st_size
    # Y con el límite justo sí se lee.
    assert snapshots.read_saved(profile, STEAM64, max_bytes=len(raw)) is not None


def test_half_written_file_is_refused(tmp_path: Path, caplog) -> None:
    profile = tmp_path / "profile"
    raw = json.dumps(photo_inventory(STEAM64)).encode("utf-8")
    _write_photo(profile, raw=raw[: len(raw) // 2])

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert snapshots.read_saved(profile, STEAM64) is None

    assert any("a medio escribir" in message for message in _warnings(caplog))


def test_empty_file_is_refused(tmp_path: Path, caplog) -> None:
    profile = tmp_path / "profile"
    _write_photo(profile, raw=b"")

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert snapshots.read_saved(profile, STEAM64) is None

    assert any("vacío" in message for message in _warnings(caplog))


def test_non_utf8_file_is_refused(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    _write_photo(profile, raw=b"\xff\xfe\x00{\x00}\x00")

    assert snapshots.read_saved(profile, STEAM64) is None


def test_steam64_with_traversal_is_refused(tmp_path: Path, caplog) -> None:
    profile = tmp_path / "profile"
    # Foto perfectamente válida un directorio por encima de `snapshots/`: si el
    # lector no validase el Steam64 del nombre, la encontraría.
    _write_photo(profile, data=photo_inventory(STEAM64), directory=profile / "SimpleGroup" / "admin")

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert snapshots.read_saved(profile, f"../{STEAM64}") is None
        assert snapshots.read_saved(profile, "..") is None
        assert snapshots.read_saved(profile, f"snapshots/../{STEAM64}") is None
        assert snapshots.read_saved(profile, "") is None
        assert snapshots.read_saved(profile, f"{STEAM64}\x00") is None

    assert len(_warnings(caplog)) == 5
    assert all("inválido" in message for message in _warnings(caplog))


def test_missing_folder_is_refused(tmp_path: Path, caplog) -> None:
    profile = tmp_path / "perfil-que-no-existe"

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert snapshots.read_saved(profile, STEAM64) is None

    assert not profile.exists()
    assert len(_warnings(caplog)) == 1


def test_missing_snapshots_dir_is_refused(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    (profile / "SimpleGroup" / "admin").mkdir(parents=True)

    assert snapshots.read_saved(profile, STEAM64) is None
    # Leer no crea la carpeta que falta.
    assert not _snapshots_dir(profile).exists()


def test_no_profile_dir_configured_is_refused(caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert snapshots.read_saved(None, STEAM64) is None

    assert any("profile_dir" in message for message in _warnings(caplog))


# -- el lector no toca el perfil -------------------------------------------


def test_reader_writes_nothing_in_the_profile(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    _write_photo(profile)
    _write_photo(profile, steam64=OTHER_STEAM64, data=photo_inventory(OTHER_STEAM64))
    broken = photo_inventory(STEAM64)
    del broken["attachments"]
    (profile / "SimpleGroup" / "admin" / "inbox").mkdir()
    (profile / "SimpleGroup" / "admin" / "inbox" / "orden.json").write_bytes(b"{}")

    before = _tree(profile)
    results = [
        snapshots.read_saved(profile, STEAM64),
        snapshots.read_saved(profile, OTHER_STEAM64),
        snapshots.read_saved(profile, OTHER_STEAM64, max_bytes=1),
        snapshots.read_saved(profile, "76561190000000003"),
        snapshots.read_saved(profile, "../76561190000000001"),
        snapshots.read_saved(tmp_path / "sin-perfil", STEAM64),
    ]

    assert results[0] is not None and results[1] is not None
    assert results[2:] == [None, None, None, None]
    assert _tree(profile) == before
    assert not (tmp_path / "sin-perfil").exists()
