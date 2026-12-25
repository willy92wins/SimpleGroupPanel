"""Mezcla de addons: `requiredAddons`, ciclos, herencia, `Cargo` y `+=`.

Los addons se construyen como árboles `RapClass` en memoria: aquí se prueba la
mezcla, no el formato (eso está en `test_catalog_format.py`).
"""

from __future__ import annotations

from typing import Any

from sgpanel.catalog import merge
from sgpanel.catalog.rap import RapClass


def _class(name: str, parent: str = "", **props: Any) -> RapClass:
    node = RapClass(name=name, parent=parent)
    for key, value in props.items():
        if key.endswith("__append"):
            node.append(key[: -len("__append")], value)
        else:
            node.set(key, value)
    return node


def _with(node: RapClass, *children: RapClass) -> RapClass:
    for child in children:
        node.add(child)
    return node


def _root(*nodes: RapClass) -> RapClass:
    root = RapClass()
    for node in nodes:
        root.add(node)
    return root


def _patches(name: str, required: list[str] | None = None) -> RapClass:
    patches = RapClass(name="CfgPatches")
    patches.add(_class(name, requiredAddons=list(required or [])))
    return patches


def _addon(
    key: str,
    configs: list[RapClass],
    *,
    mod: str | None = None,
    order: int = 0,
) -> merge.Addon:
    return merge.Addon(key=key, mod=mod, order=order, configs=configs)


def _entries(addons: list[merge.Addon]) -> dict[str, dict[str, Any]]:
    entries, _warnings = merge.build_entries(addons)
    return entries


def _ordered(addons: list[merge.Addon]) -> list[merge.Addon]:
    """Reasigna `order` según la posición en la lista de mods."""
    return [
        _addon(addon.key, addon.configs, mod=addon.mod, order=index)
        for index, addon in enumerate(addons, start=1)
    ]


def _vehicle(name: str, parent: str = "", **props: Any) -> RapClass:
    return _with(_class("CfgVehicles"), _class(name, parent, **props))


def test_a_size_or_quantity_that_is_not_a_number_does_not_lose_the_catalogue() -> None:
    bad = _vehicle("Bad", itemSize=[float("nan"), 1.0], varQuantityMax=float("inf"))
    good = _vehicle("Good", itemSize=[2, 3])
    entries = _entries([_addon("@M/addons/a.pbo", [_root(bad)]), _addon("@N/addons/b.pbo", [_root(good)])])
    assert entries["bad"]["size"] is None and entries["bad"]["qmax"] is None
    assert entries["good"]["size"] == [2, 3]


def test_required_addons_wins_over_reversed_mod_order() -> None:
    base = _addon(
        "@Base/addons/base.pbo",
        [_root(_patches("Base_Addon"), _vehicle("Thing", itemSize=[1, 1]))],
        mod="@Base",
        order=2,
    )
    over = _addon(
        "@Over/addons/over.pbo",
        [_root(_patches("Over_Addon", ["Base_Addon"]), _vehicle("Thing", itemSize=[2, 2]))],
        mod="@Over",
        order=1,
    )
    entries = _entries([over, base])  # la lista de mods va al revés
    assert entries["thing"]["size"] == [2, 2]
    assert entries["thing"]["mod"] == "@Over"


def test_without_dependency_wins_the_mod_list_order() -> None:
    first = _addon("@A/addons/a.pbo", [_root(_vehicle("X", itemSize=[1, 1]))], mod="@A")
    second = _addon("@B/addons/b.pbo", [_root(_vehicle("X", itemSize=[2, 2]))], mod="@B")
    assert _entries(_ordered([first, second]))["x"]["size"] == [2, 2]
    assert _entries(_ordered([second, first]))["x"]["size"] == [1, 1]


def test_cycle_falls_back_to_list_order_and_warns() -> None:
    a = _addon(
        "@A/addons/a.pbo",
        [_root(_patches("A_Addon", ["B_Addon"]), _vehicle("X", itemSize=[1, 1]))],
        mod="@A",
    )
    b = _addon(
        "@B/addons/b.pbo",
        [_root(_patches("B_Addon", ["A_Addon"]), _vehicle("X", itemSize=[2, 2]))],
        mod="@B",
    )
    entries, warnings = merge.build_entries(_ordered([a, b]))
    assert entries["x"]["size"] == [2, 2]
    assert any("ciclo" in warning for warning in warnings)


def test_base_override_reaches_derived_classes() -> None:
    vanilla = _addon(
        "Addons/gear.pbo",
        [
            _root(
                _with(
                    _class("CfgVehicles"),
                    _class("Base", itemSize=[1, 1]),
                    _class("Derived", "Base"),
                )
            )
        ],
    )
    mod = _addon(
        "@Mod/addons/gear.pbo",
        [_root(_vehicle("Base", itemSize=[3, 4]))],
        mod="@Mod",
    )
    entries = _entries(_ordered([vanilla, mod]))
    assert entries["base"]["size"] == [3, 4]
    assert entries["derived"]["size"] == [3, 4]
    assert entries["derived"]["mod"] is None
    assert entries["base"]["mod"] == "@Mod"


def test_new_mod_object_inherits_from_vanilla() -> None:
    vanilla = _addon(
        "Addons/gear.pbo",
        [_root(_vehicle("Base", itemSize=[5, 5], attachments=["A"]))],
    )
    mod = _addon(
        "@Mod/addons/gear.pbo",
        [_root(_vehicle("Fancy", "Base", displayName="Fancy"))],
        mod="@Mod",
    )
    entries = _entries(_ordered([vanilla, mod]))
    assert entries["fancy"]["size"] == [5, 5]
    assert entries["fancy"]["attachments"] == ["A"]
    assert entries["fancy"]["display_name"] == "Fancy"
    assert entries["fancy"]["mod"] == "@Mod"


def test_append_concatenates_with_the_inherited_value() -> None:
    vanilla = _addon(
        "Addons/gear.pbo",
        [
            _root(
                _with(
                    _class("CfgVehicles"),
                    _class("Base", attachments=["A"]),
                    _class("Derived", "Base"),
                )
            )
        ],
    )
    mod = _addon(
        "@Mod/addons/gear.pbo",
        [_root(_vehicle("Base", attachments__append=["B", "C"]))],
        mod="@Mod",
    )
    entries = _entries(_ordered([vanilla, mod]))
    assert entries["base"]["attachments"] == ["A", "B", "C"]
    assert entries["derived"]["attachments"] == ["A", "B", "C"]


def test_cargo_comes_from_the_cargo_subclass_and_is_inherited() -> None:
    barrel = _class("Barrel", itemSize=[10, 15])
    barrel.add(_class("Cargo", itemSize=[10, 15], itemsCargoSize=[10, 15]))
    vanilla = _addon(
        "Addons/gear.pbo",
        [
            _root(
                _with(
                    _class("CfgVehicles"),
                    barrel,
                    _class("Barrel_Green", "Barrel"),
                )
            )
        ],
    )
    entries = _entries([vanilla])
    assert entries["barrel"]["cargo"] == [10, 15]
    assert entries["barrel"]["cargo_ambiguous"] is False
    assert entries["barrel_green"]["cargo"] == [10, 15]


def test_direct_cargo_and_cargo_class_at_same_level_is_ambiguous() -> None:
    node = _class("Ambiguous", itemsCargoSize=[2, 2])
    node.add(_class("Cargo", itemsCargoSize=[3, 3]))
    entries = _entries(
        [_addon("Addons/x.pbo", [_root(_with(_class("CfgVehicles"), node))])]
    )
    assert entries["ambiguous"]["cargo"] == [2, 2]
    assert entries["ambiguous"]["cargo_ambiguous"] is True


def test_nearest_grid_in_the_chain_wins() -> None:
    base = _class("Base", itemsCargoSize=[4, 4])
    derived = _class("Derived", "Base")
    derived.add(_class("Cargo", itemsCargoSize=[5, 5]))
    entries = _entries(
        [_addon("Addons/x.pbo", [_root(_with(_class("CfgVehicles"), base, derived))])]
    )
    assert entries["base"]["cargo"] == [4, 4]
    assert entries["derived"]["cargo"] == [5, 5]

    base = _class("Base", itemsCargoSize=[6, 6])
    derived = _class("Derived", "Base", itemsCargoSize=[7, 7])
    entries = _entries(
        [_addon("Addons/y.pbo", [_root(_with(_class("CfgVehicles"), base, derived))])]
    )
    assert entries["derived"]["cargo"] == [7, 7]


def test_delete_removes_the_class() -> None:
    vanilla = _addon(
        "Addons/x.pbo",
        [_root(_with(_class("CfgVehicles"), _class("Gone", itemSize=[1, 1])))],
    )
    mod = _addon(
        "@Mod/addons/x.pbo",
        [_root(_with(_class("CfgVehicles"), RapClass(name="Gone", deleted=True)))],
        mod="@Mod",
    )
    entries = _entries(_ordered([vanilla, mod]))
    assert "gone" not in entries


def test_reopen_is_case_insensitive_and_keeps_the_canonical_name() -> None:
    first = _addon(
        "Addons/x.pbo",
        [_root(_with(_class("CfgVehicles"), _class("CaseThing", itemSize=[1, 2])))],
    )
    second = _addon(
        "@Mod/addons/x.pbo",
        [_root(_with(_class("cfgvehicles"), _class("casething", attachments=["Z"])))],
        mod="@Mod",
    )
    entries = _entries(_ordered([first, second]))
    assert [entry["name"] for entry in entries.values()] == ["CaseThing"]
    assert entries["casething"]["size"] == [1, 2]
    assert entries["casething"]["attachments"] == ["Z"]
    assert entries["casething"]["mod"] == "@Mod"


def test_empty_array_overrides_the_inherited_one() -> None:
    vanilla = _addon(
        "Addons/x.pbo",
        [
            _root(
                _with(
                    _class("CfgVehicles"),
                    _class("Base", attachments=["A"]),
                    _class("Derived", "Base"),
                )
            )
        ],
    )
    mod = _addon(
        "@Mod/addons/x.pbo",
        [_root(_vehicle("Base", attachments=[]))],
        mod="@Mod",
    )
    entries = _entries(_ordered([vanilla, mod]))
    assert entries["base"]["attachments"] == []
    assert entries["derived"]["attachments"] == []


def test_inheritance_cycle_is_cut() -> None:
    first = _class("A", "B", itemSize=[1, 1])
    second = _class("B", "A", itemSize=[2, 2])
    entries, warnings = merge.build_entries(
        [_addon("Addons/x.pbo", [_root(_with(_class("CfgVehicles"), first, second))])]
    )
    assert entries["a"]["size"] == [1, 1]
    assert entries["b"]["size"] == [2, 2]
    assert any("ciclo de herencia" in warning for warning in warnings)


def test_missing_parent_is_annotated_and_keeps_own_props() -> None:
    entries, warnings = merge.build_entries(
        [
            _addon(
                "Addons/x.pbo",
                [_root(_vehicle("Orphan", "NoSuchBase", itemSize=[2, 2]))],
            )
        ]
    )
    assert entries["orphan"]["size"] == [2, 2]
    assert any("padre ausente" in warning for warning in warnings)


def test_extracted_fields() -> None:
    entry = _entries(
        [
            _addon(
                "Addons/x.pbo",
                [
                    _root(
                        _vehicle(
                            "Fields",
                            itemSize=[2, 3],
                            displayName="$STR_cfgVehicles_Fields0",
                            inventorySlot=["Body", "Vest"],
                            varQuantityMax=6.0,
                            attachments=["A"],
                        )
                    )
                ],
            )
        ]
    )["fields"]
    assert entry["display_name"] is None
    assert entry["slots"] == ["Body", "Vest"]
    assert entry["qmax"] == 6
    assert entry["attachments"] == ["A"]

    literal = _entries(
        [_addon("Addons/y.pbo", [_root(_vehicle("Literal", displayName="Literal"))])]
    )
    assert literal["literal"]["display_name"] == "Literal"


def test_display_name_reference_is_resolved_with_the_texts_table() -> None:
    addons = [
        _addon(
            "Addons/x.pbo",
            [_root(_vehicle("Fields", displayName="$STR_CfgVehicles_Fields0"))],
        )
    ]
    entries, _warnings = merge.build_entries(addons, {"str_cfgvehicles_fields0": "Campos"})
    assert entries["fields"]["display_name"] == "Campos"
    # La tabla manda: sin la clave (o sin tabla) la clase se queda sin nombre.
    entries, _warnings = merge.build_entries(addons, {"otra_clave": "Otra"})
    assert entries["fields"]["display_name"] is None
    entries, _warnings = merge.build_entries(addons)
    assert entries["fields"]["display_name"] is None
