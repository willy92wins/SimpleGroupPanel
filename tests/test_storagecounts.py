"""Recuento de almacenes de SimpleGroup (BRIEF H7 §3): contrato, categorías, cruce."""

from __future__ import annotations

import json
from pathlib import Path

from sgpanel.sources import storagecounts
from sgpanel.sources.storagecounts import DEFAULT_CATEGORIES, OTHERS

GROUP = "grp_test_0001"
UNKNOWN = "grp_test_9999"


def _doc(**overrides) -> dict:
    doc = {
        "v": 1,
        "written_at": "2026-12-11T12:12:00Z",
        "scope": "furniture_limit",
        "scan_interval_s": 60,
        "groups": [
            {
                "group": GROUP,
                "scanned_at": "2026-12-11T12:12:00Z",
                "deployed_total": 5,
                "garden_total": 2,
                "deployed_by_type": {
                    "SeaChest": 1,
                    "Barrel_Green": 1,
                    "WoodenCrate": 1,
                    "SeaChest_Blue": 1,
                    "MediumTent": 1,
                },
                "garden_by_type": {"GardenPlot": 2},
                "vehicles_total": 1,
                "vehicles_by_type": {"OffroadHatchback": 1},
                "vehicles_unbound": 0,
                "campo_desconocido": "ignorado",
            }
        ],
    }
    doc.update(overrides)
    return doc


def _write(profile: Path, doc) -> Path:
    path = profile / "SimpleGroup" / "admin" / "storage_counts.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    return path


def test_missing_file_is_missing(tmp_path: Path):
    state = storagecounts.read_storage_counts(tmp_path)

    assert state.status == "missing"
    assert not state.readable
    meta = storagecounts.meta_json(state)
    assert meta == {"written_at": "", "scan_interval_s": None, "scope": "", "available": False}


def test_valid_file_parses_totals_and_metadata(tmp_path: Path):
    _write(tmp_path, _doc())

    state = storagecounts.read_storage_counts(tmp_path, known_groups={GROUP: "Nexo"})

    assert state.status == "ok"
    assert state.written_at == "2026-12-11T12:12:00Z"
    assert state.scan_interval_s == 60
    assert state.scope == "furniture_limit"
    group = state.groups[GROUP]
    assert group.deployed_total == 5
    assert group.garden_total == 2
    assert group.deployed_by_type["Barrel_Green"] == 1
    assert group.garden_by_type == {"GardenPlot": 2}
    assert group.vehicles_total == 1
    assert group.vehicles_by_type == {"OffroadHatchback": 1}
    assert group.vehicles_unbound == 0
    assert group.group_name == "Nexo" and group.known


def test_group_unknown_to_the_panel_is_kept_without_name(tmp_path: Path):
    _write(tmp_path, _doc(groups=[{"group": UNKNOWN, "deployed_total": 0}]))

    state = storagecounts.read_storage_counts(tmp_path, known_groups={GROUP: "Nexo"})

    assert state.status == "ok"
    assert state.groups[UNKNOWN].known is False
    assert state.groups[UNKNOWN].group_name == ""


def test_crosses_names_by_reading_groups_json_when_not_given(tmp_path: Path):
    import shutil

    fixtures = Path(__file__).resolve().parent / "fixtures"
    fixture_group = "grp_167104_167104_96732_000001"
    doc = _doc()
    doc["groups"][0]["group"] = fixture_group
    _write(tmp_path, doc)
    # Layout real: `SimpleGroup/groups.json`; el lector prefiere la carpeta anidada.
    (tmp_path / "SimpleGroup").mkdir(exist_ok=True)
    shutil.copy2(fixtures / "groups.json", tmp_path / "SimpleGroup" / "groups.json")

    state = storagecounts.read_storage_counts(tmp_path)

    assert state.groups[fixture_group].group_name == "Nexo"


def test_default_categories_and_others(tmp_path: Path):
    _write(tmp_path, _doc())

    state = storagecounts.read_storage_counts(tmp_path, known_groups={GROUP: "Nexo"})
    storage = storagecounts.group_json(state.groups[GROUP], DEFAULT_CATEGORIES)

    assert storage is not None
    assert storage["by_type"]["SeaChest_Blue"] == 1
    assert storage["by_category"] == {
        "Bidones": 1,
        "Cajas": 1,
        "Cofres": 2,
        OTHERS: 1,
    }
    # Cuadra con el total que aplica el límite del tier.
    assert sum(storage["by_category"].values()) == storage["deployed_total"]


def test_first_matching_category_wins():
    categories = {"Primero": ("*Crate*",), "Segundo": ("WoodenCrate",)}

    assert storagecounts.categorize({"WoodenCrate": 3}, categories) == {
        "Primero": 3,
        "Segundo": 0,
        OTHERS: 0,
    }


def test_categorize_keeps_zeroes_for_stable_shape():
    assert storagecounts.categorize({}, DEFAULT_CATEGORIES) == {
        "Bidones": 0,
        "Cajas": 0,
        "Cofres": 0,
        OTHERS: 0,
    }


def test_group_json_is_none_without_data():
    assert storagecounts.group_json(None) is None


def test_unsupported_version_is_rejected(tmp_path: Path):
    _write(tmp_path, _doc(v=2))

    state = storagecounts.read_storage_counts(tmp_path)

    assert state.status == "unreadable"
    assert "versión" in state.error


def test_wrong_scope_is_rejected(tmp_path: Path):
    _write(tmp_path, _doc(scope="all"))

    state = storagecounts.read_storage_counts(tmp_path)

    assert state.status == "unreadable"
    assert "scope" in state.error


def test_broken_json_is_unreadable_without_raising(tmp_path: Path):
    _write(tmp_path, '{"v":1,"groups":[')

    state = storagecounts.read_storage_counts(tmp_path)

    assert state.status == "unreadable"
    assert state.error


def test_malformed_entries_are_skipped_and_counts_sanitized(tmp_path: Path):
    _write(
        tmp_path,
        _doc(
            groups=[
                "no es un objeto",
                {"deployed_total": 1},  # sin group
                {
                    "group": GROUP,
                    "deployed_total": "3",
                    "deployed_by_type": {"Barrel_Green": "2", "SeaChest": -1, "": 4},
                },
            ]
        ),
    )

    state = storagecounts.read_storage_counts(tmp_path, known_groups={GROUP: "Nexo"})

    assert state.status == "ok"
    assert list(state.groups) == [GROUP]
    assert state.groups[GROUP].deployed_total == 3
    assert state.groups[GROUP].deployed_by_type == {"Barrel_Green": 2}
