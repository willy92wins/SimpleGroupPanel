import json
import os
import time

import pytest

from sgpanel.catalog import _prepare, _prepare_strings, pbo, store
from . import pbofake
from .test_catalog_cache import _config


KEY = 'Addons/generic.pbo'
DURATION = 60_000_000_000


def archive(tmp_path, stamp):
    path = tmp_path / 'generic.pbo'
    payload = pbofake.build_pbo([
        ('config.bin', _config('Fixture', (2, 3))),
        ('stringtable.csv', b'Language,English\nSTR_TITLE,Label\n'),
    ])
    path.write_bytes(payload)
    os.utime(path, ns=(stamp, stamp))
    info = path.stat()
    return path, (info.st_size, info.st_mtime_ns)


def prepare(cache, path, kind):
    if kind == 'config':
        return _prepare(cache, path, KEY)
    return _prepare_strings(cache, path, KEY)


def entry_key(kind):
    return KEY if kind == 'config' else KEY + store.STRINGS_KEY


def persisted(cache, kind):
    cache.flush()
    return json.loads((cache.cache_dir / 'index.json').read_text(encoding='utf-8'))['addons'][entry_key(kind)]


@pytest.mark.parametrize('kind', ['config', 'text'])
def test_fresh_read_cannot_promote_when_clock_advances_mid_read(tmp_path, monkeypatch, kind):
    stamp = (time.time_ns() // 1_000_000) * 1_000_000
    path, sig = archive(tmp_path, stamp)
    clock = [sig[1] + 500_000_000]
    monkeypatch.setattr(time, 'time_ns', lambda: clock[0])
    method = 'config_members' if kind == 'config' else 'read'
    original = getattr(pbo.Pbo, method)

    def advance(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        clock[0] = sig[1] + DURATION
        return result

    cache = store.Store(tmp_path / 'cache')
    with monkeypatch.context() as scoped:
        scoped.setattr(pbo.Pbo, method, advance)
        first = prepare(cache, path, kind)
    assert first[0] and persisted(cache, kind)[3] is False
    cache = store.Store(cache.cache_dir)
    second = prepare(cache, path, kind)
    assert second[0] == first[0] and second[1] is not None
    assert persisted(cache, kind)[3] is True
    assert prepare(cache, path, kind)[1] is None


@pytest.mark.parametrize('kind', ['config', 'text'])
@pytest.mark.parametrize('drift', ['mtime', 'stat_error'])
def test_post_read_stat_drift_never_creates_verified_entry(tmp_path, monkeypatch, kind, drift):
    oldstamp = time.time_ns() - DURATION
    path, sig = archive(tmp_path, oldstamp)
    cache = store.Store(tmp_path / 'cache')
    method = 'config_members' if kind == 'config' else 'read'
    original = getattr(pbo.Pbo, method)
    original_stat = type(path).stat
    triggered = [False]

    def read(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        triggered[0] = True
        if drift == 'mtime':
            os.utime(path, ns=(sig[1] + 1_000_000_000,) * 2)
        return result

    def stat(self, *args, **kwargs):
        if drift == 'stat_error' and self == path and triggered[0]:
            raise OSError('synthetic post-read stat failure')
        return original_stat(self, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(pbo.Pbo, method, read)
        scoped.setattr(type(path), 'stat', stat)
        first = prepare(cache, path, kind)
    assert triggered[0] and first[0] and persisted(cache, kind)[3] is False
    if kind == 'config':
        assert first[2] is None
    cache = store.Store(cache.cache_dir)
    second = prepare(cache, path, kind)
    assert second[0] == first[0] and second[1] is not None
    assert persisted(cache, kind)[3] is True


@pytest.mark.parametrize('kind', ['config', 'text'])
@pytest.mark.parametrize('offset', [-10_000_000_000, 500_000_000])
def test_clock_demotes_verified_entry_even_when_revalidation_fails(tmp_path, monkeypatch, kind, offset):
    path, sig = archive(tmp_path, time.time_ns() - DURATION)
    clock = [sig[1] + DURATION]
    monkeypatch.setattr(time, 'time_ns', lambda: clock[0])
    cache = store.Store(tmp_path / 'cache')
    first = prepare(cache, path, kind)
    assert first[0] and persisted(cache, kind)[3] is True
    cache = store.Store(cache.cache_dir)
    clock[0] = sig[1] + offset
    method = 'config_members' if kind == 'config' else 'read'

    def fail(*args, **kwargs):
        raise pbo.PboError('temporary failure') from PermissionError('synthetic')

    with monkeypatch.context() as scoped:
        scoped.setattr(pbo.Pbo, method, fail)
        assert prepare(cache, path, kind)[0] is None
    assert persisted(cache, kind)[3] is False
    clock[0] = sig[1] + DURATION
    cache = store.Store(cache.cache_dir)
    second = prepare(cache, path, kind)
    assert second[0] == first[0] and second[1] is not None
    assert persisted(cache, kind)[3] is True
    assert prepare(cache, path, kind)[1] is None


@pytest.mark.parametrize('entry', [
    [True, 123, 'sha', True], [12, False, 'sha', True], [True, 123, 'sha'],
    [12, 123, 'sha', 1], [12, 123, 'sha', 0],
    [12, 123, 'sha', 'true'], [12, 123, 'sha', None],
])
def test_malformed_index_entry_is_ignored(tmp_path, entry):
    cache = store.Store(tmp_path / 'cache')
    path = cache.cache_dir / 'index.json'
    path.write_text(json.dumps({'schema': store.CACHE_SCHEMA,
        'revision': store.READER_REVISION, 'addons': {KEY: entry}}), encoding='utf-8')
    loaded = store.Store(cache.cache_dir)
    assert KEY not in loaded._index
    assert loaded.remembered(KEY, (12, 123)) is None
