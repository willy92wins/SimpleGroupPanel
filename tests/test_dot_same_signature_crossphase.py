import json
import os
import time

import pytest

from sgpanel.catalog import _prepare, _prepare_strings, build_catalog, pbo, store
from . import pbofake
from .test_catalog_strings import _config, _csv


@pytest.mark.parametrize("config_entry_state", ["verified", "missing", "different_signature"])
def test_cross_phase_clock_advance_cannot_reuse_old_text_digest(tmp_path, monkeypatch, config_entry_state):
    server = tmp_path / 'server'
    addons = server / 'Addons'
    addons.mkdir(parents=True)
    path = addons / 'generic.pbo'
    cache = tmp_path / 'cache'
    cfg = _config('Fixture', '$STR_demo')
    old = pbofake.build_pbo([('config.bin', cfg), ('stringtable.csv',
        _csv([{'key': 'str_demo', 'spanish': 'OldName1'}]))])
    new = pbofake.build_pbo([('config.bin', cfg), ('stringtable.csv',
        _csv([{'key': 'str_demo', 'spanish': 'NewName1'}]))])
    assert len(old) == len(new) and old != new
    stamp = (time.time_ns() // 1_000_000) * 1_000_000
    def write(payload):
        path.write_bytes(payload)
        os.utime(path, ns=(stamp, stamp))
        info = path.stat()
        return info.st_size, info.st_mtime_ns
    signature = write(old)
    clock = [signature[1] + 2_100_000_000]
    monkeypatch.setattr(time, 'time_ns', lambda: clock[0])
    first = build_catalog(server, [], cache)
    assert first.state == 'ready' and first.lookup('Fixture')['display_name'] == 'OldName1'
    index = json.loads((cache / 'index.json').read_text(encoding='utf-8'))['addons']
    key = 'Addons/generic.pbo'
    assert index[key][3] is True and index[key + store.STRINGS_KEY][3] is True
    index_path = cache / 'index.json'
    if config_entry_state != 'verified':
        persisted = json.loads(index_path.read_text(encoding='utf-8'))
        if config_entry_state == 'missing':
            del persisted['addons'][key]
        else:
            persisted['addons'][key][0] += 1
        index_path.write_text(json.dumps(persisted), encoding='utf-8')
    # Roll back into the unsettled window then overwrite text with the same signature.
    clock[0] = signature[1] + 500_000_000
    assert write(new) == signature
    original = pbo.Pbo.config_members
    crossed = [False]
    def advance_inside_config(self):
        result = original(self)
        clock[0] = signature[1] + 2_100_000_000
        crossed[0] = True
        return result
    with monkeypatch.context() as scoped:
        scoped.setattr(pbo.Pbo, 'config_members', advance_inside_config)
        raced = build_catalog(server, [], cache)
    assert crossed[0] and raced.state == 'ready'
    assert raced.lookup('Fixture')['display_name'] == 'NewName1'
    recovered = build_catalog(server, [], cache)
    assert recovered.state == 'ready' and recovered.lookup('Fixture')['display_name'] == 'NewName1'
    assert recovered.fingerprint != first.fingerprint


def test_text_phase_demotes_config_sibling_even_on_transient_failure(tmp_path, monkeypatch):
    from .test_catalog_cache import _config as size_config
    path = tmp_path / 'generic.pbo'
    first = pbofake.build_pbo([('config.bin', size_config('Fixture', (2, 3))),
        ('stringtable.csv', b'Language,English\nSTR_TITLE,Label\n')])
    second = pbofake.build_pbo([('config.bin', size_config('Fixture', (8, 9))),
        ('stringtable.csv', b'Language,English\nSTR_TITLE,Label\n')])
    assert len(first) == len(second)
    stamp = (time.time_ns() // 1_000_000) * 1_000_000
    def write(payload):
        path.write_bytes(payload)
        os.utime(path, ns=(stamp, stamp))
        info = path.stat()
        return info.st_size, info.st_mtime_ns
    signature = write(first)
    clock = [signature[1] + 2_100_000_000]
    monkeypatch.setattr(time, 'time_ns', lambda: clock[0])
    cache = store.Store(tmp_path / 'cache')
    key = 'Addons/generic.pbo'
    before = _prepare(cache, path, key)[0]
    assert before and _prepare_strings(cache, path, key)[0]
    cache.flush()
    clock[0] = signature[1] - 500_000_000
    assert write(second) == signature
    def fail(*args, **kwargs):
        raise pbo.PboError('temporary failure') from PermissionError('synthetic')
    with monkeypatch.context() as scoped:
        scoped.setattr(pbo.Pbo, 'read', fail)
        assert _prepare_strings(cache, path, key)[0] is None
    cache.flush()
    index = json.loads((cache.cache_dir / 'index.json').read_text(encoding='utf-8'))['addons']
    assert index[key][3] is False and index[key + store.STRINGS_KEY][3] is False
    clock[0] = signature[1] + 2_100_000_000
    restored = store.Store(cache.cache_dir)
    after = _prepare(restored, path, key)
    assert after[0] and after[0] != before and after[1] is not None


def test_cross_phase_reopens_header_after_unsettled_inplace_rewrite(tmp_path, monkeypatch):
    server = tmp_path / 'server'
    addons = server / 'Addons'
    addons.mkdir(parents=True)
    path = addons / 'generic.pbo'
    cache = tmp_path / 'cache'
    cfg = _config('Fixture', '$STR_demo')
    table = _csv([{'key': 'str_demo', 'spanish': 'NewName1'}])
    before = pbofake.build_pbo([('config.bin', cfg), ('dummy_table.csv', table)])
    after = pbofake.build_pbo([('config.bin', cfg), ('stringtable.csv', table)])
    assert len(before) == len(after) and before != after
    stamp = (time.time_ns() // 1_000_000) * 1_000_000
    def write(payload):
        path.write_bytes(payload)
        os.utime(path, ns=(stamp, stamp))
        info = path.stat()
        return info.st_size, info.st_mtime_ns, info.st_ino
    signature = write(before)
    clock = [signature[1] + 2_100_000_000]
    monkeypatch.setattr(time, 'time_ns', lambda: clock[0])
    first = build_catalog(server, [], cache)
    assert first.state == 'ready' and first.lookup('Fixture')['display_name'] is None
    clock[0] = signature[1] + 500_000_000
    original = pbo.Pbo.config_members
    crossed = [False]
    def mutate_inside_config(self):
        result = original(self)
        if self.path == path and not crossed[0]:
            # Same inode, size and mtime: reused pre-rewrite header has no stringtable.
            assert write(after) == signature
            clock[0] = signature[1] + 2_100_000_000
            crossed[0] = True
        return result
    with monkeypatch.context() as scoped:
        scoped.setattr(pbo.Pbo, 'config_members', mutate_inside_config)
        raced = build_catalog(server, [], cache)
    assert crossed[0] and raced.state == 'ready'
    assert raced.lookup('Fixture')['display_name'] == 'NewName1'
    recovered = build_catalog(server, [], cache)
    assert recovered.state == 'ready' and recovered.lookup('Fixture')['display_name'] == 'NewName1'
