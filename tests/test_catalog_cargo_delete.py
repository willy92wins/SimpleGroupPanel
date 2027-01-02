from __future__ import annotations

from sgpanel.catalog.cfgtext import parse_cpp
from sgpanel.catalog.merge import Addon, READER_REVISION, build_entries
from sgpanel.catalog.rap import RapClass


def _build_from_cpp(text: str):
    root, partial = parse_cpp(text)
    assert not partial
    return build_entries([Addon("a", "mod_a", 0, [root])])


def test_text_nested_delete_grandchild_and_reintroduction() -> None:
    entries, warnings = _build_from_cpp(
        """
        class CfgVehicles {
            class Base {
                class Cargo {
                    itemsCargoSize[] = {5, 5};
                };
            };
            class PlainChild : Base {};
            class DeletedChild : Base {
                delete Cargo;
            };
            class GrandOfDeleted : DeletedChild {};
            class CaseInsensitiveDelete : Base {
                delete CARGO;
            };
            class DirectWithDelete : Base {
                itemsCargoSize[] = {3, 4};
                delete Cargo;
            };
            class ReintroducedChild : DeletedChild {
                class Cargo {
                    itemsCargoSize[] = {2, 2};
                };
            };
            class GrandOfReintroduced : ReintroducedChild {};
            class DeletedAgain : ReintroducedChild {
                delete Cargo;
            };
            class ReintroducedEmpty : DeletedChild {
                class Cargo {};
            };
            class ExternAfterDelete : DeletedChild {
                class Cargo;
            };
        };
        """
    )
    assert warnings == []
    assert (entries["base"]["cargo"], entries["base"]["cargo_ambiguous"]) == ([5, 5], False)
    assert (entries["plainchild"]["cargo"], entries["plainchild"]["cargo_ambiguous"]) == ([5, 5], False)
    assert (entries["deletedchild"]["cargo"], entries["deletedchild"]["cargo_ambiguous"]) == (None, False)
    assert (entries["grandofdeleted"]["cargo"], entries["grandofdeleted"]["cargo_ambiguous"]) == (None, False)
    assert (entries["caseinsensitivedelete"]["cargo"], entries["caseinsensitivedelete"]["cargo_ambiguous"]) == (None, False)
    assert (entries["directwithdelete"]["cargo"], entries["directwithdelete"]["cargo_ambiguous"]) == ([3, 4], False)
    assert (entries["reintroducedchild"]["cargo"], entries["reintroducedchild"]["cargo_ambiguous"]) == ([2, 2], False)
    assert (entries["grandofreintroduced"]["cargo"], entries["grandofreintroduced"]["cargo_ambiguous"]) == ([2, 2], False)
    assert (entries["deletedagain"]["cargo"], entries["deletedagain"]["cargo_ambiguous"]) == (None, False)
    assert (entries["reintroducedempty"]["cargo"], entries["reintroducedempty"]["cargo_ambiguous"]) == (None, False)
    assert (entries["externafterdelete"]["cargo"], entries["externafterdelete"]["cargo_ambiguous"]) == (None, False)


def test_text_mixed_base_and_inherited_direct_preserved() -> None:
    entries, warnings = _build_from_cpp(
        """
        class CfgVehicles {
            class MixedBase {
                itemsCargoSize[] = {3, 4};
                class Cargo {
                    itemsCargoSize[] = {5, 5};
                };
            };
            class MixedPlain : MixedBase {};
            class MixedChild : MixedBase {
                delete Cargo;
            };
            class MixedGrand : MixedChild {};
            class DirectBase {
                itemsCargoSize[] = {3, 4};
            };
            class DirectChildDelete : DirectBase {
                delete Cargo;
            };
            class MidNestedOverDirect : DirectBase {
                class Cargo {
                    itemsCargoSize[] = {5, 5};
                };
            };
            class ChildDeleteUnmasksDirect : MidNestedOverDirect {
                delete Cargo;
            };
        };
        """
    )
    assert warnings == []
    assert (entries["mixedbase"]["cargo"], entries["mixedbase"]["cargo_ambiguous"]) == ([3, 4], True)
    assert (entries["mixedplain"]["cargo"], entries["mixedplain"]["cargo_ambiguous"]) == ([3, 4], True)
    assert (entries["mixedchild"]["cargo"], entries["mixedchild"]["cargo_ambiguous"]) == ([3, 4], False)
    assert (entries["mixedgrand"]["cargo"], entries["mixedgrand"]["cargo_ambiguous"]) == ([3, 4], False)
    assert (entries["directchilddelete"]["cargo"], entries["directchilddelete"]["cargo_ambiguous"]) == ([3, 4], False)
    assert (entries["midnestedoverdirect"]["cargo"], entries["midnestedoverdirect"]["cargo_ambiguous"]) == ([5, 5], False)
    assert (entries["childdeleteunmasksdirect"]["cargo"], entries["childdeleteunmasksdirect"]["cargo_ambiguous"]) == ([3, 4], False)


def test_text_explicit_clear_semantics_preserved() -> None:
    entries, warnings = _build_from_cpp(
        """
        class CfgVehicles {
            class NestedBase {
                class Cargo {
                    itemsCargoSize[] = {5, 5};
                };
            };
            class DirectClear : NestedBase {
                itemsCargoSize[] = {0, 0};
            };
            class DirectClearWithDelete : NestedBase {
                itemsCargoSize[] = {0, 0};
                delete Cargo;
            };
            class GrandDirect {
                itemsCargoSize[] = {7, 7};
            };
            class MidClearAndNested : GrandDirect {
                itemsCargoSize[] = {0, 0};
                class Cargo {
                    itemsCargoSize[] = {5, 5};
                };
            };
            class ChildDeletesNestedExposingClear : MidClearAndNested {
                delete Cargo;
            };
            class MidClear : GrandDirect {
                itemsCargoSize[] = {0, 0};
            };
            class ChildClearAndDelete : MidClear {
                delete Cargo;
            };
        };
        """
    )
    assert warnings == []
    assert (entries["directclear"]["cargo"], entries["directclear"]["cargo_ambiguous"]) == (None, False)
    assert (entries["directclearwithdelete"]["cargo"], entries["directclearwithdelete"]["cargo_ambiguous"]) == (None, False)
    assert (entries["midclearandnested"]["cargo"], entries["midclearandnested"]["cargo_ambiguous"]) == ([5, 5], False)
    assert (entries["childdeletesnestedexposingclear"]["cargo"], entries["childdeletesnestedexposingclear"]["cargo_ambiguous"]) == (None, False)
    assert (entries["childclearanddelete"]["cargo"], entries["childclearanddelete"]["cargo_ambiguous"]) == (None, False)


def test_text_two_addon_overlay_delete_and_reintroduction() -> None:
    root_a, partial_a = parse_cpp(
        """
        class CfgPatches {
            class ModA {
                requiredAddons[] = {};
            };
        };
        class CfgVehicles {
            class Base {
                class Cargo {
                    itemsCargoSize[] = {5, 5};
                };
            };
            class MixedBase {
                itemsCargoSize[] = {3, 4};
                class Cargo {
                    itemsCargoSize[] = {5, 5};
                };
            };
            class Child : Base {};
            class Later : Child {};
            class MixedChild : MixedBase {};
            class MixedLater : MixedChild {};
        };
        """
    )
    root_b, partial_b = parse_cpp(
        """
        class CfgPatches {
            class ModB {
                requiredAddons[] = {"ModA"};
            };
        };
        class CfgVehicles {
            class Child : Base {
                delete Cargo;
            };
            class MixedChild : MixedBase {
                delete Cargo;
            };
        };
        """
    )
    assert not partial_a and not partial_b
    entries, warnings = build_entries(
        [
            Addon("a", "ModA", 0, [root_a]),
            Addon("b", "ModB", 1, [root_b]),
        ]
    )
    assert warnings == []
    assert (entries["base"]["cargo"], entries["base"]["cargo_ambiguous"]) == ([5, 5], False)
    assert (entries["child"]["cargo"], entries["child"]["cargo_ambiguous"]) == (None, False)
    assert (entries["later"]["cargo"], entries["later"]["cargo_ambiguous"]) == (None, False)
    assert (entries["mixedbase"]["cargo"], entries["mixedbase"]["cargo_ambiguous"]) == ([3, 4], True)
    assert (entries["mixedchild"]["cargo"], entries["mixedchild"]["cargo_ambiguous"]) == ([3, 4], False)
    assert (entries["mixedlater"]["cargo"], entries["mixedlater"]["cargo_ambiguous"]) == ([3, 4], False)

    root_c, partial_c = parse_cpp(
        """
        class CfgPatches {
            class ModC {
                requiredAddons[] = {"ModB"};
            };
        };
        class CfgVehicles {
            class Child : Base {
                class Cargo {
                    itemsCargoSize[] = {2, 2};
                };
            };
        };
        """
    )
    assert not partial_c
    entries_reintro, warnings_reintro = build_entries(
        [
            Addon("a", "ModA", 0, [root_a]),
            Addon("b", "ModB", 1, [root_b]),
            Addon("c", "ModC", 2, [root_c]),
        ]
    )
    assert warnings_reintro == []
    assert (entries_reintro["child"]["cargo"], entries_reintro["child"]["cargo_ambiguous"]) == ([2, 2], False)
    assert (entries_reintro["later"]["cargo"], entries_reintro["later"]["cargo_ambiguous"]) == ([2, 2], False)


def test_synthetic_rapclass_cargo_delete_and_direct_preservation() -> None:
    root = RapClass()
    vehicles = RapClass("CfgVehicles")
    root.add(vehicles)

    base = RapClass("Base")
    base_cargo = RapClass("Cargo")
    base_cargo.set("itemsCargoSize", [5, 5])
    base.add(base_cargo)
    vehicles.add(base)

    child = RapClass("Child", "Base")
    child_del = RapClass("Cargo", "", deleted=True)
    child_del.set("itemsCargoSize", [9, 9])
    child.add(child_del)
    vehicles.add(child)

    grand = RapClass("Grand", "Child")
    vehicles.add(grand)

    reintro = RapClass("Reintro", "Child")
    reintro_cargo = RapClass("Cargo")
    reintro_cargo.set("itemsCargoSize", [2, 2])
    reintro.add(reintro_cargo)
    vehicles.add(reintro)

    mixed_base = RapClass("MixedBase")
    mixed_base.set("itemsCargoSize", [3, 4])
    mixed_base_cargo = RapClass("Cargo")
    mixed_base_cargo.set("itemsCargoSize", [5, 5])
    mixed_base.add(mixed_base_cargo)
    vehicles.add(mixed_base)

    mixed_child = RapClass("MixedChild", "MixedBase")
    mixed_child.add(RapClass("Cargo", "", deleted=True))
    vehicles.add(mixed_child)

    direct_base = RapClass("DirectBase")
    direct_base.set("itemsCargoSize", [3, 4])
    vehicles.add(direct_base)

    mid_nested = RapClass("MidNested", "DirectBase")
    mid_nested_cargo = RapClass("Cargo")
    mid_nested_cargo.set("itemsCargoSize", [5, 5])
    mid_nested.add(mid_nested_cargo)
    vehicles.add(mid_nested)

    child_unmasks_direct = RapClass("ChildUnmasksDirect", "MidNested")
    child_unmasks_direct.add(RapClass("Cargo", "", deleted=True))
    vehicles.add(child_unmasks_direct)

    child_direct_with_delete = RapClass("ChildDirectWithDelete", "Base")
    child_direct_with_delete.set("itemsCargoSize", [3, 4])
    child_direct_with_delete.add(RapClass("Cargo", "", deleted=True))
    vehicles.add(child_direct_with_delete)

    mid_clear = RapClass("MidClear", "DirectBase")
    mid_clear.set("itemsCargoSize", [0, 0])
    mid_clear_cargo = RapClass("Cargo")
    mid_clear_cargo.set("itemsCargoSize", [5, 5])
    mid_clear.add(mid_clear_cargo)
    vehicles.add(mid_clear)

    child_clear_after_delete = RapClass("ChildClearAfterDelete", "MidClear")
    child_clear_after_delete.add(RapClass("Cargo", "", deleted=True))
    vehicles.add(child_clear_after_delete)

    entries, warnings = build_entries([Addon("syn", "syn", 0, [root])])
    assert warnings == []
    assert (entries["base"]["cargo"], entries["base"]["cargo_ambiguous"]) == ([5, 5], False)
    assert (entries["child"]["cargo"], entries["child"]["cargo_ambiguous"]) == (None, False)
    assert (entries["grand"]["cargo"], entries["grand"]["cargo_ambiguous"]) == (None, False)
    assert (entries["reintro"]["cargo"], entries["reintro"]["cargo_ambiguous"]) == ([2, 2], False)
    assert (entries["mixedbase"]["cargo"], entries["mixedbase"]["cargo_ambiguous"]) == ([3, 4], True)
    assert (entries["mixedchild"]["cargo"], entries["mixedchild"]["cargo_ambiguous"]) == ([3, 4], False)
    assert (entries["midnested"]["cargo"], entries["midnested"]["cargo_ambiguous"]) == ([5, 5], False)
    assert (entries["childunmasksdirect"]["cargo"], entries["childunmasksdirect"]["cargo_ambiguous"]) == ([3, 4], False)
    assert (entries["childdirectwithdelete"]["cargo"], entries["childdirectwithdelete"]["cargo_ambiguous"]) == ([3, 4], False)
    assert (entries["midclear"]["cargo"], entries["midclear"]["cargo_ambiguous"]) == ([5, 5], False)
    assert (entries["childclearafterdelete"]["cargo"], entries["childclearafterdelete"]["cargo_ambiguous"]) == (None, False)


def test_effective_domain_bumped_preserves_parsed_revision() -> None:
    from sgpanel.catalog.store import EFFECTIVE_FINGERPRINT_DOMAIN
    assert READER_REVISION == "catalog-b1-7"
    assert EFFECTIVE_FINGERPRINT_DOMAIN == b"sgpanel-effective-fingerprint-v6\0"



def test_old_effective_cargo_cache_refreshes_without_reparse(tmp_path, monkeypatch) -> None:
    import json
    from sgpanel.catalog import build_catalog, rap, store
    from tests import pbofake

    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    builder = pbofake.RapBuilder()
    vehicles = builder.cls("CfgVehicles")
    vehicles.cls("Base").cls("Cargo").set("itemsCargoSize", [5, 5])
    vehicles.cls("Child", "Base").delete("Cargo")
    (addons / "fixture.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", builder.build())])
    )
    cache = tmp_path / "cache"

    # Materialise compatible parsed data under the previous effective generation,
    # then reproduce the previously cached wrong cargo result on that generation.
    with monkeypatch.context() as prior:
        prior.setattr(store, "EFFECTIVE_FINGERPRINT_DOMAIN", b"sgpanel-effective-fingerprint-v4\0")
        old = build_catalog(server, [], cache)
        assert old.state == "ready", old.error
        old_file = cache / f"effective-{old.fingerprint}.json"
        payload = json.loads(old_file.read_text(encoding="utf-8"))
        payload["classes"]["child"]["cargo"] = [5, 5]
        old_file.write_text(json.dumps(payload), encoding="utf-8")
        stale = build_catalog(server, [], cache)
        assert stale.lookup("Child")["cargo"] == [5, 5]

    calls = 0
    original_parse = rap.parse_config

    def counted(data):
        nonlocal calls
        calls += 1
        return original_parse(data)

    monkeypatch.setattr(rap, "parse_config", counted)
    fixed = build_catalog(server, [], cache)
    assert fixed.state == "ready", fixed.error
    assert fixed.fingerprint != old.fingerprint
    assert fixed.lookup("Child")["cargo"] is None
    assert fixed.lookup("Base")["cargo"] == [5, 5]
    assert calls == 0
    warm = build_catalog(server, [], cache)
    assert warm.fingerprint == fixed.fingerprint
    assert warm.lookup("Child")["cargo"] is None
    assert calls == 0
