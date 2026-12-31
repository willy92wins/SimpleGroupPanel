import hashlib
import json
from pathlib import Path

import pytest

from sgpanel.catalog import build_catalog, pbo, rap, store
from . import pbofake
from .test_catalog_format import _config

TEXT = b'class CfgVehicles { class CrateLabel { scope = 2; displayName = "Crate label"; itemSize[] = {2,3}; }; };'


def _archives(tmp_path, text_first=True):
    server = tmp_path / 'server'
    addons = server / 'Addons'
    addons.mkdir(parents=True)
    text_path = addons / ('a_text.pbo' if text_first else 'z_text.pbo')
    binary_path = addons / ('z_misnamed.pbo' if text_first else 'a_misnamed.pbo')
    text_path.write_bytes(pbofake.build_pbo([('config.cpp', TEXT)]))
    binary_path.write_bytes(pbofake.build_pbo([('config.bin', TEXT)]))
    return server, text_path, binary_path


@pytest.mark.parametrize('text_first', [True, False])
def test_mispackaged_config_does_not_inherit_other_format_cache(tmp_path, text_first):
    server, text_path, binary_path = _archives(tmp_path, text_first)
    with pytest.raises(rap.RapError):
        store.parse_members([('config.bin', TEXT)])
    cache = tmp_path / 'cache'
    for _ in range(2):
        cat = build_catalog(server, [], cache)
        assert cat.state == 'ready', cat.error
        assert cat.lookup('CrateLabel')['display_name'] == 'Crate label'
        assert cat.unreadable == [f'Addons/{binary_path.name}']


def test_single_config_digest_distinguishes_parser_not_case():
    text = pbo.config_digest([('config.cpp', TEXT)])
    assert text == pbo.config_digest([('CONFIG.CPP', TEXT)])
    assert text != pbo.config_digest([('config.bin', TEXT)])
    binary = _config(name='BinaryCrate')
    assert pbo.config_digest([('config.bin', binary)]) == pbo.config_digest([('CONFIG.BIN', binary)])


def test_old_single_config_cache_recomputed_on_upgrade(tmp_path):
    server, text_path, binary_path = _archives(tmp_path)
    cache = tmp_path / 'cache'
    cache.mkdir()
    old_digest = hashlib.sha256(TEXT).hexdigest()
    old_rev = 'catalog-b1-4'
    entries = {}
    for path in (text_path, binary_path):
        stat = path.stat()
        entries[f'Addons/{path.name}'] = [stat.st_size, stat.st_mtime_ns, old_digest]
        entries[f'Addons/{path.name}#stringtable'] = [stat.st_size, stat.st_mtime_ns, '']
    (cache/'index.json').write_text(json.dumps({'schema':1, 'revision':old_rev, 'addons':entries}),encoding='utf-8')
    old_payload = store.parse_members([('config.cpp', TEXT)])
    old_payload['schema'] = 1
    old_payload['revision'] = old_rev
    (cache/f'addon-{old_digest}.json').write_text(json.dumps(old_payload),encoding='utf-8')
    result=build_catalog(server, [], cache)
    assert result.state == 'ready',result.error
    assert result.lookup('CrateLabel')['display_name']=='Crate label'
    assert result.unreadable == [f'Addons/{binary_path.name}']
    index=json.loads((cache/'index.json').read_text(encoding='utf-8'))['addons']
    assert index[f'Addons/{text_path.name}'][2] != index[f'Addons/{binary_path.name}'][2]
    warm=build_catalog(server, [], cache)
    assert warm.to_json()==result.to_json()

def test_large_single_config_digest_avoids_payload_sized_copy():
    import tracemalloc
    data = b'x' * (4 * 1024 * 1024)
    expected = hashlib.sha256(pbo.CONFIG_DIGEST_DOMAIN + b'text\0' + data).hexdigest()
    already_tracing = tracemalloc.is_tracing()
    if already_tracing:
        pytest.skip('requires isolated allocation measurement')
    tracemalloc.start()
    try:
        actual = pbo.config_digest([('config.cpp', data)])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert actual == expected
    assert peak < 512 * 1024, peak
