"""Bounded regression of local config-parser recovery; only synthetic fixtures."""

import pytest
from sgpanel.catalog import build_catalog, cfgtext
from . import pbofake


@pytest.fixture
def bounded_skip(monkeypatch):
    original = cfgtext._Parser.skip_statement

    def checked(self):
        previous = self.pos
        original(self)
        if self.pos == previous and self.peek() not in (None, ("punct", "}")):
            pytest.fail("recovery returned without consuming a non-block token")

    monkeypatch.setattr(cfgtext._Parser, "skip_statement", checked)


@pytest.mark.parametrize("closer", [")", "]"])
@pytest.mark.parametrize("prefix,suffix", [("", ""), ("class C { ", " };"), ("class C {}; ", "")])
def test_invalid_closer_is_controlled(bounded_skip, closer, prefix, suffix):
    with pytest.raises(cfgtext.CfgTextError):
        cfgtext.parse_cpp(prefix + closer + suffix)


def test_valid_nested_and_balanced_unknown_statement(bounded_skip):
    root, partial = cfgtext.parse_cpp("class Outer { class Inner { itemSize[]={1,2}; }; (ignored); scope=2; };")
    assert not partial
    outer = root.classes["outer"]
    assert outer.own("scope") == 2
    assert outer.classes["inner"].own("itemsize") == [1, 2]


def test_malformed_addon_does_not_stop_valid_catalog(bounded_skip, tmp_path):
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    invalid = b"class CfgVehicles { class Broken { scope=2; }; ] };"
    valid = b"class CfgVehicles { class Good { scope=2; itemSize[]={1,2}; }; };"
    (addons / "a_invalid.pbo").write_bytes(pbofake.build_pbo([("config.cpp", invalid)]))
    (addons / "z_valid.pbo").write_bytes(pbofake.build_pbo([("config.cpp", valid)]))
    catalog = build_catalog(server, [], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    assert catalog.unreadable == ["Addons/a_invalid.pbo"]
    assert catalog.lookup("Broken") is None
    assert catalog.lookup("Good")["size"] == [1, 2]