from pathlib import Path

import pytest

from sgpanel.catalog import build_catalog, store

from . import pbofake
from .test_catalog_cache import _config
from .test_catalog_strings import _csv, _config as _named_config


@pytest.mark.parametrize("kind", ["config", "text"])
def test_effective_cache_identity_survives_file_update_during_materialization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
):
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    cache = tmp_path / "cache"
    path = addons / "generic.pbo"
    if kind == "config":
        old = pbofake.build_pbo([("config.bin", _config("Fixture", (2, 3)))])
        new = pbofake.build_pbo([("config.bin", _config("Fixture", (8, 9)))])
        field, old_value, new_value = "size", [2, 3], [8, 9]
        evict = ("addon-*.json", "effective-*.json")
    else:
        cfg = _named_config("Fixture", "$STR_demo")
        old = pbofake.build_pbo([("config.bin", cfg), ("stringtable.csv", _csv([
            {"key": "str_demo", "spanish": "Original"}
        ]))])
        new = pbofake.build_pbo([("config.bin", cfg), ("stringtable.csv", _csv([
            {"key": "str_demo", "spanish": "Revised"}
        ]))])
        field, old_value, new_value = "display_name", "Original", "Revised"
        evict = ("strings-*.json", "effective-*.json")
    path.write_bytes(old)
    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.lookup("Fixture")[field] == old_value
    # Retain the index, but emulate ordinary eviction of parsed and effective artifacts.
    for pattern in evict:
        for artifact in cache.glob(pattern):
            artifact.unlink()
    original = store.Store.load_effective
    fired = False

    def update_during_build(self, fingerprint):
        nonlocal fired
        if not fired:
            fired = True
            path.write_bytes(new)
        return original(self, fingerprint)

    with monkeypatch.context() as scoped:
        scoped.setattr(store.Store, "load_effective", update_during_build)
        raced = build_catalog(server, [], cache)
    assert fired
    # Restore the original archive by normal write, then verify the effective
    # cache has not been published under the old fingerprint with new content.
    path.write_bytes(old)
    restored = build_catalog(server, [], cache)
    assert restored.state == "ready", restored.error
    assert restored.fingerprint == first.fingerprint
    assert restored.lookup("Fixture")[field] == old_value
    if raced.state == "ready" and raced.fingerprint == first.fingerprint:
        assert raced.lookup("Fixture")[field] == old_value

    # Both versions are still usable on subsequent ordinary builds.
    path.write_bytes(new)
    updated = build_catalog(server, [], cache)
    assert updated.state == "ready", updated.error
    assert updated.lookup("Fixture")[field] == new_value
    assert updated.fingerprint != first.fingerprint
    warm = build_catalog(server, [], cache)
    assert warm.state == "ready", warm.error
    assert warm.fingerprint == updated.fingerprint
    assert warm.lookup("Fixture")[field] == new_value


def test_transient_config_reread_is_not_cached_as_permanently_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sgpanel.catalog import pbo

    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    path = addons / "generic.pbo"
    path.write_bytes(pbofake.build_pbo([("config.bin", _config("Fixture", (2, 3)))]))
    cache = tmp_path / "cache"

    # This fixture exercises a previously settled index entry.
    _settle_fixture_archives(server)

    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.lookup("Fixture")["size"] == [2, 3]
    for pattern in ("addon-*.json", "effective-*.json"):
        for artifact in cache.glob(pattern):
            artifact.unlink()

    original = pbo.Pbo
    attempts = 0

    class Once(original):
        def __init__(self, path, *args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise pbo.PboError("temporary sharing violation") from PermissionError(
                    "synthetic temporary sharing violation"
                )
            super().__init__(path, *args, **kwargs)

    monkeypatch.setattr(pbo, "Pbo", Once)
    degraded = build_catalog(server, [], cache)
    assert attempts >= 1
    assert degraded.state == "ready", degraded.error
    assert degraded.lookup("Fixture") is None
    assert degraded.unreadable == ["Addons/generic.pbo"]
    assert not list(cache.glob("effective-*.json"))
    assert degraded.fingerprint != first.fingerprint
    recovered = build_catalog(server, [], cache)
    assert recovered.state == "ready", recovered.error
    assert recovered.fingerprint == first.fingerprint
    assert recovered.lookup("Fixture")["size"] == [2, 3]
    assert recovered.unreadable == []
    assert attempts >= 2
    before_warm = attempts
    warm = build_catalog(server, [], cache)
    assert warm.lookup("Fixture") == recovered.lookup("Fixture")
    assert attempts == before_warm


def test_effective_fingerprint_distinguishes_unreadable_from_absent():
    assert store.fingerprint([("P", None)]) != store.fingerprint([("P", "")])
    assert store.fingerprint([], [("P", None)]) != store.fingerprint([], [("P", "")])
    values = (None, "", "a" * 64, "b" * 64)
    observed = [
        store.fingerprint([("P", config)], [("P", text)])
        for config in values for text in values
    ]
    assert len(set(observed)) == 16
    assert observed == [
        store.fingerprint([("P", config)], [("P", text)])
        for config in values for text in values
    ]
    assert store.fingerprint([("P", ""), ("Q", "a" * 64)]) != store.fingerprint(
        [("Q", "a" * 64), ("P", "")]
    )


def test_text_only_archive_clears_transient_config_unreadable_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sgpanel.catalog import pbo

    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    (addons / "control.pbo").write_bytes(pbofake.build_pbo([
        ("config.bin", _named_config("Fixture", "$STR_TITLE"))
    ]))
    (addons / "labels.pbo").write_bytes(pbofake.build_pbo([
        ("stringtable.csv", b"Language,English\nSTR_TITLE,Visible label\n")
    ]))
    cache = tmp_path / "cache"

    # This fixture exercises a previously settled index entry.
    _settle_fixture_archives(server)

    original = pbo.Pbo
    attempts = 0

    class Once(original):
        def __init__(self, path, *args, **kwargs):
            nonlocal attempts
            if Path(path).name == "labels.pbo":
                attempts += 1
                if attempts == 1:
                    raise pbo.PboError("temporary unavailable") from PermissionError(
                        "synthetic temporary sharing violation"
                    )
            super().__init__(path, *args, **kwargs)

    monkeypatch.setattr(pbo, "Pbo", Once)
    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.lookup("Fixture")["display_name"] == "Visible label"
    assert first.unreadable == ["Addons/labels.pbo"]
    recovered = build_catalog(server, [], cache)
    assert recovered.state == "ready", recovered.error
    assert recovered.lookup("Fixture")["display_name"] == "Visible label"
    assert recovered.unreadable == []
    assert recovered.fingerprint != first.fingerprint
    assert attempts == 3
    warm = build_catalog(server, [], cache)
    assert warm.fingerprint == recovered.fingerprint
    assert warm.unreadable == []
    assert warm.lookup("Fixture") == recovered.lookup("Fixture")
    assert attempts == 3


def test_legacy_effective_cache_is_not_reused_after_fingerprint_fix(tmp_path: Path):
    import hashlib
    import json
    from sgpanel.catalog import pbo

    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    member = _config("Fixture", (2, 3))
    (addons / "generic.pbo").write_bytes(pbofake.build_pbo([("config.bin", member)]))
    cache = tmp_path / "cache"

    initial = build_catalog(server, [], cache)
    assert initial.state == "ready", initial.error
    assert initial.lookup("Fixture")["size"] == [2, 3]
    present = cache / f"effective-{initial.fingerprint}.json"
    payload = json.loads(present.read_text(encoding="utf-8"))
    present.unlink()

    # Pre-fix fingerprint encoding, where absent and unreadable both used '-'.
    legacy = hashlib.sha256()
    legacy.update(b"catalog-b1-5")
    legacy.update(b"\0Addons/generic.pbo=")
    legacy.update(pbo.config_digest([("config.bin", member)]).encode("ascii"))
    legacy.update(b"\0string\0Addons/generic.pbo=-")
    legacy_fingerprint = legacy.hexdigest()
    payload.update(fingerprint=legacy_fingerprint, revision="catalog-b1-5")
    payload["classes"]["fixture"]["size"] = [8, 9]
    (cache / f"effective-{legacy_fingerprint}.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )

    recovered = build_catalog(server, [], cache)
    assert recovered.state == "ready", recovered.error
    assert recovered.lookup("Fixture")["size"] == [2, 3]
    assert recovered.fingerprint == initial.fingerprint
    assert recovered.fingerprint != legacy_fingerprint


def test_effective_generation_refresh_preserves_compatible_parsed_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The inferred stale identity affected effective results, not parsed bytes."""
    import json
    from sgpanel.catalog import rap

    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    (addons / "generic.pbo").write_bytes(pbofake.build_pbo([
        ("config.bin", _config("Fixture", (2, 3)))
    ]))
    cache = tmp_path / "cache"

    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.lookup("Fixture")["size"] == [2, 3]

    # Recreate the prior version of the compatible index/parsed artifacts.
    # This is intentional fixture data, not deletion of any real cache.
    for artifact in [cache / "index.json", *cache.glob("addon-*.json")]:
        payload = json.loads(artifact.read_text(encoding="utf-8"))
        from sgpanel.catalog.merge import READER_REVISION

        payload["revision"] = READER_REVISION
        artifact.write_text(json.dumps(payload), encoding="utf-8")
    for artifact in cache.glob("effective-*.json"):
        artifact.unlink()

    calls = 0
    original = rap.parse_config

    def counted(data):
        nonlocal calls
        calls += 1
        return original(data)

    monkeypatch.setattr(rap, "parse_config", counted)
    rebuilt = build_catalog(server, [], cache)
    assert rebuilt.state == "ready", rebuilt.error
    assert rebuilt.lookup("Fixture")["size"] == [2, 3]
    assert calls == 0


@pytest.mark.parametrize("replacement_kind", ["absent", "truncated"])
def test_late_config_disappearance_does_not_poison_existing_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement_kind: str
):
    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    cache = tmp_path / "cache"
    path = addons / "generic.pbo"
    old = pbofake.build_pbo([("config.bin", _config("Fixture", (2, 3)))])
    replacement = (
        pbofake.build_pbo([("unrelated.bin", b"now no config")])
        if replacement_kind == "absent" else b"broken-header"
    )
    path.write_bytes(old)
    # This fixture exercises a previously settled index entry.
    _settle_fixture_archives(server)

    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.lookup("Fixture")["size"] == [2, 3]
    for pattern in ("addon-*.json", "effective-*.json"):
        for artifact in cache.glob(pattern):
            artifact.unlink()
    original = store.Store.load_effective
    fired = False

    def replace_before_late_read(self, fingerprint):
        nonlocal fired
        if not fired:
            fired = True
            path.write_bytes(replacement)
        return original(self, fingerprint)

    with monkeypatch.context() as scoped:
        scoped.setattr(store.Store, "load_effective", replace_before_late_read)
        raced = build_catalog(server, [], cache)
    assert fired
    if replacement_kind == "truncated":
        assert raced.state == "ready", raced.error
        assert raced.lookup("Fixture") is None
        assert raced.unreadable == ["Addons/generic.pbo"]
        assert raced.fingerprint != first.fingerprint
        assert not list(cache.glob("effective-*.json"))
    # A missing late member must not persist the empty result under A's identity.
    path.write_bytes(old)
    restored = build_catalog(server, [], cache)
    assert restored.state == "ready", restored.error
    assert restored.fingerprint == first.fingerprint
    assert restored.lookup("Fixture") is not None
    assert restored.lookup("Fixture")["size"] == [2, 3]
    assert restored.unreadable == []
    if raced.state == "ready" and raced.fingerprint == first.fingerprint:
        assert raced.lookup("Fixture") == restored.lookup("Fixture")


@pytest.mark.parametrize("kind", ["config", "text"])
def test_late_digest_change_with_preserved_signature_recovers_next_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
):
    import json
    import os

    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    cache = tmp_path / "cache"
    path = addons / "generic.pbo"
    if kind == "config":
        old = pbofake.build_pbo([("config.bin", _config("Fixture", (2, 3)))])
        new = pbofake.build_pbo([("config.bin", _config("Fixture", (8, 9)))])
        field, old_value, new_value = "size", [2, 3], [8, 9]
        evict = ("addon-*.json", "effective-*.json")
    else:
        cfg = _named_config("Fixture", "$STR_demo")
        old = pbofake.build_pbo([("config.bin", cfg), ("stringtable.csv", _csv([
            {"key": "str_demo", "spanish": "Original"}
        ]))])
        new = pbofake.build_pbo([("config.bin", cfg), ("stringtable.csv", _csv([
            {"key": "str_demo", "spanish": "Changed!"}
        ]))])
        field, old_value, new_value = "display_name", "Original", "Changed!"
        evict = ("strings-*.json", "effective-*.json")
    assert len(old) == len(new)
    path.write_bytes(old)
    (addons / "zz-control.pbo").write_bytes(pbofake.build_pbo([
        ("config.bin", _config("Control", (4, 5))),
        ("stringtable.csv", _csv([{"key": "str_other", "spanish": "Control"}])),
    ]))
    # This fixture exercises a previously settled index entry.
    _settle_fixture_archives(server)

    original_stat = path.stat()
    first = build_catalog(server, [], cache)
    assert first.state == "ready", first.error
    assert first.lookup("Fixture")[field] == old_value
    assert first.lookup("Control")["size"] == [4, 5]
    prior_index = json.loads((cache / "index.json").read_text(encoding="utf-8"))["addons"]
    affected = ("Addons/generic.pbo", "Addons/generic.pbo" + store.STRINGS_KEY)
    control = ("Addons/zz-control.pbo", "Addons/zz-control.pbo" + store.STRINGS_KEY)
    assert all(key in prior_index for key in affected + control)
    for pattern in evict:
        for artifact in cache.glob(pattern):
            artifact.unlink()
    original = store.Store.load_effective
    fired = False

    def replace_preserving_signature(self, fingerprint):
        nonlocal fired
        if not fired:
            fired = True
            path.write_bytes(new)
            os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
            actual = path.stat()
            assert (actual.st_size, actual.st_mtime_ns) == (original_stat.st_size, original_stat.st_mtime_ns)
        return original(self, fingerprint)

    with monkeypatch.context() as scoped:
        scoped.setattr(store.Store, "load_effective", replace_preserving_signature)
        raced = build_catalog(server, [], cache)
    assert fired
    persisted = json.loads((cache / "index.json").read_text(encoding="utf-8"))["addons"]
    assert all(key not in persisted for key in affected)
    assert all(persisted[key] == prior_index[key] for key in control)
    # Replacement remains in place with unchanged size and mtime throughout retry.
    if raced.state == "ready" and raced.fingerprint == first.fingerprint:
        assert raced.lookup("Fixture")[field] == old_value
    recovered = build_catalog(server, [], cache)
    assert recovered.state == "ready", recovered.error
    assert recovered.lookup("Fixture")[field] == new_value
    assert recovered.lookup("Control")["size"] == [4, 5]
    assert recovered.fingerprint != first.fingerprint
    assert recovered.unreadable == []
    warm = build_catalog(server, [], cache)
    assert warm.state == "ready", warm.error
    assert warm.fingerprint == recovered.fingerprint
    assert warm.lookup("Fixture")[field] == new_value


def _settle_fixture_archives(server: Path) -> None:
    import os
    import time

    stamp = time.time_ns() - 60_000_000_000
    for bundle in server.rglob("*.pbo"):
        os.utime(bundle, ns=(stamp, stamp))
