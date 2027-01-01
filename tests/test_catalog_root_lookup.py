import pytest
from unittest.mock import patch

from sgpanel.catalog import merge
from sgpanel.catalog.merge import Addon, _Resolver, build_entries
from sgpanel.catalog.rap import OP_SET, RapClass


def _node(name, parent=None, properties=None, classes=None, extern=False, deleted=False):
    node = RapClass(name=name)
    node.parent = parent
    node.ops = {
        prop.lower(): [(OP_SET, value)]
        for prop, value in (properties or {}).items()
    }
    node.classes = {}
    for child in classes or []:
        node.classes[child.name.lower()] = child
    node.extern = extern
    node.deleted = deleted
    return node


def _patches(required_by_patch):
    return _node(
        "CfgPatches",
        classes=[
            _node(patch, properties={"requiredAddons": list(required)})
            for patch, required in required_by_patch.items()
        ],
    )


def _addon(key, order, vehicles, patches=None, mod="decor"):
    top = []
    if patches is not None:
        top.append(patches)
    top.append(_node("CfgVehicles", classes=vehicles))
    return Addon(key=key, mod=mod, order=order, configs=[_node("config", classes=top)])


def _expected(name, display_name=None, size=None, cargo=None, ambiguous=False, mod="decor"):
    return {
        "name": name,
        "display_name": display_name,
        "size": size,
        "cargo": cargo,
        "cargo_ambiguous": ambiguous,
        "attachments": [],
        "slots": [],
        "qmax": None,
        "mod": mod,
    }


def test_empty_inputs_and_empty_addon_have_no_entries_or_lookups():
    calls = []
    original = _Resolver.root_lookup

    def spy(self, root_key):
        calls.append(root_key)
        return original(self, root_key)

    with patch.object(_Resolver, "root_lookup", spy):
        assert build_entries([]) == ({}, [])
        assert build_entries([Addon(key="empty", mod=None, order=0)]) == ({}, [])
    assert calls == []


def test_multiple_addons_keep_topological_order_and_output():
    base = _addon(
        "base",
        5,
        [_node("Crate", properties={"displayName": "Crate", "itemsize": [2, 2]})],
        patches=_patches({"DecorBase": []}),
        mod="base",
    )
    pack = _addon(
        "pack",
        0,
        [
            _node("Crate", properties={"displayName": "Painted Crate"}),
            _node("Barrel", properties={"displayName": "Barrel", "itemsize": [1, 3]}),
        ],
        patches=_patches({"DecorPack": ["DecorBase"]}),
        mod="pack",
    )

    entries, warnings = build_entries([pack, base])

    assert warnings == []
    assert list(entries) == ["crate", "barrel"]
    assert entries["crate"] == _expected(
        "Crate", display_name="Painted Crate", size=[2, 2], mod="pack"
    )
    assert entries["barrel"] == _expected(
        "Barrel", display_name="Barrel", size=[1, 3], mod="pack"
    )


def test_root_lookup_is_hoisted_once_for_decor_entries():
    vehicles = [
        _node(
            f"Decor{i:03d}",
            properties={"displayName": f"Decor {i}", "itemsize": [1, 2]},
        )
        for i in range(107)
    ]
    addon = _addon("decor", 0, vehicles)
    calls = []
    original = _Resolver.root_lookup

    def spy(self, root_key):
        calls.append(root_key)
        return original(self, root_key)

    with patch.object(_Resolver, "root_lookup", spy):
        entries, warnings = build_entries([addon])

    assert warnings == []
    assert len(entries) == 107
    assert list(entries)[0] == "decor000"
    # Baseline calls root_lookup twice per eligible entry here (214); candidate once.
    assert calls == ["cfgvehicles"]


@pytest.mark.parametrize("vehicle_order,extra_order", [(0, 1), (1, 0)])
def test_two_generic_roots_resolve_parents_independently_and_keep_collision_precedence(
    vehicle_order, extra_order
):
    vehicles = [
        _node(
            "SharedBase",
            properties={"displayName": "Vehicle Base", "itemsize": [2, 3]},
        ),
        _node(
            "VehicleChild",
            parent="SharedBase",
            properties={"displayName": "Vehicle Child"},
        ),
        _node(
            "CollisionCrate",
            properties={"displayName": "Vehicle Collision", "itemsize": [6, 7]},
        ),
    ]
    extra_root = [
        _node(
            "SharedBase",
            properties={"displayName": "Decor Base", "itemsize": [4, 5]},
        ),
        _node(
            "DecorChild",
            parent="SharedBase",
            properties={"displayName": "Decor Child"},
        ),
        _node(
            "CollisionCrate",
            properties={"displayName": "Decor Collision", "itemsize": [8, 9]},
        ),
    ]
    vehicle_addon = _addon("base", vehicle_order, vehicles, mod="base")
    extra_addon = Addon(
        key="decor",
        mod="decor",
        order=extra_order,
        configs=[
            _node(
                "config",
                classes=[_node("CfgDecor_Extra", classes=extra_root)],
            )
        ],
    )
    calls = []
    original = _Resolver.root_lookup

    def spy(self, root_key):
        calls.append(root_key)
        return original(self, root_key)

    with patch.object(merge, "ROOT_NAMES", ("cfgvehicles", "cfgdecor_extra")):
        with patch.object(_Resolver, "root_lookup", spy):
            entries, warnings = build_entries([vehicle_addon, extra_addon])

    assert warnings == []
    assert list(entries) == [
        "sharedbase",
        "vehiclechild",
        "collisioncrate",
        "decorchild",
    ]
    assert calls == ["cfgvehicles", "cfgdecor_extra"]
    assert entries["sharedbase"] == _expected(
        "SharedBase", display_name="Vehicle Base", size=[2, 3], mod="base"
    )
    assert entries["vehiclechild"] == _expected(
        "VehicleChild", display_name="Vehicle Child", size=[2, 3], mod="base"
    )
    assert entries["collisioncrate"] == _expected(
        "CollisionCrate",
        display_name="Vehicle Collision",
        size=[6, 7],
        mod="base",
    )
    assert entries["decorchild"] == _expected(
        "DecorChild", display_name="Decor Child", size=[4, 5], mod="decor"
    )


def test_missing_cyclic_parent_and_extern_deleted_preserve_warnings():
    vehicles = [
        _node("Orphan", parent="MissingBase", properties={"displayName": "Orphan"}),
        _node("CycleA", parent="CycleB", properties={"displayName": "A"}),
        _node("CycleB", parent="CycleA", properties={"displayName": "B"}),
        _node("ExternDecor", parent="Orphan", extern=True),
        _node("DeletedDecor", deleted=True),
    ]
    addon = _addon(
        "decor",
        0,
        vehicles,
        patches=_patches({"DecorTest": ["MissingAddon"]}),
    )

    entries, warnings = build_entries([addon])

    assert list(entries) == ["orphan", "cyclea", "cycleb"]
    assert warnings == [
        "decor: requiredAddons ausente «MissingAddon»",
        "Orphan: padre ausente «MissingBase»",
        "CycleB: ciclo de herencia con «CycleA»",
    ]
    assert entries["orphan"] == _expected("Orphan", display_name="Orphan")
    assert entries["cyclea"] == _expected("CycleA", display_name="A")
    assert entries["cycleb"] == _expected("CycleB", display_name="B")


def test_direct_nested_cargo_depth_and_ignored_flags():
    vehicles = [
        _node(
            "DirectCrate",
            properties={"displayName": "Direct Crate", "itemsCargoSize": [2, 3]},
        ),
        _node(
            "NestedCrate",
            classes=[_node("Cargo", properties={"itemsCargoSize": [4, 5]})],
        ),
        _node(
            "AmbiguousCrate",
            properties={"itemsCargoSize": [1, 6]},
            classes=[_node("Cargo", properties={"itemsCargoSize": [7, 8]})],
        ),
        _node(
            "DeepBase",
            classes=[_node("Cargo", properties={"itemsCargoSize": [9, 10]})],
        ),
        _node("DeepMiddle", parent="DeepBase"),
        _node("DeepChild", parent="DeepMiddle"),
        _node(
            "ExternCargo",
            classes=[
                _node(
                    "Cargo",
                    properties={"itemsCargoSize": [11, 12]},
                    extern=True,
                )
            ],
        ),
        _node(
            "DeletedCargo",
            classes=[
                _node(
                    "Cargo",
                    properties={"itemsCargoSize": [13, 14]},
                    deleted=True,
                )
            ],
        ),
    ]

    entries, warnings = build_entries([_addon("decor", 0, vehicles)])

    assert warnings == []
    assert list(entries) == [
        "directcrate",
        "nestedcrate",
        "ambiguouscrate",
        "deepbase",
        "deepmiddle",
        "deepchild",
        "externcargo",
        "deletedcargo",
    ]
    assert entries["directcrate"] == _expected(
        "DirectCrate", display_name="Direct Crate", cargo=[2, 3]
    )
    assert entries["nestedcrate"] == _expected("NestedCrate", cargo=[4, 5])
    assert entries["ambiguouscrate"] == _expected(
        "AmbiguousCrate", cargo=[1, 6], ambiguous=True
    )
    assert entries["deepbase"] == _expected("DeepBase", cargo=[9, 10])
    assert entries["deepmiddle"] == _expected("DeepMiddle", cargo=[9, 10])
    assert entries["deepchild"] == _expected("DeepChild", cargo=[9, 10])
    assert entries["externcargo"] == _expected("ExternCargo")
    assert entries["deletedcargo"] == _expected("DeletedCargo")


def test_direct_chain_default_still_creates_its_own_lookup():
    root = _node("CfgVehicles", classes=[
        _node("DecorBase"), _node("DecorChild", parent="DECORBASE")
    ])
    resolver = _Resolver({"cfgvehicles": root}, [])
    child = root.child("DecorChild")
    assert [n.name for n in resolver.chain("cfgvehicles", child)] == [
        "DecorChild", "DecorBase"
    ]


def test_empty_decor_root_preserves_empty_result():
    assert build_entries([_addon("empty_decor", 0, [])]) == ({}, [])
