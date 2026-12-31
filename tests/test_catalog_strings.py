"""Nombres en castellano: `stringtable.csv` de los PBO (`sgpanel/catalog/strings.py`).

Los CSV y los PBO de estos tests son sintéticos (`tests/pbofake.py`); el
oráculo real está en `test_catalog_real.py`, que se salta sin `SGPANEL_DAYZ_DIR`.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from sgpanel.catalog import build_catalog, merge, pbo, store, strings

from . import pbofake

HEADER = ("Language", "original", "english", "czech", "spanish")


def _csv(rows: list[dict[str, str]], header: tuple[str, ...] = HEADER) -> bytes:
    """`stringtable.csv` con la cabecera del juego y una fila por clave."""
    lines = [",".join(f'"{name}"' for name in header)]
    for row in rows:
        cells = [row.get("key", "")]
        cells += [row.get(name.lower(), "") for name in header[1:]]
        lines.append(",".join(f'"{cell}"' for cell in cells))
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def _config(name: str, display_name: str, size: tuple[int, int] = (2, 3)) -> bytes:
    builder = pbofake.RapBuilder()
    node = builder.cls("CfgVehicles").cls(name, "Clothing")
    node.set("displayName", display_name)
    node.set("itemSize", list(size))
    return builder.build()


def _server(tmp_path: Path, rows: list[dict[str, str]]) -> Path:
    """Servidor mínimo con los textos donde los pone el juego: `dta/languagecore.pbo`."""
    server = tmp_path / "server"
    (server / "Addons").mkdir(parents=True)
    (server / "dta").mkdir()
    (server / "dta" / "languagecore.pbo").write_bytes(
        pbofake.build_pbo([("stringtable.csv", _csv(rows))])
    )
    return server


# ---------------------------------------------------------------------------
# Tabla del CSV
# ---------------------------------------------------------------------------
def test_table_prefers_spanish_then_english_then_original() -> None:
    table = strings.parse_table(
        _csv(
            [
                {"key": "str_a", "spanish": "Camiseta", "english": "T-Shirt"},
                {"key": "str_b", "spanish": "", "english": "T-Shirt"},
                {"key": "str_c", "original": "T-Shirt"},
            ]
        )
    )
    assert table == {"str_a": "Camiseta", "str_b": "T-Shirt", "str_c": "T-Shirt"}


def test_table_drops_rows_without_any_text() -> None:
    table = strings.parse_table(_csv([{"key": "str_a", "spanish": "Camiseta"}, {"key": "str_b"}]))
    assert table == {"str_a": "Camiseta"}


def test_table_keeps_commas_and_newlines_inside_quotes() -> None:
    table = strings.parse_table(
        _csv([{"key": "str_a", "spanish": "Camiseta roja, de manga corta\ncon cuello"}])
    )
    assert table == {"str_a": "Camiseta roja, de manga corta\ncon cuello"}


def test_table_keeps_escaped_quotes_inside_quoted_fields() -> None:
    raw = b'Language,spanish\r\nstr_a,"Camiseta ""roja"""\r\n'
    assert strings.parse_table(raw) == {"str_a": 'Camiseta "roja"'}


def test_table_without_language_columns_is_dropped() -> None:
    assert strings.parse_table(_csv([{"key": "str_a"}], ("Language", "czech"))) is None
    assert strings.parse_table(b"") is None


def test_table_with_binary_junk_is_dropped() -> None:
    # Ni UTF-8 ni cp1252: un CSV que no es texto se ignora.
    assert strings.parse_table(bytes([0x81, 0x8D, 0x90, 0x9D])) is None


def test_table_accepts_utf8_bom() -> None:
    table = strings.parse_table(b"\xef\xbb\xbf" + _csv([{"key": "str_a", "spanish": "Camiseta"}]))
    assert table == {"str_a": "Camiseta"}


# ---------------------------------------------------------------------------
# Catálogo
# ---------------------------------------------------------------------------
def test_display_name_is_resolved_case_insensitively(tmp_path: Path) -> None:
    server = _server(
        tmp_path, [{"key": "str_cfgvehicles_tshirt_beige0", "spanish": "Camiseta beige"}]
    )
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("TShirt_Beige", "$STR_CfgVehicles_TShirt_Beige0"))])
    )
    catalog = build_catalog(server, [], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    entry = catalog.lookup("TShirt_Beige")
    assert entry is not None
    assert entry["display_name"] == "Camiseta beige"


def test_language_falls_back_to_english_and_original(tmp_path: Path) -> None:
    server = _server(
        tmp_path,
        [
            {"key": "str_english_only", "english": "Bandage"},
            {"key": "str_original_only", "original": "Rag"},
        ],
    )
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo(
            [
                (
                    "config.bin",
                    _config("BandageDressing", "$STR_english_only"),
                )
            ]
        )
    )
    (server / "Addons" / "rare.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Rag", "$STR_original_only"))])
    )
    catalog = build_catalog(server, [], tmp_path / "cache")
    assert catalog.lookup("BandageDressing")["display_name"] == "Bandage"
    assert catalog.lookup("Rag")["display_name"] == "Rag"


def test_missing_key_leaves_the_class_without_a_name(tmp_path: Path) -> None:
    server = _server(tmp_path, [{"key": "str_otra_cosa", "spanish": "Otra cosa"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Stranger", "$STR_cfgVehicles_stranger0"))])
    )
    catalog = build_catalog(server, [], tmp_path / "cache")
    entry = catalog.lookup("Stranger")
    assert entry is not None
    assert entry["display_name"] is None


def test_literal_display_name_is_untouched(tmp_path: Path) -> None:
    server = _server(tmp_path, [{"key": "str_literal", "spanish": "No me uses"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Literal", "Literal"))])
    )
    catalog = build_catalog(server, [], tmp_path / "cache")
    assert catalog.lookup("Literal")["display_name"] == "Literal"


def test_mod_overrides_a_vanilla_key(tmp_path: Path) -> None:
    server = _server(
        tmp_path, [{"key": "str_cfgvehicles_barrel_green0", "spanish": "Bidón"}]
    )
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Barrel_Green", "$STR_CfgVehicles_Barrel_Green0"))])
    )
    mod = tmp_path / "@Mod"
    (mod / "addons").mkdir(parents=True)
    (mod / "addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo(
            [
                (
                    "stringtable.csv",
                    _csv([{"key": "str_cfgvehicles_barrel_green0", "spanish": "Barril"}]),
                )
            ]
        )
    )
    catalog = build_catalog(server, [mod], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    assert catalog.mods == ["@Mod"]
    assert catalog.lookup("Barrel_Green")["display_name"] == "Barril"


def test_corrupt_stringtable_is_ignored(tmp_path: Path) -> None:
    server = _server(tmp_path, [])
    (server / "dta" / "languagecore.pbo").write_bytes(
        pbofake.build_pbo([("stringtable.csv", bytes([0x81, 0x8D, 0x90]))])
    )
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Barrel_Green", "$STR_cfgVehicles_Barrel_Green0"))])
    )
    catalog = build_catalog(server, [], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    assert catalog.unreadable == []
    entry = catalog.lookup("Barrel_Green")
    assert entry is not None and entry["display_name"] is None


# ---------------------------------------------------------------------------
# Caché
# ---------------------------------------------------------------------------
@pytest.fixture()
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    original = strings.parse_table

    def counting(data: bytes) -> "dict[str, str] | None":
        calls.append(len(data))
        return original(data)

    monkeypatch.setattr(strings, "parse_table", counting)
    return calls


def test_warm_start_does_not_reparse_the_csv(tmp_path: Path, parsed: list[int]) -> None:
    server = _server(tmp_path, [{"key": "str_camiseta", "spanish": "Camiseta"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("TShirt_Beige", "$STR_camiseta"))])
    )
    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.lookup("TShirt_Beige")["display_name"] == "Camiseta"
    assert len(parsed) == 1
    assert list(cache.glob("strings-*.json"))

    parsed.clear()
    second = build_catalog(server, [], cache)
    assert parsed == []
    assert second.fingerprint == first.fingerprint
    assert second.lookup("TShirt_Beige")["display_name"] == "Camiseta"

    # Sin el catálogo resuelto, pero con el índice: el sha del CSV sale del
    # índice (ni se relee el PBO) y la tabla, de `strings-<sha>.json`.
    for path in cache.glob("effective-*.json"):
        path.unlink()
    parsed.clear()
    third = build_catalog(server, [], cache)
    assert parsed == []
    assert third.fingerprint == first.fingerprint
    assert third.lookup("TShirt_Beige")["display_name"] == "Camiseta"


def test_changing_the_csv_invalidates_the_catalog(tmp_path: Path, parsed: list[int]) -> None:
    server = _server(tmp_path, [{"key": "str_camiseta", "spanish": "Camiseta"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("TShirt_Beige", "$STR_camiseta"))])
    )
    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.lookup("TShirt_Beige")["display_name"] == "Camiseta"

    (server / "dta" / "languagecore.pbo").write_bytes(
        pbofake.build_pbo(
            [
                (
                    "stringtable.csv",
                    _csv([{"key": "str_camiseta", "spanish": "Camiseta de lino"}]),
                )
            ]
        )
    )
    parsed.clear()
    second = build_catalog(server, [], cache)
    assert second.fingerprint != first.fingerprint
    assert second.lookup("TShirt_Beige")["display_name"] == "Camiseta de lino"
    assert len(parsed) == 1


# ---------------------------------------------------------------------------
# Regresiones de la revisión (orden, caché rota/ausente, CSV malformado, método)
# ---------------------------------------------------------------------------
def _patched_config(
    name: str,
    display_name: str,
    size: tuple[int, int],
    patch_name: str,
    required: tuple[str, ...] = (),
) -> bytes:
    builder = pbofake.RapBuilder()
    patch = builder.cls("CfgPatches").cls(patch_name)
    patch.set("requiredAddons", list(required))
    node = builder.cls("CfgVehicles").cls(name, "Clothing")
    node.set("displayName", display_name)
    node.set("itemSize", list(size))
    return builder.build()


def test_translations_follow_required_addons_order(tmp_path: Path) -> None:
    server = _server(tmp_path, [{"key": "str_demo", "spanish": "Camisa"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Demo", "$STR_demo"))])
    )
    mod = tmp_path / "@Mod"
    (mod / "Addons").mkdir(parents=True)
    # `a_override.pbo` va antes alfabéticamente, pero depende de `Base`.
    (mod / "Addons" / "a_override.pbo").write_bytes(
        pbofake.build_pbo(
            [
                ("config.bin", _patched_config("Demo", "$STR_demo", (4, 3), "Override", ("Base",))),
                ("stringtable.csv", _csv([{"key": "str_demo", "spanish": "Override"}])),
            ]
        )
    )
    (mod / "Addons" / "z_base.pbo").write_bytes(
        pbofake.build_pbo(
            [
                ("config.bin", _patched_config("Demo", "$STR_demo", (2, 3), "Base")),
                ("stringtable.csv", _csv([{"key": "str_demo", "spanish": "Base"}])),
            ]
        )
    )
    catalog = build_catalog(server, [mod], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    entry = catalog.lookup("Demo")
    assert entry is not None
    assert entry["size"] == [4, 3]
    assert entry["display_name"] == "Override"


def test_missing_strings_cache_is_recovered(tmp_path: Path) -> None:
    server = _server(tmp_path, [{"key": "str_demo", "spanish": "Camisa"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Demo", "$STR_demo"))])
    )
    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.lookup("Demo")["display_name"] == "Camisa"
    (sidecar,) = cache.glob("strings-*.json")

    sidecar.unlink()
    for path in cache.glob("effective-*.json"):
        path.unlink()
    recovered = build_catalog(server, [], cache)
    assert recovered.state == "ready", recovered.error
    assert recovered.lookup("Demo")["display_name"] == "Camisa"
    assert sidecar.is_file()


def test_corrupt_strings_cache_is_healed(tmp_path: Path) -> None:
    server = _server(tmp_path, [{"key": "str_demo", "spanish": "Camisa"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Demo", "$STR_demo"))])
    )
    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.lookup("Demo")["display_name"] == "Camisa"
    (sidecar,) = cache.glob("strings-*.json")

    sidecar.write_bytes(b"\xff")
    for path in cache.glob("effective-*.json"):
        path.unlink()
    healed = build_catalog(server, [], cache)
    assert healed.state == "ready", healed.error
    assert healed.lookup("Demo")["display_name"] == "Camisa"


def test_reader_revision_bump_keeps_translations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, [{"key": "str_demo", "spanish": "Camisa"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Demo", "$STR_demo"))])
    )
    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.lookup("Demo")["display_name"] == "Camisa"

    monkeypatch.setattr(store, "READER_REVISION", "catalog-b1-99")
    monkeypatch.setattr(merge, "READER_REVISION", "catalog-b1-99")
    upgraded = build_catalog(server, [], cache)
    assert upgraded.state == "ready", upgraded.error
    assert upgraded.fingerprint != first.fingerprint
    assert upgraded.lookup("Demo")["display_name"] == "Camisa"


@pytest.mark.parametrize(
    "malformed",
    [
        b"spanish,english\r\nstr_demo,Shirt\r\n",
        b'Language,spanish\r\nstr_demo,"Roto\r\nstr_other,Abrigo\r\n',
        b'Language,spanish\r\nstr_demo, "Roto\r\nstr_other,Abrigo\r\n',
        b'Language,spanish\r\nstr_demo,foo"bar\r\n',
        b'Language,spanish\r\nstr_demo, "Bueno"\r\n',
    ],
)
def test_malformed_csv_does_not_override_valid_vanilla(
    tmp_path: Path, malformed: bytes
) -> None:
    assert strings.parse_table(malformed) is None
    server = _server(tmp_path, [{"key": "str_demo", "spanish": "Camisa"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Demo", "$STR_demo"))])
    )
    mod = tmp_path / "@Mod"
    (mod / "Addons").mkdir(parents=True)
    (mod / "Addons" / "bad.pbo").write_bytes(
        pbofake.build_pbo([("stringtable.csv", malformed)])
    )
    catalog = build_catalog(server, [mod], tmp_path / "cache")
    assert catalog.state == "ready", catalog.error
    assert catalog.lookup("Demo")["display_name"] == "Camisa"


def test_unsupported_compression_method_is_not_read_or_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _server(tmp_path, [])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Demo", "$STR_demo"))])
    )
    big_csv = _csv([{"key": f"str_k{i}", "spanish": "Camisa"} for i in range(2000)])
    payload = bytearray(pbofake.build_pbo([("stringtable.csv", big_csv)]))
    marker = b"stringtable.csv\x00"
    struct.pack_into("<I", payload, payload.index(marker) + len(marker), 0x7F)
    (server / "dta" / "languagecore.pbo").write_bytes(bytes(payload))

    # This fixture exercises a previously settled index entry.
    _settle_fixture_archives(server)

    read_calls: list[str] = []
    bytes_read: list[int] = []
    original_read = pbo.Pbo.read
    original_open = open

    def counting_read(bundle: pbo.Pbo, entry: pbo.PboEntry) -> bytes:
        read_calls.append(entry.name)
        return original_read(bundle, entry)

    def tracking_open(file, mode="r", *args, **kwargs):
        handle = original_open(file, mode, *args, **kwargs)
        if mode == "rb" and Path(file).name == "languagecore.pbo":
            orig = handle.read

            class _Proxy:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return handle.__exit__(*exc)

                def seek(self, *a, **kw):
                    return handle.seek(*a, **kw)

                def tell(self):
                    return handle.tell()

                def fileno(self):
                    return handle.fileno()

                def read(self, n=-1):
                    data = orig(n)
                    bytes_read.append(len(data))
                    return data

            return _Proxy()
        return handle

    monkeypatch.setattr(pbo.Pbo, "read", counting_read)
    monkeypatch.setattr(pbo, "open", tracking_open, raising=False)

    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.lookup("Demo")["display_name"] is None
    # Ni siquiera en frío debe cargar el cuerpo de un miembro con método 0x7f.
    assert max(bytes_read, default=0) < len(big_csv)

    read_calls.clear()
    bytes_read.clear()
    second = build_catalog(server, [], cache)
    assert second.state == "ready", second.error
    assert second.fingerprint == first.fingerprint
    # En caliente, el fallo está recordado en el índice: ni abre ni llama a `read`.
    assert "stringtable.csv" not in read_calls
    assert bytes_read == []


def test_previous_reader_revision_cache_is_rebuilt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Una caché escrita con `catalog-b1-2` (orden antiguo) se invalida y reconstruye."""
    server = _server(tmp_path, [{"key": "str_demo", "spanish": "Camisa"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Demo", "$STR_demo"))])
    )
    mod = tmp_path / "@Mod"
    (mod / "Addons").mkdir(parents=True)
    (mod / "Addons" / "a_override.pbo").write_bytes(
        pbofake.build_pbo(
            [
                ("config.bin", _patched_config("Demo", "$STR_demo", (4, 3), "Override", ("Base",))),
                ("stringtable.csv", _csv([{"key": "str_demo", "spanish": "Override"}])),
            ]
        )
    )
    (mod / "Addons" / "z_base.pbo").write_bytes(
        pbofake.build_pbo(
            [
                ("config.bin", _patched_config("Demo", "$STR_demo", (2, 3), "Base")),
                ("stringtable.csv", _csv([{"key": "str_demo", "spanish": "Base"}])),
            ]
        )
    )
    cache = tmp_path / "cache"
    with monkeypatch.context() as old_env:
        old_env.setattr(store, "READER_REVISION", "catalog-b1-2")
        old_env.setattr(merge, "READER_REVISION", "catalog-b1-2")
        old = build_catalog(server, [mod], cache)
        assert old.state == "ready", old.error

    # Simula el resultado del orden antiguo (`eae5858`) guardado en `effective-*.json`.
    (old_effective,) = cache.glob("effective-*.json")
    stale_payload = json.loads(old_effective.read_text("utf-8"))
    stale_payload["classes"]["demo"]["display_name"] = "Base"
    old_effective.write_text(json.dumps(stale_payload), encoding="utf-8")

    rebuilt = build_catalog(server, [mod], cache)
    assert rebuilt.state == "ready", rebuilt.error
    assert rebuilt.fingerprint != old.fingerprint
    assert rebuilt.lookup("Demo")["display_name"] == "Override"
    for sidecar in cache.glob("strings-*.json"):
        assert json.loads(sidecar.read_text("utf-8"))["revision"] == merge.READER_REVISION


def test_transient_error_recovering_strings_is_retried_next_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un `PermissionError` al recuperar `strings-*.json` no fija `display_name=None` en caché."""
    server = _server(tmp_path, [{"key": "str_demo", "spanish": "Camisa"}])
    (server / "Addons" / "gear.pbo").write_bytes(
        pbofake.build_pbo([("config.bin", _config("Demo", "$STR_demo"))])
    )
    cache = tmp_path / "cache"
    # This fixture exercises a previously settled index entry.
    _settle_fixture_archives(server)

    baseline = build_catalog(server, [], cache)
    assert baseline.state == "ready", baseline.error
    assert baseline.lookup("Demo")["display_name"] == "Camisa"

    for pattern in ("strings-*.json", "effective-*.json"):
        for path in cache.glob(pattern):
            path.unlink()

    lang_pbo = server / "dta" / "languagecore.pbo"
    original_open = open
    faults_left = 1
    opens = 0

    def flaky_open(file, mode="r", *args, **kwargs):
        nonlocal faults_left, opens
        if Path(file) == lang_pbo:
            opens += 1
            if faults_left:
                faults_left -= 1
                raise PermissionError(13, "sharing violation", str(file))
        return original_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(pbo, "open", flaky_open, raising=False)

    degraded = build_catalog(server, [], cache)
    assert degraded.state == "ready", degraded.error
    assert faults_left == 0
    assert degraded.lookup("Demo")["display_name"] is None
    assert degraded.fingerprint != baseline.fingerprint
    assert list(cache.glob("effective-*.json")) == []

    opens = 0
    retried = build_catalog(server, [], cache)
    assert retried.state == "ready", retried.error
    assert opens > 0
    assert retried.lookup("Demo")["display_name"] == "Camisa"
    assert retried.fingerprint == baseline.fingerprint
    assert list(cache.glob("strings-*.json"))

    opens = 0
    warm = build_catalog(server, [], cache)
    assert warm.state == "ready", warm.error
    assert opens == 0
    assert warm.lookup("Demo")["display_name"] == "Camisa"


def _settle_fixture_archives(server: Path) -> None:
    import os
    import time

    stamp = time.time_ns() - 60_000_000_000
    for bundle in server.rglob("*.pbo"):
        os.utime(bundle, ns=(stamp, stamp))
