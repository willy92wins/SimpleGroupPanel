"""vehicles.json y config.json (SPEC §4.2)."""

from __future__ import annotations

import json
from pathlib import Path

from sgpanel.sources import vehicles

from .conftest import FIXTURES


def test_vehicles_fixture_counts():
    state = vehicles.read_vehicles(FIXTURES / "vehicles.json")
    assert state.status == "ok"
    assert state.counts == {"grp_167104_167104_96732_000001": 4}


def test_vehicles_missing(tmp_path: Path):
    state = vehicles.read_vehicles(tmp_path / "nope.json")
    assert state.status == "missing"
    assert state.counts == {}


def test_vehicles_invalid(tmp_path: Path):
    path = tmp_path / "vehicles.json"
    path.write_text("{not json")
    state = vehicles.read_vehicles(path)
    assert state.status == "unreadable"


def test_vehicles_ignores_empty_entries(tmp_path: Path):
    path = tmp_path / "vehicles.json"
    path.write_text(json.dumps({"m_Version": 1, "m_Queues": [{"m_GroupID": "g1", "m_Vehicles": ["a", ""]}]}))
    assert vehicles.read_vehicles(path).counts == {"g1": 1}
