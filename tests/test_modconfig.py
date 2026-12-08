"""config.json del mod en solo lectura (SPEC §4.2)."""

from __future__ import annotations

from pathlib import Path

from sgpanel.sources import modconfig

from .conftest import FIXTURES


def test_modconfig_fixture_relevant_fields():
    config = modconfig.read_mod_config(FIXTURES / "config.json")
    assert config["available"] is True
    assert config["m_MaxGroupSize"] == 6
    assert config["m_TierDeployLimits"] == [8, 12, 16]
    assert config["m_BuildRadiusMeters"] == 30
    assert config["m_TerritoryRadiusMeters"] == 500
    assert config["m_ValidationTickSeconds"] == 60
    assert config["hot_reload"] is False
    assert "reiniciar" in config["note"]


def test_modconfig_missing(tmp_path: Path):
    config = modconfig.read_mod_config(tmp_path / "config.json")
    assert config["available"] is False
    assert config["hot_reload"] is False


def test_modconfig_invalid(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text("[1, 2, 3]")
    assert modconfig.read_mod_config(path)["available"] is False


def test_modconfig_keeps_only_known_fields():
    parsed = modconfig.parse_mod_config({"m_MaxGroupSize": 8, "m_Unknown": 1})
    assert parsed["m_MaxGroupSize"] == 8
    assert "m_Unknown" not in parsed
