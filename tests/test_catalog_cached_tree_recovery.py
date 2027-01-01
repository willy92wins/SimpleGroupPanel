'''Recuperación de addon-<sha>.json corruptos sin envenenar effective-*.json.'''

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from sgpanel.catalog import build_catalog, pbo, rap, store

from . import pbofake


def _config(name: str = 'DecorativeBox', size: tuple[int, int] = (2, 3), extra: str = '') -> bytes:
    builder = pbofake.RapBuilder()
    vehicles = builder.cls('CfgVehicles')
    node = vehicles.cls(name, 'Clothing')
    node.set('itemSize', list(size))
    if extra:
        node.set('descriptionShort', extra)
    return builder.build()


def _encode_sha(sha: str | None) -> bytes:
    if sha is None:
        return b'unreadable'
    if sha == '':
        return b'absent'
    return b'sha:' + sha.encode('ascii')


def _fingerprint_for_domain(
    domain: bytes,
    digests: list[tuple[str, str | None]],
    strings: list[tuple[str, str | None]],
) -> str:
    digest = hashlib.sha256()
    digest.update(domain)
    digest.update(store.READER_REVISION.encode('ascii'))
    for key, sha in digests:
        digest.update(b'\0')
        digest.update(key.encode('utf-8'))
        digest.update(b'=')
        digest.update(_encode_sha(sha))
    for key, sha in strings:
        digest.update(b'\0string\0')
        digest.update(key.encode('utf-8'))
        digest.update(b'=')
        digest.update(_encode_sha(sha))
    return digest.hexdigest()


class CachedTreeRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.server = self.tmp / 'server'
        self.addons = self.server / 'Addons'
        self.addons.mkdir(parents=True)
        self.pbo_path = self.addons / 'decorative.pbo'
        self.pbo_path.write_bytes(pbofake.build_pbo([('config.bin', _config())]))
        old_ns = time.time_ns() - 10_000_000_000
        os.utime(self.pbo_path, ns=(old_ns, old_ns))
        self.cache = self.tmp / 'cache'

        first = build_catalog(self.server, [], self.cache)
        self.assertEqual(first.state, 'ready', first.error)
        self.assertIsNotNone(first.lookup('DecorativeBox'))
        self.assertEqual(first.lookup('DecorativeBox')['size'], [2, 3])
        self.first = first

        addon_files = list(self.cache.glob('addon-*.json'))
        self.assertEqual(len(addon_files), 1)
        self.addon_file = addon_files[0]
        self.healthy_addon = json.loads(self.addon_file.read_text('utf-8'))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _stash_effective(self, name: str = 'effective-aside') -> Path:
        aside = self.tmp / name
        aside.mkdir()
        for path in self.cache.glob('effective-*.json'):
            path.replace(aside / path.name)
        return aside

    def _corrupt_addon(self, mutate) -> None:
        payload = json.loads(self.addon_file.read_text('utf-8'))
        self.assertEqual(payload.get('schema'), store.CACHE_SCHEMA)
        self.assertIsInstance(payload.get('configs'), list)
        mutate(payload)
        self.addon_file.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')

    def _assert_recovered(self):
        second = build_catalog(self.server, [], self.cache)
        self.assertEqual(second.state, 'ready', second.error)
        self.assertEqual(second.unreadable, [])
        expected = self.first.lookup('DecorativeBox')
        actual = second.lookup('DecorativeBox')
        self.assertIsNotNone(actual)
        self.assertEqual(actual, expected)
        self.assertEqual(actual['size'], [2, 3])
        repaired = json.loads(self.addon_file.read_text('utf-8'))
        self.assertEqual(repaired, self.healthy_addon)
        self.assertTrue(list(self.cache.glob('effective-*.json')))
        return second

    def test_configs_none_is_recovered_from_pbo(self) -> None:
        self._stash_effective()
        self._corrupt_addon(lambda payload: payload.__setitem__('configs', [None]))
        self._assert_recovered()

    def test_root_classes_list_is_recovered_from_pbo(self) -> None:
        self._stash_effective()
        self._corrupt_addon(lambda payload: payload['configs'][0].__setitem__('classes', []))
        self._assert_recovered()

    def test_malformed_ops_pair_is_recovered(self) -> None:
        self._stash_effective()
        self._corrupt_addon(
            lambda payload: payload['configs'][0].__setitem__('ops', {'broken': [['set']]})
        )
        self._assert_recovered()

    def test_invalid_nested_structure_is_recovered(self) -> None:
        self._stash_effective()
        self._corrupt_addon(
            lambda payload: payload['configs'][0].__setitem__('classes', {'DecorativeBox': []})
        )
        self._assert_recovered()

    def test_recursion_error_in_cached_conversion_is_recovered(self) -> None:
        self._stash_effective()
        import sgpanel.catalog as catalog
        original_conversion = catalog._addon_from_payload
        original_parse = rap.parse_config
        conversion_calls = []
        parse_calls = []
        events = []

        def flaky_conversion(payload, path, key, mod, order):
            conversion_calls.append(payload)
            if not parse_calls:
                events.append('cached conversion')
                raise RecursionError('cached tree too deep')
            events.append('fresh conversion')
            return original_conversion(payload, path, key, mod, order)

        def counting_parse(data):
            parse_calls.append(len(data))
            events.append('fresh parse')
            return original_parse(data)

        with (
            mock.patch('sgpanel.catalog._addon_from_payload', flaky_conversion),
            mock.patch.object(rap, 'parse_config', counting_parse),
        ):
            self._assert_recovered()

        self.assertEqual(len(conversion_calls), 3)
        self.assertEqual(len(parse_calls), 1)
        self.assertEqual(
            events,
            ['cached conversion', 'cached conversion', 'fresh parse', 'fresh conversion'],
        )

    def test_old_poisoned_effective_is_invalidated_and_addon_cache_reused(self) -> None:
        self._stash_effective()
        index_path = self.cache / 'index.json'
        index = json.loads(index_path.read_text('utf-8'))
        entries = index['addons']
        keys = [key for key in entries if not key.endswith(store.STRINGS_KEY)]
        self.assertEqual(len(keys), 1)
        key = keys[0]
        cfg_digest = entries[key][2]
        strings_entry = entries.get(key + store.STRINGS_KEY)
        string_digest = strings_entry[2] if strings_entry is not None else ''
        old_fp = _fingerprint_for_domain(
            b'sgpanel-effective-fingerprint-v2\0',
            [(key, cfg_digest)],
            [(key, string_digest)],
        )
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
        addon_before = self.addon_file.read_bytes()

        calls = []
        original_parse = rap.parse_config

        def counting(data):
            calls.append(len(data))
            return original_parse(data)

        with mock.patch.object(rap, 'parse_config', counting):
            second = build_catalog(self.server, [], self.cache)

        self.assertEqual(second.state, 'ready', second.error)
        self.assertEqual(second.unreadable, [])
        self.assertEqual(second.lookup('DecorativeBox'), self.first.lookup('DecorativeBox'))
        self.assertEqual(calls, [])
        self.assertEqual(self.addon_file.read_bytes(), addon_before)
        self.assertTrue(old_effective.is_file())
        self.assertEqual(json.loads(old_effective.read_text('utf-8'))['classes'], {})
        new_effective = [
            path for path in self.cache.glob('effective-*.json') if path != old_effective
        ]
        self.assertEqual(len(new_effective), 1)
        self.assertNotEqual(new_effective[0].name, old_effective.name)

    def test_fresh_conversion_error_fails_closed_and_retries(self) -> None:
        for error_type in (AttributeError, RecursionError):
            with self.subTest(error=error_type.__name__):
                cache = self.tmp / f'fresh-cache-{error_type.__name__}'
                original = rap.RapClass.from_json
                calls = []

                def flaky(raw):
                    calls.append(raw)
                    if len(calls) == 1:
                        raise error_type('fresh conversion failed')
                    return original(raw)

                with mock.patch.object(rap.RapClass, 'from_json', flaky):
                    failed = build_catalog(self.server, [], cache)

                self.assertEqual(len(calls), 1)
                self.assertEqual(failed.state, 'error')
                self.assertIn(error_type.__name__, failed.error or '')
                self.assertIsNone(failed.lookup('DecorativeBox'))
                self.assertEqual(list(cache.glob('effective-*.json')), [])
                self.assertEqual(list(cache.glob('addon-*.json')), [])

                retried = build_catalog(self.server, [], cache)
                self.assertEqual(retried.state, 'ready', retried.error)
                self.assertEqual(retried.unreadable, [])
                self.assertEqual(
                    retried.lookup('DecorativeBox'),
                    self.first.lookup('DecorativeBox'),
                )
                self.assertTrue(list(cache.glob('effective-*.json')))
                self.assertTrue(list(cache.glob('addon-*.json')))

    def test_healthy_warm_cache_does_not_parse(self) -> None:
        calls = []
        original_parse = rap.parse_config

        def counting(data):
            calls.append(len(data))
            return original_parse(data)

        with mock.patch.object(rap, 'parse_config', counting):
            second = build_catalog(self.server, [], self.cache)

        self.assertEqual(second.state, 'ready', second.error)
        self.assertEqual(second.lookup('DecorativeBox'), self.first.lookup('DecorativeBox'))
        self.assertEqual(calls, [])

    def test_digest_mismatch_fails_closed(self) -> None:
        self._stash_effective()
        self._corrupt_addon(lambda payload: payload.__setitem__('configs', [None]))
        index_path = self.cache / 'index.json'
        index = json.loads(index_path.read_text('utf-8'))
        entries = index['addons']
        keys = [key for key in entries if not key.endswith(store.STRINGS_KEY)]
        self.assertEqual(len(keys), 1)
        key = keys[0]
        old_digest = entries[key][2]

        self.pbo_path.write_bytes(
            pbofake.build_pbo([('config.bin', _config(extra='contenido distinto'))])
        )
        old_ns = time.time_ns() - 10_000_000_000
        os.utime(self.pbo_path, ns=(old_ns, old_ns))
        stat = self.pbo_path.stat()
        entries[key] = [stat.st_size, stat.st_mtime_ns, old_digest, True]
        strings_key = key + store.STRINGS_KEY
        if strings_key in entries:
            entries[strings_key] = [stat.st_size, stat.st_mtime_ns, '', True]
        index_path.write_text(json.dumps(index, ensure_ascii=False), encoding='utf-8')

        second = build_catalog(self.server, [], self.cache)
        self.assertEqual(second.state, 'error')
        self.assertIn('CatalogError', second.error or '')
        self.assertIn('cambió', second.error or '')
        self.assertIsNone(second.lookup('DecorativeBox'))
        self.assertEqual(list(self.cache.glob('effective-*.json')), [])
        self.assertEqual(
            json.loads(self.addon_file.read_text('utf-8'))['configs'],
            [None],
        )

    def test_transient_read_failure_fails_closed_and_retries(self) -> None:
        self._stash_effective()
        self._corrupt_addon(lambda payload: payload.__setitem__('configs', [None]))
        with mock.patch.object(
            pbo.Pbo, 'config_members', side_effect=OSError('transient read failure')
        ):
            second = build_catalog(self.server, [], self.cache)
        self.assertEqual(second.state, 'ready', second.error)
        self.assertIsNone(second.lookup('DecorativeBox'))
        self.assertEqual(len(second.unreadable), 1)
        self.assertIn('decorative.pbo', second.unreadable[0])
        self.assertEqual(list(self.cache.glob('effective-*.json')), [])
        self.assertEqual(
            json.loads(self.addon_file.read_text('utf-8'))['configs'],
            [None],
        )

        third = build_catalog(self.server, [], self.cache)
        self.assertEqual(third.state, 'ready', third.error)
        self.assertEqual(third.unreadable, [])
        self.assertEqual(third.lookup('DecorativeBox'), self.first.lookup('DecorativeBox'))


if __name__ == '__main__':
    unittest.main()
