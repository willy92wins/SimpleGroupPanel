"""Regression tests for the types.xml catalog's limited sorted results."""
from types import SimpleNamespace
import xml.etree.ElementTree as ET

from sgpanel.typesxml import clear_cache, list_classes


def _cfg(path):
    return SimpleNamespace(dayz=SimpleNamespace(types_xml=path))


def _xml(path, *names):
    root = ET.Element("types")
    for name in names:
        ET.SubElement(root, "type", {"name": name})
    ET.ElementTree(root).write(path, encoding="utf-8")


def test_first_spelling_sorted_results_and_totals_across_files(tmp_path):
    clear_cache()
    _xml(tmp_path / "a.xml", "Zulu", "Straße", "Apple", "apricot")
    _xml(tmp_path / "b.xml", "STRASSE", "aPPLE", "zEBRA")
    cfg = _cfg(tmp_path / "*.xml")
    expected = ["Apple", "apricot", "Straße", "zEBRA", "Zulu"]
    for limit in (-1, 0, 1, 2, 10, 500, 700):
        assert list_classes(cfg, limit=limit) == {
            "available": True, "classes": expected[:max(0, limit)],
            "total": 5, "skipped": 0, "files": 2,
        }
    assert list_classes(cfg, query=" STRASSE ", limit=1)["classes"] == ["Straße"]
    assert list_classes(cfg, query=" missing ", limit=0)["total"] == 0


def test_limit_500_does_not_reduce_total(tmp_path):
    clear_cache()
    path = tmp_path / "types.xml"
    _xml(path, *(f"item{n:03}" for n in range(600, 0, -1)))
    out = list_classes(_cfg(path), limit=1000)
    assert out["total"] == 600
    assert out["classes"] == [f"item{n:03}" for n in range(1, 501)]


def test_valid_file_changes_are_visible_with_warm_cache(tmp_path):
    clear_cache()
    path = tmp_path / "types.xml"
    cfg = _cfg(path)
    assert list_classes(cfg)["files"] == 0
    _xml(path, "Box")
    assert list_classes(cfg)["classes"] == ["Box"]
    assert list_classes(cfg)["classes"] == ["Box"]
    _xml(path, "LargerBox", "Barrel")
    assert list_classes(cfg)["classes"] == ["Barrel", "LargerBox"]
