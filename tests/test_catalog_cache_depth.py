'''Caché del catálogo: JSON de caché demasiado profundo no debe escapar.'''

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sgpanel.catalog import build_catalog
from sgpanel.catalog.store import Store, _read_json

from tests import pbofake


def _deep_json() -> str:
    depth = sys.getrecursionlimit() + 100
    return '[' * depth + '0' + ']' * depth


def _config(name: str) -> bytes:
    builder = pbofake.RapBuilder()
    vehicles = builder.cls('CfgVehicles')
    node = vehicles.cls(name, 'Clothing')
    node.set('itemSize', [4, 7])
    node.set('descriptionShort', 'synthetic cache depth test')
    return builder.build()


class CatalogCacheDepthTests(unittest.TestCase):
    def test_deep_invalid_cache_is_ignored_by_all_store_read_paths(self) -> None:
        for name in ('index.json', 'addon-deep.json', 'strings-deep.json', 'effective-deep.json'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp_dir:
                cache = Path(temp_dir) / 'cache'
                cache.mkdir()
                (cache / name).write_text(_deep_json(), encoding='utf-8')
                store = Store(cache)
                if name == 'index.json':
                    self.assertEqual(store._index, {})
                else:
                    method = {
                        'addon-deep.json': store.load_addon,
                        'strings-deep.json': store.load_strings,
                        'effective-deep.json': store.load_effective,
                    }[name]
                    self.assertIsNone(method('deep'))

    def test_valid_json_and_ordinary_invalid_json_are_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            valid_path = root / 'valid.json'
            valid_path.write_text(
                json.dumps({'schema': 1, 'value': [True, None, 3]}),
                encoding='utf-8',
            )
            invalid_path = root / 'invalid.json'
            invalid_path.write_text('{"schema": ', encoding='utf-8')

            self.assertEqual(
                _read_json(valid_path),
                {'schema': 1, 'value': [True, None, 3]},
            )
            self.assertIsNone(_read_json(invalid_path))

    def test_read_json_handles_decoder_recursion_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / 'valid.json'
            path.write_text('{"schema": 1}', encoding='utf-8')

            with mock.patch(
                'sgpanel.catalog.store.json.loads',
                side_effect=RecursionError('deep'),
            ) as loads:
                self.assertIsNone(_read_json(path))
            loads.assert_called_once_with('{"schema": 1}')

            with mock.patch.object(
                Path,
                'read_text',
                side_effect=RecursionError('read'),
            ):
                with self.assertRaises(RecursionError):
                    _read_json(path)

            with mock.patch(
                'sgpanel.catalog.store.json.loads',
                side_effect=RuntimeError('decoder'),
            ):
                with self.assertRaises(RuntimeError):
                    _read_json(path)

    def test_corrupt_index_and_effective_cache_are_rebuilt_ready(self) -> None:
        for layer in ('index', 'effective'):
            with self.subTest(layer=layer), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                server = root / 'server'
                addons = server / 'Addons'
                addons.mkdir(parents=True)
                for name in ('A', 'B'):
                    path = addons / f'{name.lower()}.pbo'
                    path.write_bytes(
                        pbofake.build_pbo([('config.bin', _config(name))])
                    )
                cache = root / 'cache'

                first = build_catalog(server, [], cache)
                self.assertEqual(first.state, 'ready', first.error)
                expected_a = first.lookup('A')
                expected_b = first.lookup('B')
                self.assertIsNotNone(expected_a)
                self.assertIsNotNone(expected_b)
                self.assertEqual(expected_a['size'], [4, 7])
                self.assertEqual(expected_b['size'], [4, 7])

                effective_files = list(cache.glob('effective-*.json'))
                self.assertEqual(len(effective_files), 1)
                self.assertTrue((cache / 'index.json').is_file())

                deep = _deep_json()
                damaged = cache / 'index.json' if layer == 'index' else effective_files[0]
                damaged.write_text(deep, encoding='utf-8')

                second = build_catalog(server, [], cache)
                self.assertEqual(second.state, 'ready', second.error)
                self.assertEqual(second.fingerprint, first.fingerprint)
                self.assertEqual(second.lookup('A'), expected_a)
                self.assertEqual(second.lookup('B'), expected_b)
                self.assertIsNotNone(Store(cache).load_effective(second.fingerprint))
