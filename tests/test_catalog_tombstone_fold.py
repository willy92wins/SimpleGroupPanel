from sgpanel.catalog.merge import READER_REVISION
from sgpanel.catalog.rap import RapClass
from sgpanel.catalog.store import (
    EFFECTIVE_FINGERPRINT_DOMAIN,
    READER_REVISION as STORE_READER_REVISION,
)


def test_forward_declaration_after_delete_keeps_tombstone():
    root = RapClass("CfgVehicles")
    base = RapClass("Base")
    cargo = RapClass("Cargo")
    cargo.set("itemsCargoSize", [5, 6])
    base.add(cargo)
    root.add(base)

    child = RapClass("Child", parent="Base")
    child.add(RapClass("Cargo", deleted=True))
    child.add(RapClass("Cargo", extern=True))
    root.add(child)

    folded = root.child("Child").child("Cargo")
    assert folded is not None
    assert folded.deleted is True
    assert folded.extern is False
    assert folded.parent == ""
    assert folded.ops == {}
    assert folded.classes == {}
    assert folded.own("itemsCargoSize") is None


def test_concrete_redefinition_after_delete_does_not_reuse_old_parent():
    root = RapClass("Root")
    old_template = RapClass("OldTemplate")
    old_template.set("itemsCargoSize", [7, 8])
    root.add(old_template)
    root.add(RapClass("Cargo", parent="OldTemplate"))
    root.add(RapClass("Cargo", deleted=True))

    tombstone = root.child("Cargo")
    assert tombstone.deleted is True
    assert tombstone.extern is False
    assert tombstone.parent == ""
    assert tombstone.ops == {}
    assert tombstone.classes == {}

    root.add(RapClass("Cargo"))
    folded = root.child("Cargo")
    assert folded.deleted is False
    assert folded.extern is False
    assert folded.parent == ""
    assert folded.ops == {}
    assert folded.classes == {}
    assert folded.own("itemsCargoSize") is None


def test_explicit_parent_after_delete_restores_semantics():
    root = RapClass("Root")
    root.add(RapClass("Cargo", parent="OldTemplate"))
    root.add(RapClass("Cargo", deleted=True))
    reborn = RapClass("Cargo", parent="NewTemplate")
    reborn.set("itemsCargoSize", [1, 2])
    root.add(reborn)

    folded = root.child("Cargo")
    assert folded.deleted is False
    assert folded.extern is False
    assert folded.parent == "NewTemplate"
    assert folded.own("itemsCargoSize") == [1, 2]


def test_tombstone_clears_old_parent_ops_and_classes():
    root = RapClass("Root")
    cargo = RapClass("Cargo", parent="Base")
    cargo.set("itemsCargoSize", [9, 10])
    cargo.add(RapClass("Nested"))
    root.add(cargo)
    root.add(RapClass("Cargo", deleted=True))

    folded = root.child("Cargo")
    assert folded.deleted is True
    assert folded.extern is False
    assert folded.parent == ""
    assert folded.ops == {}
    assert folded.classes == {}
    assert folded.own("itemsCargoSize") is None
    assert folded.child("Nested") is None


def test_ordinary_reopen_and_extern_keep_existing_semantics():
    root = RapClass("Root")
    cargo = RapClass("Cargo", parent="Base")
    cargo.set("itemsCargoSize", [3, 4])
    root.add(cargo)

    root.add(RapClass("Cargo", extern=True))
    folded = root.child("Cargo")
    assert folded.deleted is False
    assert folded.extern is False
    assert folded.parent == "Base"
    assert folded.own("itemsCargoSize") == [3, 4]

    root.add(RapClass("Cargo", parent="Other"))
    folded = root.child("Cargo")
    assert folded.deleted is False
    assert folded.parent == "Other"
    assert folded.own("itemsCargoSize") == [3, 4]


def test_extern_only_then_concrete_reopen_keeps_parent():
    root = RapClass("Root")
    root.add(RapClass("Cargo", parent="Base", extern=True))
    root.add(RapClass("Cargo"))

    folded = root.child("Cargo")
    assert folded.deleted is False
    assert folded.extern is False
    assert folded.parent == "Base"
    assert folded.ops == {}


def test_ordered_addon_delete_forward_and_concrete_redefinition():
    root = RapClass("Root")
    cargo = RapClass("Cargo", parent="OldTemplate")
    cargo.set("itemsCargoSize", [7, 8])
    root.add(cargo)

    folded = root.child("Cargo")
    folded.absorb(RapClass("Cargo", deleted=True), mod="addon2")
    assert folded.deleted is True
    assert folded.extern is False
    assert folded.parent == ""

    folded.absorb(RapClass("Cargo", extern=True), mod="addon3")
    assert folded.deleted is True
    assert folded.extern is False
    assert folded.parent == ""
    assert folded.ops == {}

    folded.absorb(RapClass("Cargo", parent="NewTemplate"), mod="addon4")
    assert folded.deleted is False
    assert folded.extern is False
    assert folded.parent == "NewTemplate"
    assert folded.mod == "addon4"


def test_non_deleted_absorb_preserves_mod_attribution():
    current = RapClass("Cargo", parent="Base", mod="base")
    current.set("itemsCargoSize", [3, 4])
    other = RapClass("Cargo", extern=True, mod="overlay")

    current.absorb(other, mod="overlay")

    assert current.deleted is False
    assert current.parent == "Base"
    assert current.own("itemsCargoSize") == [3, 4]
    assert current.mod == "overlay"


def test_old_parsed_cache_revision_b1_5_is_invalidated():
    old_cached_revision = "catalog-b1-5"
    assert READER_REVISION == "catalog-b1-7"
    assert STORE_READER_REVISION == READER_REVISION
    assert old_cached_revision != STORE_READER_REVISION
    assert EFFECTIVE_FINGERPRINT_DOMAIN == b"sgpanel-effective-fingerprint-v5\0"


def _two_tombstone_binary_configs():
    from tests import pbofake
    builder = pbofake.RapBuilder()
    root = builder.cls("CfgVehicles")
    root.cls("Base").cls("Cargo").set("itemsCargoSize", [5, 6])
    child = root.cls("Child", "Base")
    child.delete("Cargo")
    child.extern("Cargo")
    redef = root.cls("Root")
    redef.cls("OldTemplate").set("itemsCargoSize", [7, 8])
    redef.cls("Cargo", "OldTemplate")
    redef.delete("Cargo")
    redef.cls("Cargo")
    return builder.build()


def test_binary_old_parsed_cache_reparses_and_corrects_tombstones(tmp_path, monkeypatch):
    import json
    import os
    import time
    from sgpanel.catalog import build_catalog, rap
    from tests import pbofake
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    pbo = addons / "generic.pbo"
    pbo.write_bytes(pbofake.build_pbo([("config.bin", _two_tombstone_binary_configs())]))
    stamp = time.time_ns() - 60_000_000_000
    os.utime(pbo, ns=(stamp, stamp))
    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.lookup("Child")["cargo"] is None
    assert first.lookup("Root")["cargo"] is None
    # Recreate actual b1-5 folded states: the earlier forward declaration
    # removed the deletion marker and the empty definition retained its parent.
    indexes = [cache / "index.json", *cache.glob("addon-*.json")]
    assert len(indexes) == 2
    for artifact in indexes:
        raw = json.loads(artifact.read_text(encoding="utf-8"))
        raw["revision"] = "catalog-b1-5"
        if "configs" in raw:
            vehicles = raw["configs"][0]["classes"]["cfgvehicles"]["classes"]
            vehicles["child"]["classes"]["cargo"]["deleted"] = False
            vehicles["root"]["classes"]["cargo"]["parent"] = "OldTemplate"
        artifact.write_text(json.dumps(raw), encoding="utf-8")
    for artifact in cache.glob("effective-*.json"):
        artifact.unlink()
    calls = 0
    parse = rap.parse_config
    def counted(data):
        nonlocal calls
        calls += 1
        return parse(data)
    monkeypatch.setattr(rap, "parse_config", counted)
    rebuild = build_catalog(server, [], cache)
    assert rebuild.state == "ready", rebuild.error
    assert rebuild.lookup("Child")["cargo"] is None
    assert rebuild.lookup("Root")["cargo"] is None
    assert calls == 1
    warm = build_catalog(server, [], cache)
    assert warm.fingerprint == rebuild.fingerprint
    assert warm.lookup("Child")["cargo"] is None
    assert warm.lookup("Root")["cargo"] is None
    assert calls == 1


def test_overlay_separate_delete_and_forward():
    from sgpanel.catalog.cfgtext import parse_cpp
    from sgpanel.catalog.merge import Addon, build_entries
    configs = [
        "class CfgVehicles { class Base {class Cargo {itemsCargoSize[]={5,6};};}; class Root: Base {};};",
        "class CfgVehicles { class Root {delete Cargo;};};",
        "class CfgVehicles { class Root {class Cargo;};};",
    ]
    entries, warnings = build_entries([Addon(str(i), None, i, [parse_cpp(s)[0]]) for i, s in enumerate(configs)])
    assert warnings == []
    assert entries["root"]["cargo"] is None


def test_overlay_same_config_delete_and_concrete_redefinition():
    from sgpanel.catalog.cfgtext import parse_cpp
    from sgpanel.catalog.merge import Addon, build_entries
    configs = [
        "class CfgVehicles { class Root { class OldTemplate {itemsCargoSize[]={7,8};}; class Cargo: OldTemplate {};};};",
        "class CfgVehicles { class Root {delete Cargo; class Cargo {};};};",
    ]
    entries, warnings = build_entries([Addon(str(i), None, i, [parse_cpp(s)[0]]) for i, s in enumerate(configs)])
    assert warnings == []
    assert entries["root"]["cargo"] is None
