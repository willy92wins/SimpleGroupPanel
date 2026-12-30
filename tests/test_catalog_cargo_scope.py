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