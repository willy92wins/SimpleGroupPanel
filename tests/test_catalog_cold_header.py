from pathlib import Path

import pytest

from sgpanel.catalog import build_catalog, pbo
from . import pbofake
from .test_catalog_format import _config


def test_cold_catalog_parses_each_unchanged_pbo_header_once(tmp_path: Path, monkeypatch) -> None:
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    files = {
        "both.pbo": [("config.bin", _config(name="ColdCrate")), ("stringtable.csv", b"Language,English\nSTR_GENERIC,Label\n")],
        "config.pbo": [("config.bin", _config(name="ConfigCrate"))],
        "texts.pbo": [("stringtable.csv", b"Language,English\nSTR_OTHER,Other\n")],
    }
    for name, members in files.items():
        (addons / name).write_bytes(pbofake.build_pbo(members + [(f"data/object_{n:03}.paa", b"") for n in range(120)]))
    # This fixture exercises a previously settled index entry.
    _settle_fixture_archives(server)

    original = pbo.Pbo
    opened = []

    class Counted(original):
        def _parse_header(self, fh):
            opened.append(self.path.name)
            return super()._parse_header(fh)

    monkeypatch.setattr(pbo, "Pbo", Counted)
    cache = tmp_path / "cache"
    cold = build_catalog(server, [], cache)
    assert cold.state == "ready", cold.error
    assert cold.unreadable == []
    assert cold.lookup("ColdCrate") is not None
    assert cold.lookup("ConfigCrate") is not None
    assert sorted(opened) == sorted(files)
    opened.clear()
    warm = build_catalog(server, [], cache)
    assert warm.state == "ready", warm.error
    assert warm.fingerprint == cold.fingerprint
    assert warm.lookup("ColdCrate") == cold.lookup("ColdCrate")
    assert warm.lookup("ConfigCrate") == cold.lookup("ConfigCrate")
    assert opened == []

def test_failed_first_header_read_does_not_hide_independent_texts(tmp_path, monkeypatch):
    from .test_catalog_strings import _config as named_config
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    (addons / "control.pbo").write_bytes(pbofake.build_pbo([("config.bin", named_config("ControlCrate", "$STR_TITLE"))]))
    (addons / "provider.pbo").write_bytes(pbofake.build_pbo([("config.bin", named_config("ProviderCrate", "$STR_TITLE")), ("stringtable.csv", b"Language,English\nSTR_TITLE,Visible label\n")]))
    # This fixture exercises a previously settled index entry.
    _settle_fixture_archives(server)

    original = pbo.Pbo
    attempts = []

    class RetryHeader(original):
        def __init__(self, path, *args, **kwargs):
            if Path(path).name == "provider.pbo":
                attempts.append(1)
                if len(attempts) == 1:
                    raise pbo.PboError("temporary unavailable") from OSError("temporary unavailable")
            super().__init__(path, *args, **kwargs)

    monkeypatch.setattr(pbo, "Pbo", RetryHeader)
    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.unreadable == ["Addons/provider.pbo"]
    assert first.lookup("ControlCrate")["display_name"] == "Visible label"
    assert len(attempts) == 2
    second = build_catalog(server, [], cache)
    assert second.state == "ready", second.error
    assert second.unreadable == []
    assert second.lookup("ProviderCrate")["display_name"] == "Visible label"
    assert len(attempts) == 3


def test_changed_signature_does_not_reuse_prior_header(tmp_path, monkeypatch):
    import os
    from .test_catalog_strings import _config as named_config
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    path = addons / "changing.pbo"
    config = named_config("ChangingCrate", "$STR_TITLE")
    path.write_bytes(pbofake.build_pbo([("config.bin", config), ("stringtable.csv", b"Language,English\nSTR_TITLE,Old label\n")]))
    original = pbo.Pbo
    opens = []
    replaced = False

    class ChangingHeader(original):
        def _parse_header(self, fh):
            opens.append(self.path.name)
            return super()._parse_header(fh)

        def config_members(self):
            nonlocal replaced
            members = super().config_members()
            if not replaced:
                replaced = True
                stamp = path.stat()
                path.write_bytes(pbofake.build_pbo([("data/extra.paa", b"extra payload"), ("config.bin", config), ("stringtable.csv", b"Language,English\nSTR_TITLE,New label\n")]))
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000))
            return members

    monkeypatch.setattr(pbo, "Pbo", ChangingHeader)
    result = build_catalog(server, [], tmp_path / "cache")
    assert result.state == "ready", result.error
    assert result.lookup("ChangingCrate")["display_name"] == "New label"
    assert opens == ["changing.pbo", "changing.pbo"]

def test_failed_config_data_read_does_not_hide_independent_texts(tmp_path, monkeypatch):
    from .test_catalog_strings import _config as named_config
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    (addons / "control.pbo").write_bytes(pbofake.build_pbo([("config.bin", named_config("ControlCrate", "$STR_TITLE"))]))
    (addons / "provider.pbo").write_bytes(pbofake.build_pbo([("config.bin", named_config("ProviderCrate", "$STR_TITLE")), ("stringtable.csv", b"Language,English\nSTR_TITLE,Visible label\n")]))
    original = pbo.Pbo
    attempts = []

    class RetryMember(original):
        def config_members(self):
            if self.path.name == "provider.pbo":
                attempts.append(1)
                if len(attempts) == 1:
                    raise pbo.PboError("temporary unavailable") from OSError("temporary unavailable")
            return super().config_members()

    monkeypatch.setattr(pbo, "Pbo", RetryMember)
    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.unreadable == ["Addons/provider.pbo"]
    assert first.lookup("ControlCrate")["display_name"] == "Visible label"
    assert len(attempts) == 1
    second = build_catalog(server, [], cache)
    assert second.state == "ready", second.error
    assert second.unreadable == []
    assert second.lookup("ProviderCrate")["display_name"] == "Visible label"
    assert len(attempts) == 2


def test_individual_cold_side_keeps_warm_other_side(tmp_path, monkeypatch):
    import json
    from .test_catalog_strings import _config as named_config
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    path = addons / "both.pbo"
    path.write_bytes(pbofake.build_pbo([("config.bin", named_config("CacheCrate", "$STR_TITLE")), ("stringtable.csv", b"Language,English\nSTR_TITLE,Visible label\n")]))
    cache = tmp_path / "cache"
    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    original = pbo.Pbo
    opened = []

    class Counted(original):
        def _parse_header(self, fh):
            opened.append(self.path.name)
            return super()._parse_header(fh)

    monkeypatch.setattr(pbo, "Pbo", Counted)
    for key in ("Addons/both.pbo", "Addons/both.pbo#stringtable"):
        idx = cache / "index.json"
        payload = json.loads(idx.read_text(encoding="utf-8"))
        del payload["addons"][key]
        idx.write_text(json.dumps(payload), encoding="utf-8")
        opened.clear()
        rebuilt = build_catalog(server, [], cache)
        assert rebuilt.state == "ready", rebuilt.error
        assert rebuilt.to_json() == first.to_json()
        assert opened == ["both.pbo"]

def test_replaced_archive_same_size_mtime_does_not_reuse_prior_header(tmp_path, monkeypatch):
    import os
    from .test_catalog_strings import _config as named_config
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    path = addons / "changing.pbo"
    replacement = tmp_path / "replacement.pbo"
    config = named_config("ChangingCrate", "$STR_TITLE")
    table = b"Language,English\nSTR_TITLE,Visible label\n"
    path.write_bytes(pbofake.build_pbo([("config.bin", config), ("dummy_table.csv", table)]))
    replacement.write_bytes(pbofake.build_pbo([("config.bin", config), ("stringtable.csv", table)]))
    before = path.stat()
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert replacement.stat().st_size == before.st_size
    original = pbo.Pbo
    opens = []
    replaced = False

    class ReplacedHeader(original):
        def _parse_header(self, fh):
            opens.append(self.path.name)
            return super()._parse_header(fh)

        def config_members(self):
            nonlocal replaced
            members = super().config_members()
            if not replaced:
                replaced = True
                os.replace(replacement, path)
                now = path.stat()
                assert (now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
                assert (now.st_dev, now.st_ino) != (before.st_dev, before.st_ino)
            return members

    monkeypatch.setattr(pbo, "Pbo", ReplacedHeader)
    cache = tmp_path / "cache"
    result = build_catalog(server, [], cache)
    assert result.state == "ready", result.error
    assert result.lookup("ChangingCrate")["display_name"] == "Visible label"
    assert opens == ["changing.pbo", "changing.pbo"]
    warm = build_catalog(server, [], cache)
    assert warm.to_json() == result.to_json()

def test_unavailable_file_identity_falls_back_to_independent_headers(tmp_path, monkeypatch):
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    path = addons / "both.pbo"
    path.write_bytes(pbofake.build_pbo([("config.bin", _config(name="ColdCrate")), ("stringtable.csv", b"Language,English\nSTR_GENERIC,Label\n")]))
    original_fstat = pbo.os.fstat
    path_identity = (path.stat().st_dev, path.stat().st_ino)
    original_pbo = pbo.Pbo
    opened = []

    class NoIdentity:
        def __init__(self, stat):
            self.stat = stat
            self.st_ino = 0
        def __getattr__(self, name):
            return getattr(self.stat, name)

    def without_identity(fd):
        value = original_fstat(fd)
        return NoIdentity(value) if (value.st_dev, value.st_ino) == path_identity else value

    class Counted(original_pbo):
        def _parse_header(self, fh):
            opened.append(self.path.name)
            return super()._parse_header(fh)

    monkeypatch.setattr(pbo.os, "fstat", without_identity)
    monkeypatch.setattr(pbo, "Pbo", Counted)
    result = build_catalog(server, [], tmp_path / "cache")
    assert result.state == "ready", result.error
    assert result.lookup("ColdCrate") is not None
    assert opened == ["both.pbo", "both.pbo"]

def test_replacement_during_string_cache_lookup_reparses_opened_archive(tmp_path, monkeypatch):
    import os
    from sgpanel.catalog import store
    from .test_catalog_strings import _config as named_config
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    path = addons / "changing.pbo"
    replacement = tmp_path / "replacement.pbo"
    config = named_config("ChangingCrate", "$STR_TITLE")
    table = b"Language,English\nSTR_TITLE,Visible label\n"
    path.write_bytes(pbofake.build_pbo([("config.bin", config), ("dummy_table.csv", table)]))
    replacement.write_bytes(pbofake.build_pbo([("config.bin", config), ("stringtable.csv", table)]))
    before = path.stat()
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert replacement.stat().st_size == before.st_size
    old_lookup = store.Store.remembered_strings
    replaced = False

    def lookup_with_replacement(self, key, signature, **kwargs):
        nonlocal replaced
        if not replaced and key == "Addons/changing.pbo":
            replaced = True
            os.replace(replacement, path)
            now = path.stat()
            assert (now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
            assert (now.st_dev, now.st_ino) != (before.st_dev, before.st_ino)
        return old_lookup(self, key, signature, **kwargs)

    monkeypatch.setattr(store.Store, "remembered_strings", lookup_with_replacement)
    cache = tmp_path / "cache"
    cold = build_catalog(server, [], cache)
    assert replaced and cold.state == "ready", cold.error
    assert cold.lookup("ChangingCrate")["display_name"] == "Visible label"
    warm = build_catalog(server, [], cache)
    assert warm.to_json() == cold.to_json()


def test_in_place_header_write_after_second_fstat_is_read(tmp_path, monkeypatch):
    import os
    from .test_catalog_strings import _config as named_config
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    path = addons / "changing.pbo"
    config = named_config("ChangingCrate", "$STR_TITLE")
    table = b"Language,English\nSTR_TITLE,Visible label\n"
    old = pbofake.build_pbo([("config.bin", config), ("dummy_table.csv", table)], trailer=False)
    new = pbofake.build_pbo([("config.bin", config), ("stringtable.csv", table)], trailer=False)
    assert len(old) == len(new)
    start = old.index(b"dummy_table.csv")
    assert old[:start] + b"stringtable.csv" + old[start + 15:] == new
    path.write_bytes(old)
    before = path.stat()
    initial_identity = (before.st_dev, before.st_ino)
    original_fstat = pbo.os.fstat
    header_stats = 0

    def write_after_snapshot(fd):
        nonlocal header_stats
        snapshot = original_fstat(fd)
        if (snapshot.st_dev, snapshot.st_ino) == initial_identity:
            header_stats += 1
            if header_stats == 2:
                with path.open("r+b") as writer:
                    writer.seek(start)
                    writer.write(b"stringtable.csv")
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                after = path.stat()
                assert (after.st_dev, after.st_ino) == initial_identity
                assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
                assert path.read_bytes() == new
        return snapshot

    monkeypatch.setattr(pbo.os, "fstat", write_after_snapshot)
    cache = tmp_path / "cache"
    cold = build_catalog(server, [], cache)
    assert header_stats == 2 and cold.state == "ready", cold.error
    assert cold.lookup("ChangingCrate")["display_name"] == "Visible label"
    assert build_catalog(server, [], cache).to_json() == cold.to_json()


def test_transient_second_header_read_preserves_independent_retry(tmp_path, monkeypatch):
    from .test_catalog_strings import _config as named_config
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    archive = addons / "crate.pbo"
    config = named_config("AuditCrate", "$STR_TITLE")
    archive.write_bytes(pbofake.build_pbo([("config.bin", config), ("stringtable.csv", b"Language,English\nSTR_TITLE,Visible label\n")], trailer=False))
    original_open = open
    opens = 0

    class Fault:
        def __init__(self, fh):
            self.fh = fh
            self.failed = False
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.fh.close()
        def __getattr__(self, key):
            return getattr(self.fh, key)
        def read(self, n=-1):
            if not self.failed:
                self.failed = True
                raise OSError("temporary unavailable on second header read")
            return self.fh.read(n)

    def wrap(path, *args, **kwargs):
        nonlocal opens
        fh = original_open(path, *args, **kwargs)
        if Path(path) == archive:
            opens += 1
            if opens == 3:  # config header, config member, then independent string header
                return Fault(fh)
        return fh

    monkeypatch.setattr(pbo, "open", wrap, raising=False)
    cache = tmp_path / "cache"
    cold = build_catalog(server, [], cache)
    assert cold.state == "ready", cold.error
    assert cold.lookup("AuditCrate")["display_name"] is None
    warm = build_catalog(server, [], cache)
    assert warm.state == "ready", warm.error
    assert warm.lookup("AuditCrate")["display_name"] == "Visible label"


@pytest.mark.parametrize("cutoff", [8192, 2048])
def test_shortened_header_does_not_read_unrelated_body_on_reuse_probe(tmp_path, monkeypatch, cutoff):
    import os
    from .test_catalog_strings import _config as named_config
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    archive = addons / "crate.pbo"
    config = named_config("AuditCrate", "$STR_TITLE")
    table = b"Language,English\nSTR_TITLE,Visible label\n"
    old = pbofake.build_pbo([("config.bin", config), ("dummy_table.csv", table)] + [(f"data/object_{n:04}.paa", b"") for n in range(1000)], trailer=False)
    short = pbofake.build_pbo([("config.bin", config), ("stringtable.csv", table), ("filler.bin", b"")], trailer=False)
    new = pbofake.build_pbo([("config.bin", config), ("stringtable.csv", table), ("filler.bin", b"\0" * (len(old)-len(short)))], trailer=False)
    assert len(old) == len(new) and len(short) < cutoff and len(old) > cutoff
    archive.write_bytes(old)
    before = archive.stat()
    identity = (before.st_dev, before.st_ino)
    original_open = open
    original_fstat = pbo.os.fstat
    stats = 0
    switched = False

    class BodyFault:
        def __init__(self, fh):
            self.fh = fh
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.fh.close()
        def __getattr__(self, key):
            return getattr(self.fh, key)
        def read(self, n=-1):
            if switched and (n < 0 or self.fh.tell()+n > cutoff):
                raise OSError(f"fault restricted to unrelated body beyond {cutoff} bytes")
            return self.fh.read(n)

    def wrap(path, *args, **kwargs):
        fh = original_open(path, *args, **kwargs)
        return BodyFault(fh) if Path(path) == archive else fh

    def replace_after_snapshot(fd):
        nonlocal stats, switched
        snapshot = original_fstat(fd)
        if (snapshot.st_dev, snapshot.st_ino) == identity:
            stats += 1
            if stats == 2:
                with original_open(archive, "r+b") as writer:
                    writer.write(new)
                os.utime(archive, ns=(before.st_atime_ns, before.st_mtime_ns))
                now = archive.stat()
                assert (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns) == (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                switched = True
        return snapshot

    monkeypatch.setattr(pbo, "open", wrap, raising=False)
    monkeypatch.setattr(pbo.os, "fstat", replace_after_snapshot)
    cache = tmp_path / "cache"
    cold = build_catalog(server, [], cache)
    assert switched and cold.state == "ready", cold.error
    assert cold.lookup("AuditCrate")["display_name"] == "Visible label"
    assert build_catalog(server, [], cache).to_json() == cold.to_json()


def test_first_header_parse_does_not_require_redundant_tell(tmp_path, monkeypatch):
    archive = tmp_path / "crate.pbo"
    archive.write_bytes(pbofake.build_pbo([("config.cpp", b"class CfgVehicles {};")], trailer=False))
    original_open = open

    class TellFault:
        def __init__(self, fh):
            self.fh = fh
            self.calls = 0
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.fh.close()
        def __getattr__(self, key):
            return getattr(self.fh, key)
        def tell(self):
            self.calls += 1
            if self.calls > 1:
                raise OSError("synthetic redundant tell failure")
            return self.fh.tell()

    monkeypatch.setattr(pbo, "open", lambda path, *a, **kw: TellFault(original_open(path, *a, **kw)), raising=False)
    parsed = pbo.Pbo(archive)
    assert len(parsed.entries) == 1 and parsed.entries[0].name == "config.cpp"

@pytest.mark.parametrize("unsupported", [True, False])
def test_peek_unsupported_type_distinguishes_io_failure(tmp_path, monkeypatch, unsupported):
    import io
    class DerivedUnsupported(io.UnsupportedOperation):
        pass
    class UnsupportedOperation(OSError):
        pass
    fault = DerivedUnsupported("unsupported peek") if unsupported else UnsupportedOperation("real unrelated I/O failure")
    archive = tmp_path / "crate.pbo"
    archive.write_bytes(pbofake.build_pbo([("config.cpp", b"class CfgVehicles {};")], trailer=False))
    previous = pbo.Pbo(archive)
    original_open = open
    class PeekFault:
        def __init__(self, fh):
            self.fh = fh
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.fh.close()
        def __getattr__(self, key):
            return getattr(self.fh, key)
        def peek(self, n=0):
            raise fault
    monkeypatch.setattr(pbo, "open", lambda path, *a, **kw: PeekFault(original_open(path, *a, **kw)), raising=False)
    if unsupported:
        parsed = pbo.Pbo(archive, previous=previous)
        assert parsed.entries == previous.entries
    else:
        with pytest.raises(pbo.PboError) as caught:
            pbo.Pbo(archive, previous=previous)
        assert caught.value.__cause__ is fault


def _settle_fixture_archives(server: Path) -> None:
    import os
    import time

    stamp = time.time_ns() - 60_000_000_000
    for bundle in server.rglob("*.pbo"):
        os.utime(bundle, ns=(stamp, stamp))
