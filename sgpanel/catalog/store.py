"""Caché en disco del catálogo: configs parseados y catálogo resuelto.

Tres capas:

- `addon-<sha256 del config>.json`: árbol sin resolver de un PBO. Es inmutable
  (el nombre es el hash de su contenido).
- `strings-<sha256 del stringtable.csv>.json`: tabla de textos de un
  `stringtable.csv`. También inmutable.
- `effective-<huella>.json`: catálogo resuelto. La huella es el sha256 de la
  lista ordenada `(pbo, sha256 del config)` más la de los `stringtable.csv` y
  la revisión del lector.

La invalidación es barata: un `index.json` guarda `(tamaño, mtime_ns, sha,
verificado)` de cada PBO (y otro con el del `stringtable.csv`). Un arranque en
caliente evita releer el PBO solo cuando la entrada coincide, ya quedó
verificada y el `mtime` supera la ventana conservadora `STAT_SETTLE_NS` (2 s).
Esto acota escrituras locales recientes con igual tamaño y `mtime`, pero no
garantiza detectar cambios arbitrarios (p. ej. `mtime` preservado o
retrodatado, saltos severos no observados del reloj de pared o corrupción
silenciosa del almacenamiento).

Todas las escrituras son atómicas: `.tmp` en el mismo directorio y `os.replace`.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Iterable

from . import cfgtext, rap
from .merge import READER_REVISION

CACHE_SCHEMA = 1
INDEX_NAME = "index.json"
#: Sufijo del índice donde se recuerda el sha del `stringtable.csv` de un PBO.
STRINGS_KEY = "#stringtable"
#: Ventana conservadora (2 s) de asentamiento de `mtime` antes de confiar sin releer.
STAT_SETTLE_NS = 2_000_000_000

#: Dominio/versión de la huella del catálogo resuelto. Cambiarlo invalida de
#: una sola vez las cachés `effective-*` (los archivos no se borran).
EFFECTIVE_FINGERPRINT_DOMAIN = b"sgpanel-effective-fingerprint-v6\0"


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


_TREE_KEYS = frozenset(
    ('name', 'parent', 'extern', 'deleted', 'reset', 'forward_parent', 'ops', 'classes')
)
_TREE_OPS = frozenset((rap.OP_SET, rap.OP_APPEND, rap.OP_DELETE))


def _is_canonical_cached_tree(raw: Any) -> bool:
    # Forma exacta de RapClass.to_json; valida ops y payloads canónicos.
    stack = [raw]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict) or set(node) != _TREE_KEYS:
            return False
        if not isinstance(node['name'], str) or not isinstance(node['parent'], str):
            return False
        if (
            not isinstance(node['extern'], bool)
            or not isinstance(node['deleted'], bool)
            or not isinstance(node['reset'], bool)
            or not isinstance(node['forward_parent'], bool)
        ):
            return False
        ops = node['ops']
        classes = node['classes']
        if not isinstance(ops, dict) or not isinstance(classes, dict):
            return False
        for key, entries in ops.items():
            if not isinstance(key, str) or not isinstance(entries, list):
                return False
            for entry in entries:
                if not (isinstance(entry, list) and len(entry) == 2):
                    return False
                op, payload = entry
                if not isinstance(op, str) or op not in _TREE_OPS:
                    return False
                if op == rap.OP_APPEND:
                    if not isinstance(payload, list):
                        return False
                elif op == rap.OP_DELETE:
                    if payload is not None:
                        return False
        for key, child in classes.items():
            if not isinstance(key, str):
                return False
            stack.append(child)
    return True


def is_settled(mtime_ns: int, now_ns: int | None = None) -> bool:
    """Devuelve True si `mtime_ns` supera la ventana conservadora sin ser futuro."""
    if now_ns is None:
        now_ns = time.time_ns()
    return now_ns - mtime_ns >= STAT_SETTLE_NS


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _write_json(path: Path, payload: Any) -> None:
    # dumps, y no dump: a un fichero, Python recorre el catálogo sin su codificador rápido y tarda el triple.
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    handle = None
    owned_path = None
    published = False
    replace_uncertain = False
    try:
        last_collision = None
        for _ in range(16):
            candidate = os.path.join(str(path.parent), f".{secrets.token_hex(4)}.tmp")
            try:
                handle = open(candidate, "x", encoding="utf-8", newline="\n")
            except FileExistsError as exc:
                last_collision = exc
                continue
            owned_path = candidate
            break
        else:
            assert last_collision is not None
            raise last_collision
        handle.write(serialized)
        handle.close()
        replace_uncertain = True
        try:
            os.replace(owned_path, path)
        except OSError:
            replace_uncertain = False
            raise
        published = True
        replace_uncertain = False
    finally:
        if not published and not replace_uncertain:
            if owned_path is None and handle is not None:
                owned_path = getattr(handle, "name", None)
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
            if owned_path is not None:
                try:
                    os.unlink(owned_path)
                except OSError:
                    pass


def parse_members(members: list[tuple[str, bytes]]) -> dict[str, Any]:
    """Convierte los miembros config de un PBO en un payload de caché."""
    configs: list[rap.RapClass] = []
    partial = False
    for name, data in members:
        if name.lower().endswith(".cpp"):
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = data.decode("latin-1")
            tree, marked = cfgtext.parse_cpp(text)
            partial = partial or marked
        else:
            tree = rap.parse_config(data)
        configs.append(tree)
    return {
        "schema": CACHE_SCHEMA,
        "revision": READER_REVISION,
        "partial": partial,
        "configs": [config.to_json() for config in configs],
    }


class Store:
    """Índice y ficheros de caché de un directorio del catálogo."""

    def __init__(self, cache_dir: str | Path):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._path = self.cache_dir / INDEX_NAME
        self._index: dict[str, tuple[int, int, str, bool]] = {}
        self._dirty = False
        self._load_index()

    # -- índice ---------------------------------------------------------
    def _load_index(self) -> None:
        raw = _read_json(self._path)
        if (
            not isinstance(raw, dict)
            or raw.get("schema") != CACHE_SCHEMA
            or raw.get("revision") != READER_REVISION
        ):
            return
        addons = raw.get("addons")
        if not isinstance(addons, dict):
            return
        entries: dict[str, tuple[int, int, str, bool]] = {}
        for key, value in addons.items():
            if not (isinstance(key, str) and isinstance(value, list)):
                continue
            if len(value) == 3:
                verified = False
            elif len(value) == 4 and isinstance(value[3], bool):
                verified = value[3]
            else:
                continue
            if (
                _is_strict_int(value[0])
                and _is_strict_int(value[1])
                and isinstance(value[2], str)
            ):
                entries[key] = (value[0], value[1], value[2], verified)
        self._index = entries

    def _demote_archive(self, key: str) -> None:
        """Invalida la verificación de las entradas del PBO y de sus textos."""
        for entry_key in (key, key + STRINGS_KEY):
            entry = self._index.get(entry_key)
            if entry is not None and entry[3]:
                self._index[entry_key] = (entry[0], entry[1], entry[2], False)
                self._dirty = True

    def _remembered(
        self,
        entry_key: str,
        archive_key: str,
        signature: tuple[int, int],
        *,
        now_ns: int | None = None,
    ) -> str | None:
        if not is_settled(signature[1], now_ns):
            self._demote_archive(archive_key)
            return None
        entry = self._index.get(entry_key)
        if entry is None or entry[0] != signature[0] or entry[1] != signature[1]:
            return None
        if not entry[3]:
            return None
        return entry[2]

    def remembered(
        self,
        key: str,
        signature: tuple[int, int],
        *,
        now_ns: int | None = None,
    ) -> str | None:
        """sha recordado para `key` si firma coincide, está verificada y asentada."""
        archive_key = (
            key.removesuffix(STRINGS_KEY)
            if STRINGS_KEY and key.endswith(STRINGS_KEY)
            else key
        )
        return self._remembered(
            key,
            archive_key,
            signature,
            now_ns=now_ns,
        )

    def remember(
        self,
        key: str,
        signature: tuple[int, int],
        digest: str,
        *,
        verified: bool | None = None,
    ) -> None:
        if verified is None:
            verified = is_settled(signature[1])
        entry = (signature[0], signature[1], digest, bool(verified))
        if self._index.get(key) != entry:
            self._index[key] = entry
            self._dirty = True

    def remembered_strings(
        self,
        key: str,
        signature: tuple[int, int],
        *,
        now_ns: int | None = None,
    ) -> str | None:
        """sha del `stringtable.csv` recordado para el PBO `key`, o None."""
        return self._remembered(
            key + STRINGS_KEY,
            key,
            signature,
            now_ns=now_ns,
        )

    def remember_strings(
        self,
        key: str,
        signature: tuple[int, int],
        digest: str,
        *,
        verified: bool | None = None,
    ) -> None:
        self.remember(key + STRINGS_KEY, signature, digest, verified=verified)

    def forget_archive(self, key: str) -> None:
        """Olvida las firmas recordadas del PBO y de sus textos."""
        removed = False
        for entry_key in (key, key + STRINGS_KEY):
            if self._index.pop(entry_key, None) is not None:
                removed = True
        if removed:
            self._dirty = True

    def flush(self) -> None:
        if not self._dirty:
            return
        payload = {
            "schema": CACHE_SCHEMA,
            "revision": READER_REVISION,
            "addons": {key: list(value) for key, value in self._index.items()},
        }
        _write_json(self._path, payload)
        self._dirty = False

    # -- addons ---------------------------------------------------------
    def _addon_path(self, digest: str) -> Path:
        return self.cache_dir / f"addon-{digest}.json"

    def load_addon(self, digest: str) -> dict[str, Any] | None:
        raw = _read_json(self._addon_path(digest))
        if not isinstance(raw, dict):
            return None
        if raw.get("schema") != CACHE_SCHEMA or raw.get("revision") != READER_REVISION:
            return None
        configs = raw.get("configs")
        if not isinstance(configs, list):
            return None
        if not all(_is_canonical_cached_tree(config) for config in configs):
            return None
        return raw

    def save_addon(self, digest: str, payload: dict[str, Any]) -> None:
        _write_json(self._addon_path(digest), payload)

    # -- textos ---------------------------------------------------------
    def _strings_path(self, digest: str) -> Path:
        return self.cache_dir / f"strings-{digest}.json"

    def load_strings(self, digest: str) -> dict[str, str] | None:
        raw = _read_json(self._strings_path(digest))
        if not isinstance(raw, dict):
            return None
        if raw.get("schema") != CACHE_SCHEMA or raw.get("revision") != READER_REVISION:
            return None
        table = raw.get("strings")
        if not isinstance(table, dict):
            return None
        return {
            str(key): str(value)
            for key, value in table.items()
            if isinstance(key, str) and isinstance(value, str)
        }

    def save_strings(self, digest: str, table: dict[str, str]) -> None:
        _write_json(
            self._strings_path(digest),
            {
                "schema": CACHE_SCHEMA,
                "revision": READER_REVISION,
                "strings": table,
            },
        )

    # -- catálogo resuelto ----------------------------------------------
    def _effective_path(self, fingerprint: str) -> Path:
        return self.cache_dir / f"effective-{fingerprint}.json"

    def load_effective(self, fingerprint: str) -> dict[str, Any] | None:
        raw = _read_json(self._effective_path(fingerprint))
        if not isinstance(raw, dict):
            return None
        if raw.get("schema") != CACHE_SCHEMA or raw.get("revision") != READER_REVISION:
            return None
        if raw.get("fingerprint") != fingerprint or not isinstance(raw.get("classes"), dict):
            return None
        return raw

    def save_effective(self, fingerprint: str, payload: dict[str, Any]) -> None:
        _write_json(self._effective_path(fingerprint), payload)


def _encode_fingerprint_sha(sha: str | None) -> bytes:
    """Codifica un sha sin confundir desconocido (`None`) con ausente (`''`)."""
    if sha is None:
        return b"unreadable"
    if sha == "":
        return b"absent"
    return b"sha:" + sha.encode("ascii")


def fingerprint(
    digests: list[tuple[str, str | None]],
    strings: Iterable[tuple[str, str | None]] = (),
) -> str:
    """Huella del catálogo: configs, `stringtable.csv` y revisión del lector.

    Cambiar un `stringtable.csv` cambia la huella igual que cambiar un config,
    así que el catálogo resuelto se reconstruye con los nombres nuevos. Un
    config o stringtable ilegible (`None`) no comparte huella con uno ausente
    (`''`), y el dominio versión invalida una sola vez las cachés antiguas.
    """
    digest = hashlib.sha256()
    digest.update(EFFECTIVE_FINGERPRINT_DOMAIN)
    digest.update(READER_REVISION.encode("ascii"))
    for key, sha in digests:
        digest.update(b"\0")
        digest.update(key.encode("utf-8"))
        digest.update(b"=")
        digest.update(_encode_fingerprint_sha(sha))
    for key, sha in strings:
        digest.update(b"\0string\0")
        digest.update(key.encode("utf-8"))
        digest.update(b"=")
        digest.update(_encode_fingerprint_sha(sha))
    return digest.hexdigest()
