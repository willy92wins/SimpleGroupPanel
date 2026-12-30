"""Synthetic context-sensitive nested Cargo lookup regressions."""

from itertools import permutations
import pytest
from sgpanel.catalog import merge
from .test_catalog_merge import _class, _with, _root, _addon, _entries


def _scoped_fixture(order, recursive):
    if recursive:
        base = _with(_class("BaseCrate"), _class("CoreCargo", itemsCargoSize=[2, 2]),
                     _class("CargoTemplate", "CoreCargo"), _class("Cargo", "CargoTemplate"))
        name = "CoreCargo"
    else:
        base = _with(_class("BaseCrate"), _class("CargoTemplate", itemsCargoSize=[2, 2]),
                     _class("Cargo", "CargoTemplate"))
        name = "CargoTemplate"
    first = _with(_class("FirstCrate", "BaseCrate"), _class(name, itemsCargoSize=[3, 3]))
    second = _with(_class("SecondCrate", "BaseCrate"), _class(name, itemsCargoSize=[4, 4]))
    nodes = {"base": base, "first": first, "second": second}
    return [_addon("Addons/fixture.pbo", [_root(_with(_class("CfgVehicles"), *(nodes[k] for k in order)))])]


@pytest.mark.parametrize("recursive", [False, True])
@pytest.mark.parametrize("order", list(permutations(("base", "first", "second"))))
def test_nested_cargo_scope_is_independent_of_entry_order(recursive, order):
    addons = _scoped_fixture(order, recursive)
    expected = {"basecrate": [2, 2], "firstcrate": [3, 3], "secondcrate": [4, 4]}
    # Use the existing lookup algorithm with a fresh resolver per scope to establish the expected semantics.
    roots = merge.build_roots(addons)
    for key, value in expected.items():
        node = roots["cfgvehicles"].classes[key]
        fresh = merge._Resolver(roots, [])
        cargo, ambiguous = merge._cargo(fresh.chain("cfgvehicles", node), fresh)
        assert cargo == value and not ambiguous
    entries = _entries(addons)
    assert {key: value["cargo"] for key, value in entries.items()} == expected


def test_ordinary_root_lookup_retains_memo_and_inheritance():
    roots = merge.build_roots([_addon("Addons/root.pbo", [_root(_with(_class("CfgVehicles"),
        _class("BaseCrate", itemSize=[2,2]), _class("DerivedCrate", "BaseCrate", scope=2)))])])
    resolver = merge._Resolver(roots, [])
    node = roots["cfgvehicles"].classes["derivedcrate"]
    lookup = resolver.root_lookup("cfgvehicles")
    first = resolver.props(node, lookup)
    second = resolver.props(node, lookup)
    assert first is second
    assert first["itemsize"] == [2, 2] and first["scope"] == 2

def test_previous_reader_effective_cache_is_not_reused(tmp_path, monkeypatch):
    import json
    from sgpanel.catalog import build_catalog, store
    from . import pbofake

    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    cache = tmp_path / "cache"
    text = ("class CfgVehicles { class BaseCrate { class CargoTemplate { "
            "itemsCargoSize[]={2,2}; }; class Cargo: CargoTemplate {}; }; "
            "class DerivedCrate: BaseCrate { class CargoTemplate { "
            "itemsCargoSize[]={3,3}; }; }; };")
    (addons / "crates.pbo").write_bytes(pbofake.build_pbo([("config.cpp", text.encode())]))
    # Model the actual pre-fix effective cache payload under its previous reader revision.
    with monkeypatch.context() as old:
        old.setattr(merge, "READER_REVISION", "catalog-b1-3")
        old.setattr(store, "READER_REVISION", "catalog-b1-3")
        first = build_catalog(server, [], cache)
        assert first.state == "ready", first.error
        old_file = cache / f"effective-{first.fingerprint}.json"
        payload = json.loads(old_file.read_text("utf-8"))
        payload["classes"]["derivedcrate"]["cargo"] = [2, 2]
        old_file.write_text(json.dumps(payload), encoding="utf-8")
        old_cached = build_catalog(server, [], cache)
        assert old_cached.lookup("DerivedCrate")["cargo"] == [2, 2]
    upgraded = build_catalog(server, [], cache)
    assert upgraded.state == "ready", upgraded.error
    assert upgraded.fingerprint != first.fingerprint
    assert upgraded.lookup("BaseCrate")["cargo"] == [2, 2]
    assert upgraded.lookup("DerivedCrate")["cargo"] == [3, 3]
    assert old_file.is_file()  # revision change invalidates; no deletion or migration
    warm = build_catalog(server, [], cache)
    assert warm.fingerprint == upgraded.fingerprint
    assert warm.lookup("DerivedCrate")["cargo"] == [3, 3]

def _root_templates(count):
    return [_class(f"Template{i}", f"Template{i-1}" if i else "", itemsCargoSize=[2,2])
            for i in range(count)]


def test_warm_root_chain_can_resolve_deep_nested_cargo():
    import sys
    templates = _root_templates(sys.getrecursionlimit() + 10)
    base = _with(_class("DeepCrate"), _class("Cargo", templates[-1].name))
    roots = merge.build_roots([_addon("Addons/deep_fixture.pbo", [_root(_with(_class("CfgVehicles"), *templates, base))])])
    resolver = merge._Resolver(roots, [])
    lookup = resolver.root_lookup("cfgvehicles")
    for template in templates:
        assert resolver.props(roots["cfgvehicles"].classes[template.name.lower()], lookup)["itemscargosize"] == [2, 2]
    actual = roots["cfgvehicles"].classes["deepcrate"]
    assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([2, 2], False)


def test_equivalent_nested_scope_reuses_parent_resolution(monkeypatch):
    templates = _root_templates(32)
    base = _with(_class("ManyCopiesCrate"), _class("Cargo", templates[-1].name))
    variants = [_class(f"VariantCrate{i}", "ManyCopiesCrate") for i in range(5000)]
    roots = merge.build_roots([_addon("Addons/repeated_fixture.pbo", [_root(_with(_class("CfgVehicles"), *templates, base, *variants))])])
    resolver = merge._Resolver(roots, [])
    lookup = resolver.root_lookup("cfgvehicles")
    for template in templates:
        assert resolver.props(roots["cfgvehicles"].classes[template.name.lower()], lookup)["itemscargosize"] == [2, 2]
    folds = 0
    original = merge._fold
    def counted(ops, inherited):
        nonlocal folds
        folds += 1
        return original(ops, inherited)
    monkeypatch.setattr(merge, "_fold", counted)
    for variant in variants:
        actual = roots["cfgvehicles"].classes[variant.name.lower()]
        assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([2, 2], False)
    # All variants have an otherwise empty local scope and the same base. Recomputing each
    # of the 32 parent properties for every variant would perform 160,000 folds; at most
    # one chain per normalized equivalent lookup is enough. Allow a second bounded pass.
    assert folds <= 2 * len(templates), folds


def test_inherited_nested_cycle_warning_once_per_distinct_edge():
    def cyclic(name):
        return _with(_class(name), _class("Cargo", "Shelf"), _class("Shelf", "Cargo"))
    first, second = cyclic("FirstCrate"), cyclic("SecondCrate")
    variants = [_class(f"FirstVariant{i}", "FirstCrate") for i in range(250)]
    variants += [_class(f"SecondVariant{i}", "SecondCrate") for i in range(250)]
    roots = merge.build_roots([_addon("Addons/cycle_fixture.pbo", [_root(_with(_class("CfgVehicles"), first, second, *variants))])])
    resolver = merge._Resolver(roots, [])
    for name in (first.name, second.name, *(variant.name for variant in variants)):
        actual = roots["cfgvehicles"].classes[name.lower()]
        assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == (None, False)
    cycles = [warning for warning in resolver.warnings if "ciclo de herencia" in warning]
    # Each separate crate defines its own Cargo/Shelf nodes. Same warning text but two
    # distinct resolved recursive edges; inheriting either must not repeat its warning.
    assert len(cycles) == 2, len(cycles)

def test_irrelevant_nested_classes_do_not_repeat_warm_parent_resolution(monkeypatch):
    import tracemalloc

    templates = _root_templates(32)
    base = _with(_class("ManyCopiesCrate"), _class("Cargo", templates[-1].name))
    variants = [_with(_class(f"VariantCrate{i}", "ManyCopiesCrate"), _class("Unrelated"))
                for i in range(5000)]
    roots = merge.build_roots([_addon("Addons/repeated_fixture.pbo", [_root(
        _with(_class("CfgVehicles"), *templates, base, *variants))])])
    resolver = merge._Resolver(roots, [])
    lookup = resolver.root_lookup("cfgvehicles")
    for template in templates:
        assert resolver.props(roots["cfgvehicles"].classes[template.name.lower()], lookup)["itemscargosize"] == [2, 2]
    folds = 0
    original = merge._fold
    def counted(ops, inherited):
        nonlocal folds
        folds += 1
        return original(ops, inherited)
    monkeypatch.setattr(merge, "_fold", counted)
    tracemalloc.start()
    try:
        for variant in variants:
            actual = roots["cfgvehicles"].classes[variant.name.lower()]
            assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([2, 2], False)
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # The 5,000 local Unrelated classes cannot affect any template lookup.
    # Bound property folds AND retained/peak allocations, independent of memo representation.
    assert folds <= 64, folds
    assert retained < 8 * 1024 * 1024, retained
    assert peak < 12 * 1024 * 1024, peak


def test_nested_missing_parent_warns_once_across_root_and_equivalent_scopes():
    shared = _class("CargoTemplate", "Missing", itemsCargoSize=[2, 2])
    base = _with(_class("ManyCopiesCrate"), _class("Cargo", shared.name))
    separate = _with(_class("SeparateCrate"), _class("CargoTemplate", "MISSING", itemsCargoSize=[3, 3]),
                     _class("Cargo", "CargoTemplate"))
    variants = [_with(_class(f"VariantCrate{i}", "ManyCopiesCrate"), _class("Unrelated"))
                for i in range(5000)]
    roots = merge.build_roots([_addon("Addons/missing_fixture.pbo", [_root(
        _with(_class("CfgVehicles"), shared, base, separate, *variants))])])
    resolver = merge._Resolver(roots, [])
    lookup = resolver.root_lookup("cfgvehicles")
    assert resolver.props(roots["cfgvehicles"].classes["cargotemplate"], lookup)["itemscargosize"] == [2, 2]
    for variant in variants:
        actual = roots["cfgvehicles"].classes[variant.name.lower()]
        assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([2, 2], False)
    actual = roots["cfgvehicles"].classes["separatecrate"]
    assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([3, 3], False)
    missing = [w for w in resolver.warnings if "padre ausente" in w]
    # The duplicate warning text from a distinct node must not be suppressed.
    assert len(missing) == 2, len(missing)

def test_distinct_nested_parent_identity_is_correct_and_bounded():
    base = _with(_class("ManyCopiesCrate"), _class("Cargo", "CargoTemplate"))
    variants = [_with(_class(f"VariantCrate{i}", "ManyCopiesCrate"),
                     _class("CargoTemplate", itemsCargoSize=[i % 19 + 1, i % 23 + 1]))
                for i in range(5000)]
    roots = merge.build_roots([_addon("Addons/distinct_fixture.pbo", [_root(
        _with(_class("CfgVehicles"), base, *variants))])])
    resolver = merge._Resolver(roots, [])
    for i, variant in enumerate(variants):
        actual = roots["cfgvehicles"].classes[variant.name.lower()]
        assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([i % 19 + 1, i % 23 + 1], False)
    assert len(resolver._nested_memo) <= 128
    assert len(resolver._nested_contexts) <= 32
