from __future__ import annotations

import json
import os
import time

import pytest
from sgpanel.catalog import build_catalog, cfgtext, store as catalog_store
from sgpanel.catalog.cfgtext import parse_cpp
from sgpanel.catalog.merge import Addon, build_entries, build_roots, order_addons
from sgpanel.catalog.rap import RapClass
from tests import pbofake

A = 'class CfgVehicles { class Item {displayName="Sample";};};'
B = 'class CfgVehicles { class Item {itemSize[]={1,1};};};'
D = 'class CfgVehicles { delete Item;};'
C = 'class CfgVehicles { class Item {displayName="Restored";};};'
F = 'class CfgVehicles { class Item;};'


def _addons(*specs):
    addons = []
    for order, (key, mod, text) in enumerate(specs):
        root, partial = parse_cpp(text)
        assert not partial
        addons.append(Addon(key, mod, order, [root]))
    return addons


def _entries(*specs):
    entries, warnings = build_entries(_addons(*specs))
    assert warnings == []
    return entries


def _vehicle_root(*specs):
    ordered, warnings = order_addons(_addons(*specs))
    assert warnings == []
    return build_roots(ordered)["cfgvehicles"]


@pytest.mark.parametrize("grouped", [False, True])
def test_overlay_deletion_grouping_has_same_origin_and_anonymous_recreation_clears_it(grouped):
    if grouped:
        specs = [("base", "base", A), ("overlay", "overlay", B + D)]
    else:
        specs = [
            ("base", "base", A),
            ("overlay-b", "overlay", B),
            ("overlay-d", "overlay", D),
        ]
    item = _vehicle_root(*specs).child("Item")
    assert item is not None
    assert item.deleted is True
    assert item.mod == "overlay"
    entries = _entries(*specs, ("recreate", None, C))
    assert entries["item"]["mod"] is None
    assert entries["item"]["display_name"] == "Restored"


@pytest.mark.parametrize("grouped", [False, True])
def test_anonymous_delete_and_recreation_clears_base_origin(grouped):
    if grouped:
        entries = _entries(("base", "base", A), ("recreate", None, D + C))
    else:
        entries = _entries(
            ("base", "base", A),
            ("delete", None, D),
            ("recreate", None, C),
        )
    assert entries["item"]["mod"] is None
    assert entries["item"]["display_name"] == "Restored"


def test_ordinary_anonymous_reopen_retains_origin_and_explicit_reopen_updates_it():
    entries = _entries(("base", "base", A), ("anonymous", None, B))
    assert entries["item"]["mod"] == "base"
    entries = _entries(
        ("base", "base", A),
        ("explicit", "overlay", B),
        ("anonymous", None, C),
    )
    assert entries["item"]["mod"] == "overlay"
    assert entries["item"]["display_name"] == "Restored"


def test_forward_after_delete_keeps_tombstone_and_never_changes_origin():
    specs = [
        ("base", "base", A),
        ("delete", "deleter", D),
        ("forward", "forwarder", F),
    ]
    item = _vehicle_root(*specs).child("Item")
    assert item is not None
    assert item.deleted is True
    assert item.extern is False
    assert item.mod == "deleter"
    entries = _entries(*specs)
    assert "item" not in entries
    entries = _entries(*specs, ("recreate", None, C))
    assert entries["item"]["mod"] is None
    assert entries["item"]["display_name"] == "Restored"


def test_mod_argument_precedes_node_mod_and_copy_keeps_known_origin():
    current = RapClass("Item", mod="base")
    incoming = RapClass("Item", mod="node")
    incoming.set("itemSize", [1, 1])
    current.absorb(incoming, mod="argument")
    assert current.mod == "argument"
    assert current.own("itemSize") == [1, 1]
    current.absorb(RapClass("Item", mod="node2"))
    assert current.mod == "node2"
    current.absorb(RapClass("Item"))
    assert current.mod == "node2"
    copied = current.copy()
    assert copied.mod == "node2"
    assert current.copy("copy-mod").mod == "copy-mod"
    assert current.mod == "node2"
    assert incoming.mod == "node"


def test_nested_anonymous_reopen_recreation_and_explicit_reopen_origin():
    base = 'class CfgVehicles { class Container { class Item {value=1;}; }; };'
    ordinary = 'class CfgVehicles { class Container { class Item {other=3;}; }; };'
    removed = 'class CfgVehicles { class Container { delete Item; }; };'
    recreated = 'class CfgVehicles { class Container { class Item {value=2;}; }; };'
    item = _vehicle_root(
        ("base", "base", base),
        ("anonymous", None, ordinary),
    ).child("Container").child("Item")
    assert item is not None
    assert item.mod == "base"
    assert item.own("value") == 1
    item = _vehicle_root(
        ("base", "base", base),
        ("delete", None, removed),
        ("recreate", None, recreated),
    ).child("Container").child("Item")
    assert item is not None
    assert item.mod is None
    assert item.own("value") == 2
    item = _vehicle_root(
        ("base", "base", base),
        ("explicit", "overlay", recreated),
    ).child("Container").child("Item")
    assert item is not None
    assert item.mod == "overlay"
    assert item.own("value") == 2


def test_b1_7_effective_cache_is_invalidated_while_parsed_cache_reuses_without_parse(tmp_path, monkeypatch):
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    stamp = time.time_ns() - 60_000_000_000
    overlay = 'class CfgVehicles { delete Item; class Item {displayName="Restored";}; };'
    for name, text in (("a_base", A), ("z_overlay", overlay)):
        pbo = addons / (name + ".pbo")
        pbo.write_bytes(pbofake.build_pbo([("config.cpp", text.encode())]))
        os.utime(pbo, ns=(stamp, stamp))
    cache = tmp_path / "cache"
    old_domain = b"sgpanel-effective-fingerprint-v5\0"
    new_domain = catalog_store.EFFECTIVE_FINGERPRINT_DOMAIN
    assert new_domain == b"sgpanel-effective-fingerprint-v6\0"
    assert new_domain != old_domain
    assert catalog_store.READER_REVISION == "catalog-b1-7"
    monkeypatch.setattr(catalog_store, "EFFECTIVE_FINGERPRINT_DOMAIN", old_domain)
    legacy = build_catalog(server, [], cache)
    assert legacy.state == "ready", legacy.error
    legacy_effective = list(cache.glob("effective-*.json"))
    assert len(legacy_effective) == 1
    payload = json.loads(legacy_effective[0].read_text(encoding="utf-8"))
    payload["classes"]["item"]["mod"] = "stale"
    legacy_effective[0].write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(catalog_store, "EFFECTIVE_FINGERPRINT_DOMAIN", new_domain)
    calls = 0
    parse = cfgtext.parse_cpp
    def counted(data):
        nonlocal calls
        calls += 1
        return parse(data)
    monkeypatch.setattr(cfgtext, "parse_cpp", counted)
    cold = build_catalog(server, [], cache)
    assert cold.state == "ready", cold.error
    assert cold.lookup("Item")["mod"] is None
    assert cold.lookup("Item")["display_name"] == "Restored"
    assert calls == 0
    assert len(list(cache.glob("addon-*.json"))) == 2
    assert len(list(cache.glob("effective-*.json"))) == 2
    warm = build_catalog(server, [], cache)
    assert warm.state == "ready", warm.error
    assert warm.fingerprint == cold.fingerprint
    assert warm.lookup("Item")["mod"] is None
    assert calls == 0


def test_explicit_delete_and_recreation_precedence():
    n = RapClass("Item", mod="base")
    d = RapClass("Item", deleted=True, mod="node-delete")
    n.absorb(d, mod="explicit-delete")
    assert n.deleted and n.mod == "explicit-delete"
    n.absorb(RapClass("Item", extern=True, mod="forward"), mod="explicit-forward")
    assert n.deleted and n.mod == "explicit-delete"
    n.absorb(RapClass("Item", mod="node-recreate"), mod="explicit-recreate")
    assert not n.deleted and n.mod == "explicit-recreate"
    n.absorb(d)
    assert n.deleted and n.mod == "node-delete"
    n.absorb(RapClass("Item", mod="node-recreate"))
    assert not n.deleted and n.mod == "node-recreate"


def test_binary_delete_origin_and_anonymous_recreation_grouping():
    from sgpanel.catalog.rap import parse_config
    a = pbofake.RapBuilder(); a.cls("CfgVehicles").cls("Item")
    b = pbofake.RapBuilder(); b.cls("CfgVehicles").cls("Item")
    d = pbofake.RapBuilder(); d.cls("CfgVehicles").delete("Item")
    c = pbofake.RapBuilder(); c.cls("CfgVehicles").cls("Item")
    both = pbofake.RapBuilder(); root = both.cls("CfgVehicles"); root.cls("Item"); root.delete("Item")
    def addon(key, mod, order, *builders):
        return Addon(key, mod, order, [parse_config(builder.build()) for builder in builders])
    for middle in ((b, d), (both,)):
        addons = [addon("base", "base", 0, a), addon("overlay", "overlay", 1, *middle)]
        tombstone = build_roots(addons)["cfgvehicles"].child("Item")
        assert tombstone.deleted and tombstone.mod == "overlay"
        entries, warnings = build_entries(addons + [addon("recreated", None, 2, c)])
        assert not warnings and entries["item"]["mod"] is None
