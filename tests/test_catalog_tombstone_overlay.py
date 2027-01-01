from __future__ import annotations

import os
import time

import pytest
from sgpanel.catalog import build_catalog, rap
from sgpanel.catalog.cfgtext import parse_cpp
from sgpanel.catalog.merge import Addon, build_entries
from tests import pbofake


def _entries(*texts):
    roots = []
    for i, text in enumerate(texts):
        root, partial = parse_cpp(text)
        assert not partial
        roots.append(Addon(str(i), None, i, [root]))
    entries, warnings = build_entries(roots)
    assert warnings == []
    return entries


@pytest.mark.parametrize("body,expected", [
    ("delete Cargo; class Cargo {};", None),
    ("delete Cargo; class Cargo:Template {};", [7, 8]),
    ("class Cargo {};", [5, 6]),
    ("delete Cargo; class Cargo {itemsCargoSize[]={2,3};};", [2, 3]),
    ("delete Cargo; class Cargo {}; itemsCargoSize[]={3,4};", [3, 4]),
])
def test_local_recreation_obeys_implicit_inheritance_boundary(body, expected):
    text = "class CfgVehicles { class Base {class Cargo {itemsCargoSize[]={5,6};};}; class Root:Base {class Template {itemsCargoSize[]={7,8};};" + body + "}; class Sibling:Base {};};"
    result = _entries(text)
    assert result["root"]["cargo"] == expected
    assert result["sibling"]["cargo"] == [5, 6]


def test_grouped_forward_before_first_body_applies_only_without_tombstone():
    setup = "class CfgVehicles {class Root {class OldTemplate {itemsCargoSize[]={7,8};}; delete Cargo;};};"
    grouped = "class CfgVehicles {class Root {class Cargo:OldTemplate; class Cargo {};};};"
    forward = "class CfgVehicles {class Root {class Cargo:OldTemplate;};};"
    body = "class CfgVehicles {class Root {class Cargo {};};};"
    explicit = "class CfgVehicles {class Root {class Cargo:OldTemplate {};};};"
    ordinary = "class CfgVehicles {class Root {class OldTemplate {itemsCargoSize[]={7,8};};};};"
    assert _entries(setup, grouped)["root"]["cargo"] is None
    assert _entries(setup, forward, body)["root"]["cargo"] is None
    assert _entries(setup, explicit)["root"]["cargo"] == [7,8]
    assert _entries(ordinary, grouped)["root"]["cargo"] == [7,8]


def test_overlay_recreation_clears_old_child_tree_and_properties():
    base, partial = parse_cpp("class Root {class Cargo {value=9; class Nested {old=1;};};};")
    assert not partial
    overlay, partial = parse_cpp("class Root {delete Cargo; class Cargo {newValue=2;};};")
    assert not partial
    dest = base.child("Root").copy()
    incoming = overlay.child("Root")
    reconstructed = rap.RapClass.from_json(incoming.to_json())
    before = reconstructed.to_json()
    dest.absorb(reconstructed)
    reopened = dest.child("Cargo")
    assert reopened.own("value") is None
    assert reopened.child("Nested") is None
    assert reopened.own("newValue") == 2
    assert reconstructed.to_json() == before
    assert incoming.to_json() == before
    assert base.child("Root").child("Cargo").own("value") == 9


def test_binary_overlay_reset_survives_compatible_parsed_cache(tmp_path, monkeypatch):
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    base = pbofake.RapBuilder()
    root = base.cls("CfgVehicles").cls("Root")
    root.cls("OldTemplate").set("itemsCargoSize",[7,8])
    root.cls("Cargo", "OldTemplate")
    overlay = pbofake.RapBuilder()
    root = overlay.cls("CfgVehicles").cls("Root")
    root.delete("Cargo")
    root.cls("Cargo")
    stamp = time.time_ns() - 60_000_000_000
    for name,b in (("a_base",base),("z_overlay",overlay)):
        f=addons/(name+".pbo")
        f.write_bytes(pbofake.build_pbo([("config.bin",b.build())]))
        os.utime(f,ns=(stamp,stamp))
    cache = tmp_path / "cache"
    cold = build_catalog(server, [], cache)
    assert cold.state == "ready", cold.error
    assert cold.lookup("Root")["cargo"] is None
    assert len(list(cache.glob("addon-*.json"))) == 2
    for effective in cache.glob("effective-*.json"):
        effective.unlink()
    calls = 0
    parse = rap.parse_config
    def counted(data):
        nonlocal calls
        calls += 1
        return parse(data)
    monkeypatch.setattr(rap,"parse_config",counted)
    warm = build_catalog(server, [], cache)
    assert warm.state == "ready",warm.error
    assert warm.fingerprint == cold.fingerprint
    assert warm.lookup("Root")["cargo"] is None
    assert calls == 0


def test_reset_and_forward_provenance_copy_and_json_roundtrip():
    root, partial = parse_cpp("class Root { delete Cargo; class Cargo {value=2;}; class Cargo {}; class Forward:Template; class Forward {}; };")
    assert not partial
    src = root.child("Root")
    for _ in range(3):
        src = rap.RapClass.from_json(src.copy().to_json())
    assert src.child("Cargo").reset is True
    assert src.child("Cargo").own("value") == 2
    assert src.child("Forward").forward_parent is True
    assert src.child("Forward").parent == "Template"
    prior, partial = parse_cpp("class Root {class Cargo:Old {old=9; class Nested {old=1;};};};")
    assert not partial
    prior = prior.child("Root").copy("before")
    serialize_before = src.to_json()
    prior.absorb(src, mod="after")
    node = prior.child("Cargo")
    assert node.parent == "" and node.own("old") is None and node.child("Nested") is None
    assert node.own("value") == 2 and node.mod == "after"
    assert src.to_json() == serialize_before


def test_two_text_addons_reload_reset_and_forward_provenance_then_reparse_old_revision(tmp_path, monkeypatch):
    import json
    from sgpanel.catalog import cfgtext
    base = "class CfgVehicles { class Root {class Template {itemsCargoSize[]={7,8};}; class Cargo:Template {};}; class ForwardRoot {class Template {itemsCargoSize[]={7,8};}; delete Cargo;}; };"
    overlay = "class CfgVehicles { class Root {delete Cargo; class Cargo {};}; class ForwardRoot {class Cargo:Template; class Cargo {};}; };"
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    stamp = time.time_ns() - 60_000_000_000
    for name,text in (("a_base",base),("z_overlay",overlay)):
        f=addons/(name+".pbo")
        f.write_bytes(pbofake.build_pbo([("config.cpp",text.encode())]))
        os.utime(f,ns=(stamp,stamp))
    cache = tmp_path / "cache"
    cold = build_catalog(server, [], cache)
    assert cold.state == "ready", cold.error
    assert cold.lookup("Root")["cargo"] is None
    assert cold.lookup("ForwardRoot")["cargo"] is None
    artifacts = list(cache.glob("addon-*.json"))
    assert len(artifacts) == 2
    calls = 0
    parse = cfgtext.parse_cpp
    def counted(data):
        nonlocal calls
        calls += 1
        return parse(data)
    monkeypatch.setattr(cfgtext,"parse_cpp",counted)
    for effective in cache.glob("effective-*.json"):
        effective.unlink()
    warm = build_catalog(server, [], cache)
    assert warm.state == "ready",warm.error
    assert warm.fingerprint == cold.fingerprint
    assert warm.lookup("Root")["cargo"] is None
    assert warm.lookup("ForwardRoot")["cargo"] is None
    assert calls == 0
    for artifact in [cache / "index.json", *artifacts]:
        payload=json.loads(artifact.read_text(encoding="utf-8"))
        payload["revision"]="catalog-b1-6"
        artifact.write_text(json.dumps(payload),encoding="utf-8")
    for effective in cache.glob("effective-*.json"):
        effective.unlink()
    recovered=build_catalog(server,[],cache)
    assert recovered.state == "ready",recovered.error
    assert recovered.lookup("Root")["cargo"] is None
    assert recovered.lookup("ForwardRoot")["cargo"] is None
    assert calls == 2


def test_grouping_does_not_change_reset_fold_semantics():
    import itertools
    operations = ("D", "F", "FA", "FB", "B", "BA", "BB", "V")
    def make(kind):
        c = rap.RapClass("Cargo", parent=kind[1:], extern=kind.startswith("F"), deleted=kind == "D")
        if kind == "V":
            c.set("x", 1)
        return c
    def fold(seq):
        c = make(seq[0])
        for kind in seq[1:]:
            c.absorb(make(kind))
        return c
    def state(c):
        return c.deleted, c.extern, c.parent, c.own("x")
    count = 0
    for n in range(2, 5):
        for seq in itertools.product(operations, repeat=n):
            if "D" not in seq:
                continue
            expected = state(fold(seq))
            for cut in range(1, n):
                left = fold(seq[:cut])
                right = rap.RapClass.from_json(fold(seq[cut:]).to_json())
                left.absorb(right)
                assert state(left) == expected, (seq, cut)
                count += 1
    assert count == 5438
