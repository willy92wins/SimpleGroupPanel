"""Catálogo de clases de DayZ leído de los PBO del servidor.

API pública (B1, `docs/inventory-db/PLAN.md` §2):

- `build_catalog(server_dir, mod_dirs, cache_dir) -> Catalog`
- `Catalog.state`, `.fingerprint`, `.mods`, `.unreadable`, `.lookup()`, `.to_json()`
- `mods_from_cmdline(cmdline, server_dir)`, `read_mods_config(...)`

El agente no se cablea aquí: eso es B3. Este paquete solo habla de los PBO.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any, Iterable

from . import cfgtext, merge, pbo, rap, store, strings


class CatalogError(Exception):
    """Un catálogo no se puede construir (servidor inexistente o sin PBO)."""


class Catalog:
    """Catálogo resuelto y serializable con la forma de `catalog_min.json`."""

    def __init__(
        self,
        state: str,
        fingerprint: str | None,
        mods: Iterable[str],
        unreadable: Iterable[str],
        classes: dict[str, dict[str, Any]],
        *,
        error: str | None = None,
        warnings: Iterable[str] = (),
        partial_addons: Iterable[str] = (),
    ):
        self.state = state
        self.fingerprint = fingerprint
        self.mods = list(mods)
        self.unreadable = list(unreadable)
        self._classes = classes
        self.error = error
        self.warnings = list(warnings)
        self.partial_addons = list(partial_addons)

    @classmethod
    def failed(cls, detail: str) -> "Catalog":
        return cls("error", None, [], [], {}, error=detail)

    def lookup(self, classname: str) -> dict[str, Any] | None:
        """Entrada de la clase, sin distinguir mayúsculas, o None."""
        entry = self._classes.get(classname.lower())
        return dict(entry) if entry is not None else None

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": 1,
            "fingerprint": self.fingerprint,
            "mods": list(self.mods),
            "unreadable": list(self.unreadable),
            "classes": {key: dict(value) for key, value in self._classes.items()},
        }


def _child_dir(root: Path, name: str) -> Path | None:
    """Subdirectorio `name` sin distinguir mayúsculas."""
    candidate = root / name
    if candidate.is_dir():
        return candidate
    if not root.is_dir():
        return None
    for child in root.iterdir():
        if child.is_dir() and child.name.lower() == name.lower():
            return child
    return None


def _pbos(directory: Path) -> list[Path]:
    try:
        files = [item for item in directory.iterdir() if item.is_file()]
    except OSError:
        return []
    return sorted(
        (item for item in files if item.suffix.lower() == ".pbo"),
        key=lambda item: item.name.lower(),
    )


def _vanilla_pbos(server_dir: Path) -> list[Path]:
    found: list[Path] = []
    dta = _child_dir(server_dir, "dta")
    if dta is not None:
        bin_pbo = dta / "bin.pbo"
        if bin_pbo.is_file():
            found.append(bin_pbo)
        # Solo trae `stringtable.csv`, pero ahí están los textos de todo el juego.
        language_pbo = dta / "languagecore.pbo"
        if language_pbo.is_file():
            found.append(language_pbo)
    addons = _child_dir(server_dir, "Addons")
    if addons is not None:
        found.extend(_pbos(addons))
    return found


def _mod_pbos(mod_dir: Path) -> list[Path]:
    addons = _child_dir(mod_dir, "addons")
    return _pbos(addons) if addons is not None else []


def _relative_key(path: Path, root: Path, prefix: str | None = None) -> str:
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.name
    return f"{prefix}/{rel}" if prefix else rel


def _stat_matches(path: Path, signature: tuple[int, int]) -> bool:
    """Comprueba tras leer el PBO que `(tamaño, mtime_ns)` no derivó."""
    try:
        info = path.stat()
    except OSError:
        return False
    return (info.st_size, info.st_mtime_ns) == signature


def _prepare(
    cache: store.Store, path: Path, key: str
) -> tuple[
    str | None,
    list[tuple[str, bytes]] | None,
    pbo.Pbo | None,
]:
    """sha del config ("" sin config, None ilegible) y miembros si hubo que leer."""
    try:
        info = path.stat()
    except OSError:
        return None, None, None
    signature = (info.st_size, info.st_mtime_ns)
    observed_ns = time.time_ns()
    cached = cache.remembered(key, signature, now_ns=observed_ns)
    if cached is not None:
        return cached, None, None
    reused = None
    try:
        bundle = pbo.Pbo(path)
        reused = bundle
        members = bundle.config_members()
    except pbo.PboError:
        return None, None, reused
    stable = _stat_matches(path, signature)
    verified = stable and store.is_settled(signature[1], observed_ns)
    if not members:
        cache.remember(key, signature, "", verified=verified)
        return "", None, reused if stable else None
    digest = pbo.config_digest(members)
    cache.remember(key, signature, digest, verified=verified)
    return digest, members, reused if stable else None


def _prepare_strings(
    cache: store.Store,
    path: Path,
    key: str,
    reused: pbo.Pbo | None = None,
) -> tuple[str | None, bytes | None]:
    """sha del `stringtable.csv` ("" sin tabla, None fallo transitorio) y bytes.

    Igual que con los configs, la firma `(tamaño, mtime_ns)` del PBO decide si
    hay que releerlo: un arranque en caliente no vuelve a tocar los 4,9 MB
    cuando la entrada ya quedó verificada tras asentarse el `mtime`.
    Un fallo determinista del PBO (p. ej. método de compresión no soportado o
    miembro truncado) se recuerda en el índice por firma como `""`; un
    `OSError` transitorio devuelve `None` sin recordarse.
    """
    try:
        info = path.stat()
    except OSError:
        return None, None
    signature = (info.st_size, info.st_mtime_ns)
    observed_ns = time.time_ns()
    remembered = cache.remembered_strings(key, signature, now_ns=observed_ns)
    if remembered is not None:
        return remembered, None
    settled = store.is_settled(signature[1], observed_ns)
    try:
        if reused is not None:
            bundle = pbo.Pbo(path, reused)
        else:
            bundle = pbo.Pbo(path)
        member = bundle.stringtable()
        if member is None:
            verified = _stat_matches(path, signature) and settled
            cache.remember_strings(key, signature, "", verified=verified)
            return "", None
        data = bundle.read(member)
    except pbo.PboError as exc:
        if not isinstance(exc.__cause__, OSError):
            verified = _stat_matches(path, signature) and settled
            cache.remember_strings(key, signature, "", verified=verified)
            return "", None
        return None, None
    digest = hashlib.sha256(data).hexdigest()
    verified = _stat_matches(path, signature) and settled
    cache.remember_strings(key, signature, digest, verified=verified)
    return digest, data


class _UnverifiedConfigRead(Exception):
    pass


def _materialise_strings(
    cache: store.Store,
    path: Path,
    digest: str | None,
    data: bytes | None,
    key: str | None = None,
) -> dict[str, str] | None:
    """Tabla de textos de un PBO, recuperándola del disco si falta o caducó."""
    if not digest:
        return None
    table = cache.load_strings(digest)
    if table is not None:
        return table
    if data is None:
        try:
            bundle = pbo.Pbo(path)
            member = bundle.stringtable()
            if member is None:
                if key is not None:
                    cache.forget_archive(key)
                raise CatalogError(
                    f"{path} ya no contiene stringtable.csv durante la construcción del catálogo; reintentar"
                )
            data = bundle.read(member)
        except (pbo.PboError, OSError):
            return None
        observed = hashlib.sha256(data).hexdigest()
        if observed != digest:
            if key is not None:
                cache.forget_archive(key)
            raise CatalogError(
                f"{path} cambió durante la construcción del catálogo; reintentar"
            )
        digest = observed
        table = cache.load_strings(digest)
        if table is not None:
            return table
    parsed = strings.parse_table(data)
    table = parsed if parsed is not None else {}
    cache.save_strings(digest, table)
    return table


def _payload_addon(
    payload: dict[str, Any],
    path: Path,
    key: str,
    mod: str | None,
    order: int,
) -> merge.Addon | None:
    try:
        return _addon_from_payload(payload, path, key, mod, order)
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return None


def _materialise(
    cache: store.Store,
    path: Path,
    key: str,
    mod: str | None,
    order: int,
    digest: str,
    members: list[tuple[str, bytes]] | None,
) -> merge.Addon | None:
    payload = cache.load_addon(digest)
    if payload is not None:
        addon = _payload_addon(payload, path, key, mod, order)
        if addon is not None:
            return addon

    if members is None:
        try:
            members = pbo.Pbo(path).config_members()
        except (pbo.PboError, OSError) as exc:
            raise _UnverifiedConfigRead from exc
        if not members:
            if digest:
                cache.forget_archive(key)
                raise CatalogError(
                    f"{path} ya no contiene config durante la construcción del catálogo; reintentar"
                )
            return None
        observed = pbo.config_digest(members)
        if digest and observed != digest:
            cache.forget_archive(key)
            raise CatalogError(
                f"{path} cambió durante la construcción del catálogo; reintentar"
            )
        digest = observed
        payload = cache.load_addon(digest)
        if payload is not None:
            addon = _payload_addon(payload, path, key, mod, order)
            if addon is not None:
                return addon

    try:
        payload = store.parse_members(members)
    except (pbo.PboError, rap.RapError, cfgtext.CfgTextError, RecursionError):
        return None
    try:
        addon = _addon_from_payload(payload, path, key, mod, order)
    except (KeyError, TypeError, ValueError):
        return None
    cache.save_addon(digest, payload)
    return addon


def _addon_from_payload(
    payload: dict[str, Any], path: Path, key: str, mod: str | None, order: int
) -> merge.Addon:
    configs = [rap.RapClass.from_json(raw) for raw in payload["configs"]]
    return merge.Addon(
        key=key,
        mod=mod,
        order=order,
        configs=configs,
        partial=bool(payload.get("partial", False)),
        path=path,
    )


def build_catalog(
    server_dir: str | Path, mod_dirs: Iterable[str | Path], cache_dir: str | Path
) -> Catalog:
    """Construye (o carga de caché) el catálogo de clases del servidor."""
    server = Path(server_dir)
    mods = [Path(item) for item in mod_dirs]
    cache = store.Store(cache_dir)
    try:
        if not server.is_dir():
            raise CatalogError(f"no existe el directorio del servidor: {server}")
        candidates: list[tuple[Path, str, str | None, int]] = []
        dta = _child_dir(server, "dta")
        for path in _vanilla_pbos(server):
            order = 0 if dta is not None and path.parent == dta else 1
            candidates.append((path, _relative_key(path, server), None, order))
        for order, mod in enumerate(mods, start=2):
            for path in _mod_pbos(mod):
                candidates.append((path, _relative_key(path, mod, mod.name), mod.name, order))
        if not candidates:
            raise CatalogError(f"sin PBO bajo {server}")

        prepared: list[
            tuple[
                Path,
                str,
                str | None,
                int,
                str | None,
                list[tuple[str, bytes]] | None,
                str | None,
                bytes | None,
            ]
        ] = []
        digests: list[tuple[str, str | None]] = []
        text_digests: list[tuple[str, str | None]] = []
        unreadable: list[str] = []
        strings_incomplete = False
        for path, key, mod, order in candidates:
            digest, members, reused = _prepare(cache, path, key)
            digests.append((key, digest))
            if digest is None:
                unreadable.append(key)
            string_digest, string_data = _prepare_strings(
                cache, path, key, reused
            )
            reused = None
            if string_digest is None:
                strings_incomplete = True
            text_digests.append((key, string_digest))
            prepared.append(
                (path, key, mod, order, digest, members, string_digest, string_data)
            )

        fingerprint = store.fingerprint(digests, text_digests)
        payload = None if strings_incomplete else cache.load_effective(fingerprint)
        if payload is None:
            addons: list[merge.Addon] = []
            effective_digests: list[tuple[str, str | None]] = []
            effective_text_digests: list[tuple[str, str | None]] = []
            config_incomplete = False
            for path, key, mod, order, digest, members, string_digest, string_data in prepared:
                addon: merge.Addon | None = None
                effective_digest: str | None = digest
                if digest:
                    try:
                        addon = _materialise(cache, path, key, mod, order, digest, members)
                    except _UnverifiedConfigRead:
                        config_incomplete = True
                        effective_digest = None
                        addon = None
                    if addon is None:
                        unreadable.append(key)
                effective_digests.append((key, effective_digest))
                table = _materialise_strings(
                    cache, path, string_digest, string_data, key=key
                )
                if string_digest and table is None:
                    strings_incomplete = True
                    effective_text_digests.append((key, None))
                else:
                    effective_text_digests.append((key, string_digest))
                if addon is not None:
                    addon.texts = table
                    addons.append(addon)
                elif table:
                    addons.append(
                        merge.Addon(key=key, mod=mod, order=order, configs=[], path=path, texts=table)
                    )
            if config_incomplete or strings_incomplete:
                fingerprint = store.fingerprint(
                    effective_digests if config_incomplete else digests,
                    effective_text_digests if strings_incomplete else text_digests,
                )
            entries, warnings = merge.build_entries(addons)
            payload = {
                "schema": store.CACHE_SCHEMA,
                "revision": merge.READER_REVISION,
                "fingerprint": fingerprint,
                "mods": [mod.name for mod in mods],
                "unreadable": unreadable,
                "classes": entries,
                "warnings": warnings,
                "partial_addons": [addon.key for addon in addons if addon.partial],
            }
            if not config_incomplete and not strings_incomplete:
                cache.save_effective(fingerprint, payload)
        else:
            stored = payload.get("unreadable")
            if isinstance(stored, list):
                unreadable = [str(item) for item in stored]
        classes = payload.get("classes")
        if not isinstance(classes, dict):
            raise CatalogError("caché del catálogo sin clases")
        stored_warnings = payload.get("warnings")
        stored_partial = payload.get("partial_addons")
        return Catalog(
            "ready",
            fingerprint,
            [mod.name for mod in mods],
            unreadable,
            classes,
            warnings=[str(item) for item in stored_warnings] if isinstance(stored_warnings, list) else (),
            partial_addons=[str(item) for item in stored_partial] if isinstance(stored_partial, list) else (),
        )
    except Exception as exc:  # el catálogo nunca tumba al llamante
        return Catalog.failed(f"{type(exc).__name__}: {exc}")
    finally:
        try:
            cache.flush()
        except OSError:
            pass


_FLAG = re.compile(r"(?i)(?<![A-Za-z0-9_])-(?P<flag>servermod|mod)\s*=\s*")


def _flag_value(cmdline: str, start: int) -> str:
    if start < len(cmdline) and cmdline[start] in "\"'":
        quote = cmdline[start]
        end = cmdline.find(quote, start + 1)
        if end < 0:
            return cmdline[start + 1 :]
        return cmdline[start + 1 : end]
    end = start
    while end < len(cmdline) and not cmdline[end].isspace():
        end += 1
    return cmdline[start:end]


def _normalise(paths: Iterable[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for path in paths:
        token = str(path).replace("\\", "/").rstrip("/").casefold()
        if not token or token in seen:
            continue
        seen.add(token)
        out.append(path)
    return out


def mods_from_cmdline(cmdline: str, server_dir: str | Path) -> list[Path]:
    """Mods de la línea de comandos: primero `-mod=`, después `-serverMod=`."""
    server = Path(server_dir)
    majors: list[Path] = []
    server_mods: list[Path] = []
    for match in _FLAG.finditer(cmdline or ""):
        value = _flag_value(cmdline, match.end())
        target = majors if match.group("flag").lower() == "mod" else server_mods
        for part in value.split(";"):
            part = part.strip().strip("\"'").strip()
            if not part:
                continue
            candidate = Path(part)
            target.append(candidate if candidate.is_absolute() else server / candidate)
    return _normalise(majors + server_mods)


def read_mods_config(config_path: str | Path, server_dir: str | Path) -> list[Path] | None:
    """Lista de `[dayz] mods` del fichero de configuración, o None."""
    try:
        import tomllib
    except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
        try:
            import tomli as tomllib  # type: ignore[no-redef]
        except ModuleNotFoundError:
            return None
    try:
        text = Path(config_path).read_text("utf-8")
        document = tomllib.loads(text)
    except (OSError, ValueError):
        return None
    section = document.get("dayz")
    if not isinstance(section, dict):
        return None
    mods = section.get("mods")
    if not isinstance(mods, list):
        return None
    server = Path(server_dir)
    resolved: list[Path] = []
    for item in mods:
        if not isinstance(item, str) or not item.strip():
            continue
        candidate = Path(item.strip())
        resolved.append(candidate if candidate.is_absolute() else server / candidate)
    return _normalise(resolved) or None


__all__ = [
    "Catalog",
    "CatalogError",
    "build_catalog",
    "mods_from_cmdline",
    "read_mods_config",
]
