"""Formato de los PBO y de los configs: cabecera, `Cprs`, `raP` y `config.cpp`.

Todo se genera con `tests/pbofake.py`: ni un byte de los PBO reales entra aquí
(eso es `test_catalog_real.py`, que se salta sin `SGPANEL_DAYZ_DIR`).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sgpanel.catalog import build_catalog, mods_from_cmdline, pbo, rap, read_mods_config

from . import pbofake


def _config(item_size: tuple[int, int] = (2, 3), name: str = "Crate") -> bytes:
    builder = pbofake.RapBuilder()
    patches = builder.cls("CfgPatches")
    patch = patches.cls("Test_Addon")
    patch.set("units", [])
    patch.set("requiredAddons", [])
    vehicles = builder.cls("CfgVehicles")
    node = vehicles.cls(name, "Clothing")
    node.set("scope", 2)
    node.set("itemSize", list(item_size))
    return builder.build()


def _server(tmp_path: Path) -> Path:
    server = tmp_path / "server"
    (server / "Addons").mkdir(parents=True)
    return server


def test_a_config_nested_too_deep_only_loses_its_addon(tmp_path: Path) -> None:
    server = _server(tmp_path)
    deep = "".join(f"class C{n} {{ " for n in range(2000)) + "};" * 2000
    for name, member in (("good", ("config.bin", _config((2, 3), "Good"))), ("deep", ("config.cpp", deep.encode()))):
        (server / "Addons" / f"{name}.pbo").write_bytes(pbofake.build_pbo([member]))
    catalog = build_catalog(server, [], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    assert catalog.unreadable == ["Addons/deep.pbo"]
    assert catalog.lookup("Good") is not None


@pytest.mark.parametrize("compress", [False, True])
def test_pbo_plain_and_cprs(tmp_path: Path, compress: bool) -> None:
    server = _server(tmp_path)
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config((2, 3)))], compress=compress)
    )
    catalog = build_catalog(server, [], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    assert catalog.unreadable == []
    entry = catalog.lookup("crate")
    assert entry is not None
    assert entry["size"] == [2, 3]


def test_cprs_roundtrip_uses_backreferences(tmp_path: Path) -> None:
    payload = b"repetitive-payload-" * 40
    packed = pbofake.lzss_compress(payload)
    assert len(packed) < len(payload)
    assert pbo.lzss_expand(packed, len(payload)) == payload


def test_cprs_member_roundtrip_in_pbo(tmp_path: Path) -> None:
    server = _server(tmp_path)
    member = _config((2, 3))
    path = server / "Addons" / "gear.pbo"
    path.write_bytes(pbofake.build_pbo([("config.bin", member)], compress=True))
    parsed = pbo.Pbo(path)
    assert [(name, len(data)) for name, data in parsed.config_members()] == [
        ("config.bin", len(member))
    ]


def test_lzss_reference_before_start_fills_spaces() -> None:
    # flag 0x00 + (dist=1, len=3): la referencia cae antes del inicio.
    assert pbo.lzss_expand(bytes([0x00, 0x01, 0x00]), 3) == b"   "
    assert pbo.lzss_expand(pbofake.lzss_spaces(6), 6) == b"      "


def test_rap_compressed_as_whole_file(tmp_path: Path) -> None:
    raw = _config((4, 5), name="PackedCrate")
    packed = pbofake.lzss_compress(raw)
    assert not packed.startswith(rap.MAGIC)
    tree = rap.parse_config(packed)
    assert tree.child("CfgVehicles") is not None

    server = _server(tmp_path)
    (server / "Addons" / "packed.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", packed)])
    )
    catalog = build_catalog(server, [], tmp_path / "cache")
    entry = catalog.lookup("PackedCrate")
    assert entry is not None and entry["size"] == [4, 5]


def test_rap_entry_types() -> None:
    builder = pbofake.RapBuilder()
    vehicles = builder.cls("CfgVehicles")
    node = vehicles.cls("Mixed", "Clothing")
    node.extern("ExternBase")
    node.delete("Removed")
    node.set("displayName", "Mixed")
    node.set("varQuantityMax", 7)
    node.set("weight", 1.5)
    node.set("itemSize", [1, [2, 3]])
    node.append("attachments", ["A"])

    tree = rap.parse_config(builder.build())
    vehicles_tree = tree.child("CfgVehicles")
    assert vehicles_tree is not None
    mixed = vehicles_tree.child("Mixed")
    assert mixed is not None
    assert mixed.parent == "Clothing"
    assert "externbase" in mixed.classes and mixed.classes["externbase"].extern
    assert "removed" in mixed.classes and mixed.classes["removed"].deleted
    assert mixed.own("displayname") == "Mixed"
    assert mixed.own("varquantitymax") == 7
    assert abs(mixed.own("weight") - 1.5) < 1e-6
    assert mixed.own("itemsize") == [1, [2, 3]]
    assert mixed.ops["attachments"] == [("append", ["A"])]


def test_pbo_truncated_is_own_exception_and_unreadable(tmp_path: Path) -> None:
    server = _server(tmp_path)
    good = pbofake.build_pbo([("config.bin", _config((2, 3), "Good"))])
    broken = pbofake.build_pbo([("config.bin", _config((6, 6), "Broken"))])
    (server / "Addons" / "good.pbo").write_bytes(good)
    (server / "Addons" / "broken.pbo").write_bytes(broken[: len(broken) // 3])

    with pytest.raises(pbo.PboError):
        pbo.Pbo(server / "Addons" / "broken.pbo")

    catalog = build_catalog(server, [], tmp_path / "cache")
    assert catalog.state == "ready"
    assert catalog.unreadable == ["Addons/broken.pbo"]
    assert catalog.lookup("Good") is not None
    assert catalog.lookup("Broken") is None


def test_pbo_truncated_header(tmp_path: Path) -> None:
    path = tmp_path / "cut.pbo"
    path.write_bytes(pbofake.build_pbo([("config.bin", _config())])[:16])
    with pytest.raises(pbo.PboError):
        pbo.Pbo(path)


def test_config_cpp_text_and_partial(tmp_path: Path) -> None:
    server = tmp_path / "server"
    server.mkdir()
    mod = tmp_path / "@CppMod"
    (mod / "addons").mkdir(parents=True)
    cpp = """
        // Config de prueba
        class CfgPatches { class Cpp_Mod { units[] = {}; requiredAddons[] = {}; }; };
        #include "extra.cpp"
        class CfgVehicles {
            class Tester: Clothing {
                scope = 2;
                displayName = "Tester";
                itemSize[] = {4, 5};
                attachments[] = {"A", "B"};
            };
        };
    """
    (mod / "addons" / "data.pbo").write_bytes(
        pbofake.build_pbo([("config.cpp", cpp.encode("utf-8"))])
    )
    catalog = build_catalog(server, [mod], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    entry = catalog.lookup("Tester")
    assert entry is not None
    assert entry["display_name"] == "Tester"
    assert entry["size"] == [4, 5]
    assert entry["attachments"] == ["A", "B"]
    assert catalog.mods == ["@CppMod"]
    assert catalog.partial_addons == ["@CppMod/addons/data.pbo"]


def test_config_cpp_without_preprocessor_is_not_partial(tmp_path: Path) -> None:
    server = tmp_path / "server"
    server.mkdir()
    mod = tmp_path / "@PlainMod"
    (mod / "addons").mkdir(parents=True)
    cpp = """
        class CfgVehicles {
            class Plain: Clothing { itemSize[] = {1, 2}; };
        };
    """
    (mod / "addons" / "plain.pbo").write_bytes(
        pbofake.build_pbo([("config.cpp", cpp.encode("utf-8"))])
    )
    catalog = build_catalog(server, [mod], tmp_path / "cache")
    assert catalog.partial_addons == []
    entry = catalog.lookup("Plain")
    assert entry is not None and entry["size"] == [1, 2]


def test_to_json_matches_frozen_shape(tmp_path: Path) -> None:
    server = _server(tmp_path)
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config((2, 3)))])
    )
    document = build_catalog(server, [], tmp_path / "cache").to_json()
    assert set(document) == {"schema", "fingerprint", "mods", "unreadable", "classes"}
    assert document["schema"] == 1
    entry = document["classes"]["crate"]
    assert set(entry) == {
        "name",
        "display_name",
        "size",
        "cargo",
        "cargo_ambiguous",
        "attachments",
        "slots",
        "qmax",
        "mod",
    }
    frozen = Path(__file__).resolve().parent / "fixtures" / "inventory_db" / "catalog_min.json"
    assert set(document) == set(__import__("json").loads(frozen.read_text("utf-8"))) - {"note"}


def test_mods_from_cmdline_order_quotes_and_separators(tmp_path: Path) -> None:
    server = tmp_path / "server"
    server.mkdir()
    absolute = tmp_path / "@Abs"
    cmdline = (
        '"C:\\DayZ\\DayZServer_x64.exe" -port=2302 '
        '-mod="@Local;sub\\@Quoted" -serverMod=@ServerMod '
        f'-Mod="{absolute}"'
    )
    mods = mods_from_cmdline(cmdline, server)
    assert mods == [
        server / "@Local",
        server / "sub" / "@Quoted",
        absolute,
        server / "@ServerMod",
    ]


def test_mods_from_cmdline_without_flags(tmp_path: Path) -> None:
    assert mods_from_cmdline('"DayZServer_x64.exe" -port=2302', tmp_path) == []
    assert mods_from_cmdline("", tmp_path) == []


def test_read_mods_config(tmp_path: Path) -> None:
    server = tmp_path / "server"
    server.mkdir()
    config = tmp_path / "panel.toml"
    config.write_text(
        '[dayz]\nmods = ["@A", "C:/mods/@B"]\n', encoding="utf-8"
    )
    mods = read_mods_config(config, server)
    assert mods is not None
    assert mods[0] == server / "@A"
    assert str(mods[1]).replace("\\", "/") == "C:/mods/@B"


def test_read_mods_config_without_key(tmp_path: Path) -> None:
    config = tmp_path / "panel.toml"
    config.write_text("[dayz]\nserver_dir = 'C:/DayZ'\n", encoding="utf-8")
    assert read_mods_config(config, tmp_path) is None
    assert read_mods_config(tmp_path / "missing.toml", tmp_path) is None


def test_mod_directory_is_found_case_insensitively(tmp_path: Path) -> None:
    server = tmp_path / "server"
    server.mkdir()
    mod = tmp_path / "@CaseMod"
    (mod / "Addons").mkdir(parents=True)
    (mod / "Addons" / "gear.PBO").write_bytes(
        pbofake.build_pbo([("CONFIG.BIN", _config((3, 4), "CaseCrate"))])
    )
    catalog = build_catalog(server, [mod], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    assert catalog.mods == ["@CaseMod"]
    entry = catalog.lookup("CaseCrate")
    assert entry is not None and entry["size"] == [3, 4]


@pytest.mark.parametrize("name", ["config.bin", "stringtable.csv"])
def test_cprs_zero_data_positive_size_is_truncated(tmp_path: Path, name: str) -> None:
    import struct

    def archive(method: int, original_size: int) -> pbo.Pbo:
        version = b"\0" + struct.pack("<5I", pbo.METHOD_VERS, 0, 0, 0, 0) + b"\0"
        entry = name.encode("ascii") + b"\0" + struct.pack("<5I", method, original_size, 0, 0, 0)
        end = b"\0" + struct.pack("<5I", 0, 0, 0, 0, 0)
        path = tmp_path / "gear.pbo"
        path.write_bytes(version + entry + end)
        return pbo.Pbo(path)

    def read_member(archive: pbo.Pbo) -> bytes:
        [entry] = archive.entries
        assert entry.name == name and entry.data_size == 0
        return archive.read(entry)

    with pytest.raises(pbo.PboError, match="miembro Cprs truncado"):
        read_member(archive(pbo.METHOD_PACKED, 12))

    for method in (pbo.METHOD_PACKED, pbo.METHOD_UNCOMPRESSED):
        assert read_member(archive(method, 0)) == b""
