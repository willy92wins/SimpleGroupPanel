'''Forma canónica de los árboles cacheados y recuperación de effective-* antiguos.'''

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from sgpanel.catalog import build_catalog, pbo, rap, store, strings

from . import pbofake

_TREE_KEYS = frozenset(('name', 'parent', 'extern', 'deleted', 'reset', 'forward_parent', 'ops', 'classes'))
_V3_DOMAIN = b'sgpanel-effective-fingerprint-v3\0'
_STRINGTABLE = (
    b'Language,English\n'
    b'Original,English\n'
    b'Key,English\n'
    b'STR_DecorativeBox,Decorative box\n'
)


def _decorative_config() -> bytes:
    builder = pbofake.RapBuilder()
    vehicles = builder.cls('CfgVehicles')
    node = vehicles.cls('DecorativeBox', 'Clothing')
    node.set('itemSize', [2, 3])
    return builder.build()


def _find_class(node, name: str):
    if isinstance(node, dict) and node.get('name') == name:
        return node
    if not isinstance(node, dict):
        return None
    classes = node.get('classes')
    if not isinstance(classes, dict):
        return None
    for child in classes.values():
        found = _find_class(child, name)
        if found is not None:
            return found
    return None


def _encode_sha(sha: str | None) -> bytes:
    if sha is None:
        return b'unreadable'
    if sha == '':
        return b'absent'
    return b'sha:' + sha.encode('ascii')


def _fingerprint_for_domain(
    domain: bytes,
    digests: list[tuple[str, str | None]],
    strings_digests: list[tuple[str, str | None]],
) -> str:
    digest = hashlib.sha256()
    digest.update(domain)
    digest.update(store.READER_REVISION.encode('ascii'))
    for key, sha in digests:
        digest.update(b'\0')
        digest.update(key.encode('utf-8'))
        digest.update(b'=')
        digest.update(_encode_sha(sha))
    for key, sha in strings_digests:
        digest.update(b'\0string\0')
        digest.update(key.encode('utf-8'))
        digest.update(b'=')
        digest.update(_encode_sha(sha))
    return digest.hexdigest()


class CachedTreeShapeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.server = self.tmp / 'server'
        self.addons = self.server / 'Addons'
        self.addons.mkdir(parents=True)
        self.cache = self.tmp / 'cache'

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_pbo(self, entries, name: str = 'decorative.pbo') -> Path:
        path = self.addons / name
        path.write_bytes(pbofake.build_pbo(entries))
        old_ns = time.time_ns() - 10_000_000_000
        os.utime(path, ns=(old_ns, old_ns))
        return path

    def _write_decorative_pbo(self, *, with_strings: bool = False) -> Path:
        entries = [('config.bin', _decorative_config())]
        if with_strings:
            entries.append(('stringtable.csv', _STRINGTABLE))
        return self._write_pbo(entries)

    def _initial_catalog(self):
        catalog = build_catalog(self.server, [], self.cache)
        self.assertEqual(catalog.state, 'ready', catalog.error)
        entry = catalog.lookup('DecorativeBox')
        self.assertIsNotNone(entry)
        self.assertEqual(entry['size'], [2, 3])
        return catalog

    def _cache_file(self, prefix: str) -> Path:
        files = list(self.cache.glob(f'{prefix}-*.json'))
        self.assertEqual(len(files), 1, files)
        return files[0]

    def _stash_effective(self, name: str = 'effective-aside') -> Path:
        aside = self.tmp / name
        aside.mkdir()
        for path in self.cache.glob('effective-*.json'):
            path.replace(aside / path.name)
        return aside

    def _assert_recovered(self, first, healthy_addon, addon_path: Path):
        second = build_catalog(self.server, [], self.cache)
        self.assertEqual(second.state, 'ready', second.error)
        self.assertEqual(second.unreadable, [])
        expected = first.lookup('DecorativeBox')
        actual = second.lookup('DecorativeBox')
        self.assertIsNotNone(actual)
        self.assertEqual(actual, expected)
        self.assertEqual(actual['size'], [2, 3])
        self.assertEqual(json.loads(addon_path.read_text('utf-8')), healthy_addon)
        effective = list(self.cache.glob('effective-*.json'))
        self.assertEqual(len(effective), 1)
        payload = json.loads(effective[0].read_text('utf-8'))
        self.assertEqual(payload['unreadable'], [])
        self.assertIn('decorativebox', payload['classes'])
        return second

    def test_root_tree_replaced_by_empty_object_is_cache_miss(self) -> None:
        self._write_decorative_pbo()
        first = self._initial_catalog()
        addon_path = self._cache_file('addon')
        healthy = json.loads(addon_path.read_text('utf-8'))
        self._stash_effective()
        payload = json.loads(addon_path.read_text('utf-8'))
        payload['configs'] = [{}]
        addon_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        self._assert_recovered(first, healthy, addon_path)

    def test_nested_tree_missing_mandatory_field_is_cache_miss(self) -> None:
        self._write_decorative_pbo()
        first = self._initial_catalog()
        addon_path = self._cache_file('addon')
        healthy = json.loads(addon_path.read_text('utf-8'))
        self._stash_effective()
        payload = json.loads(addon_path.read_text('utf-8'))
        node = _find_class(payload['configs'][0], 'DecorativeBox')
        self.assertIsNotNone(node)
        node.pop('ops')
        addon_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        self._assert_recovered(first, healthy, addon_path)

    def test_canonical_empty_root_is_reused_without_reparse(self) -> None:
        self._write_pbo([('config.bin', pbofake.RapBuilder().build())], name='empty.pbo')
        first = build_catalog(self.server, [], self.cache)
        self.assertEqual(first.state, 'ready', first.error)
        self.assertEqual(first.unreadable, [])
        self.assertIsNone(first.lookup('DecorativeBox'))
        addon_path = self._cache_file('addon')
        addon_payload = json.loads(addon_path.read_text('utf-8'))
        self.assertEqual(len(addon_payload['configs']), 1)
        root = addon_payload['configs'][0]
        self.assertEqual(set(root), _TREE_KEYS)
        self.assertIsInstance(root['name'], str)
        self.assertIsInstance(root['parent'], str)
        self.assertIsInstance(root['extern'], bool)
        self.assertIsInstance(root['deleted'], bool)
        self.assertEqual(root['ops'], {})
        self.assertEqual(root['classes'], {})
        addon_before = addon_path.read_bytes()
        self._stash_effective()
        parse_calls = []
        original_parse = rap.parse_config

        def counting_parse(data):
            parse_calls.append(len(data))
            return original_parse(data)

        with mock.patch.object(rap, 'parse_config', counting_parse):
            second = build_catalog(self.server, [], self.cache)
        self.assertEqual(second.state, 'ready', second.error)
        self.assertEqual(second.unreadable, [])
        self.assertIsNone(second.lookup('DecorativeBox'))
        self.assertEqual(parse_calls, [])
        self.assertEqual(addon_path.read_bytes(), addon_before)
        effective = list(self.cache.glob('effective-*.json'))
        self.assertEqual(len(effective), 1)
        effective_payload = json.loads(effective[0].read_text('utf-8'))
        self.assertEqual(effective_payload['classes'], {})
        self.assertEqual(effective_payload['unreadable'], [])

    def test_healthy_warm_hit_bypasses_addon_validation_and_parsers(self) -> None:
        self._write_decorative_pbo(with_strings=True)
        first = self._initial_catalog()
        addon_path = self._cache_file('addon')
        strings_path = self._cache_file('strings')
        addon_before = addon_path.read_bytes()
        strings_before = strings_path.read_bytes()
        load_addon_calls = []
        parse_calls = []
        parse_table_calls = []
        original_load_addon = store.Store.load_addon
        original_parse = rap.parse_config
        original_parse_table = strings.parse_table

        def counting_load_addon(store_self, digest):
            load_addon_calls.append(digest)
            return original_load_addon(store_self, digest)

        def counting_parse(data):
            parse_calls.append(len(data))
            return original_parse(data)

        def counting_parse_table(data):
            parse_table_calls.append(len(data))
            return original_parse_table(data)

        with (
            mock.patch.object(store.Store, 'load_addon', counting_load_addon),
            mock.patch.object(rap, 'parse_config', counting_parse),
            mock.patch.object(strings, 'parse_table', counting_parse_table),
            mock.patch.object(pbo, 'Pbo', side_effect=AssertionError('lectura de PBO en caliente')),
        ):
            second = build_catalog(self.server, [], self.cache)
        self.assertEqual(second.state, 'ready', second.error)
        self.assertEqual(second.lookup('DecorativeBox'), first.lookup('DecorativeBox'))
        self.assertEqual(load_addon_calls, [])
        self.assertEqual(parse_calls, [])
        self.assertEqual(parse_table_calls, [])
        self.assertEqual(addon_path.read_bytes(), addon_before)
        self.assertEqual(strings_path.read_bytes(), strings_before)

    def test_v3_poisoned_effective_invalidated_reusing_raw_and_string_caches(self) -> None:
        self._write_decorative_pbo(with_strings=True)
        first = self._initial_catalog()
        addon_path = self._cache_file('addon')
        strings_path = self._cache_file('strings')
        addon_before = addon_path.read_bytes()
        strings_before = strings_path.read_bytes()
        index_path = self.cache / 'index.json'
        index = json.loads(index_path.read_text('utf-8'))
        entries = index['addons']
        keys = [key for key in entries if not key.endswith(store.STRINGS_KEY)]
        self.assertEqual(len(keys), 1)
        key = keys[0]
        cfg_digest = entries[key][2]
        strings_entry = entries.get(key + store.STRINGS_KEY)
        self.assertIsNotNone(strings_entry)
        string_digest = strings_entry[2]
        self.assertNotEqual(string_digest, '')
        old_fp = _fingerprint_for_domain(
            _V3_DOMAIN,
            [(key, cfg_digest)],
            [(key, string_digest)],
        )
        self._stash_effective()
        old_effective = self.cache / f'effective-{old_fp}.json'
        poison = {
            'schema': store.CACHE_SCHEMA,
            'revision': store.READER_REVISION,
            'fingerprint': old_fp,
            'mods': [],
            'unreadable': [key],
            'classes': {},
            'warnings': [],
            'partial_addons': [],
        }
        old_effective.write_text(json.dumps(poison, sort_keys=True), encoding='utf-8')
        poison_before = old_effective.read_bytes()
        parse_calls = []
        parse_table_calls = []
        original_parse = rap.parse_config
        original_parse_table = strings.parse_table

        def counting_parse(data):
            parse_calls.append(len(data))
            return original_parse(data)

        def counting_parse_table(data):
            parse_table_calls.append(len(data))
            return original_parse_table(data)

        with (
            mock.patch.object(rap, 'parse_config', counting_parse),
            mock.patch.object(strings, 'parse_table', counting_parse_table),
            mock.patch.object(pbo, 'Pbo', side_effect=AssertionError('lectura de PBO innecesaria')),
        ):
            second = build_catalog(self.server, [], self.cache)
        self.assertEqual(second.state, 'ready', second.error)
        self.assertEqual(second.unreadable, [])
        self.assertEqual(second.lookup('DecorativeBox'), first.lookup('DecorativeBox'))
        self.assertEqual(parse_calls, [])
        self.assertEqual(parse_table_calls, [])
        self.assertEqual(addon_path.read_bytes(), addon_before)
        self.assertEqual(strings_path.read_bytes(), strings_before)
        self.assertEqual(old_effective.read_bytes(), poison_before)
        new_effectives = [
            path for path in self.cache.glob('effective-*.json') if path != old_effective
        ]
        self.assertEqual(len(new_effectives), 1)
        self.assertNotEqual(new_effectives[0].name, old_effective.name)
        payload = json.loads(new_effectives[0].read_text('utf-8'))
        self.assertEqual(payload['unreadable'], [])
        self.assertIn('decorativebox', payload['classes'])

    def test_normal_source_parser_unchanged_on_fresh_cache(self) -> None:
        self._write_decorative_pbo()
        calls = []
        original_parse = rap.parse_config

        def counting_parse(data):
            calls.append(len(data))
            return original_parse(data)

        with mock.patch.object(rap, 'parse_config', counting_parse):
            catalog = build_catalog(self.server, [], self.cache)
        self.assertEqual(catalog.state, 'ready', catalog.error)
        self.assertEqual(len(calls), 1)
        actual = catalog.lookup('DecorativeBox')
        self.assertIsNotNone(actual)
        self.assertEqual(actual['size'], [2, 3])
        payload = json.loads(self._cache_file('addon').read_text('utf-8'))
        self.assertEqual(len(payload['configs']), 1)
        self.assertEqual(set(payload['configs'][0]), _TREE_KEYS)


    def _assert_addon_ops_mutation_recovered(self, ops) -> None:
        self._write_decorative_pbo()
        first = self._initial_catalog()
        addon_path = self._cache_file('addon')
        healthy = json.loads(addon_path.read_text('utf-8'))
        self._stash_effective()
        payload = json.loads(addon_path.read_text('utf-8'))
        node = _find_class(payload['configs'][0], 'DecorativeBox')
        self.assertIsNotNone(node)
        self.assertIn('itemsize', node['ops'])
        node['ops']['itemsize'] = ops
        addon_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        parse_calls = []
        original_parse = rap.parse_config

        def counting_parse(data):
            parse_calls.append(len(data))
            return original_parse(data)

        with mock.patch.object(rap, 'parse_config', counting_parse):
            self._assert_recovered(first, healthy, addon_path)
        self.assertEqual(len(parse_calls), 1)

    def test_unknown_op_cache_is_miss_and_recovered(self) -> None:
        self._assert_addon_ops_mutation_recovered([['sett', [2, 3]]])

    def test_null_append_cache_is_miss_and_recovered(self) -> None:
        self._assert_addon_ops_mutation_recovered([['append', None]])

    def test_nonnull_delete_cache_is_miss_and_recovered(self) -> None:
        self._assert_addon_ops_mutation_recovered([['delete', [2, 3]]])

    def test_valid_operation_shapes_are_reused(self) -> None:
        self._write_decorative_pbo()
        first = self._initial_catalog()
        addon_path = self._cache_file('addon')
        self._stash_effective()
        payload = json.loads(addon_path.read_text('utf-8'))
        node = _find_class(payload['configs'][0], 'DecorativeBox')
        self.assertIsNotNone(node)
        node['ops']['itemsize'] = [
            [rap.OP_SET, [2, 3]],
            [rap.OP_APPEND, []],
            [rap.OP_APPEND, [4, 5]],
            [rap.OP_DELETE, None],
            [rap.OP_SET, [2, 3]],
        ]
        node['ops']['scalar'] = [[rap.OP_SET, 7], [rap.OP_DELETE, None]]
        addon_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        mutated = addon_path.read_bytes()
        parse_calls = []
        original_parse = rap.parse_config

        def counting_parse(data):
            parse_calls.append(len(data))
            return original_parse(data)

        with mock.patch.object(rap, 'parse_config', counting_parse):
            second = build_catalog(self.server, [], self.cache)
        self.assertEqual(second.state, 'ready', second.error)
        self.assertEqual(second.unreadable, [])
        self.assertEqual(second.lookup('DecorativeBox'), first.lookup('DecorativeBox'))
        self.assertEqual(second.lookup('DecorativeBox')['size'], [2, 3])
        self.assertEqual(parse_calls, [])
        self.assertEqual(addon_path.read_bytes(), mutated)
        effective = list(self.cache.glob('effective-*.json'))
        self.assertEqual(len(effective), 1)
        effective_payload = json.loads(effective[0].read_text('utf-8'))
        self.assertEqual(effective_payload['unreadable'], [])
        self.assertIn('decorativebox', effective_payload['classes'])


if __name__ == '__main__':
    unittest.main()



def test_r2_canonical_cached_tree_strict_reset_and_forward_parent_booleans():
    from sgpanel.catalog import rap, store

    base = rap.RapClass(
        name="Cargo",
        parent="OldTemplate",
        extern=False,
        deleted=False,
        reset=True,
        forward_parent=False,
    )
    child = rap.RapClass(
        name="Sub",
        parent="",
        extern=False,
        deleted=False,
        reset=False,
        forward_parent=True,
    )
    base.add(child)
    valid = base.to_json()
    assert set(valid) == _TREE_KEYS
    assert store._is_canonical_cached_tree(valid) is True

    for key in ("reset", "forward_parent"):
        missing = base.to_json()
        del missing[key]
        assert store._is_canonical_cached_tree(missing) is False

        for bad_val in (0, 1, "true", None, []):
            bad_root = base.to_json()
            bad_root[key] = bad_val
            assert store._is_canonical_cached_tree(bad_root) is False

            bad_child = base.to_json()
            bad_child["classes"]["sub"][key] = bad_val
            assert store._is_canonical_cached_tree(bad_child) is False

