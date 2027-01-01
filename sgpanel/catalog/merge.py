"""Mezcla de los configs de varios addons imitando al motor de DayZ.

Pasos:
1. `CfgPatches` y `requiredAddons` de cada addon.
2. Orden topológico estable (Kahn) por `requiredAddons`, desempatando por el
   orden de la lista de mods y después por la ruta. Un ciclo o un requisito
   ausente se anota y se cae a ese mismo orden.
3. Aplicación en orden sobre un árbol **sin resolver** de `CfgVehicles`,
   `CfgWeapons` y `CfgMagazines`, sin distinguir mayúsculas y conservando el
   nombre canónico. Reabrir una clase pisa propiedad a propiedad (también con
   arrays vacíos), `+=` concatena y `delete` borra la clase.
4. Resolución al final, subiendo por los padres con memo y corte de ciclos, para
   que el override de una base alcance a sus derivadas.
5. Rejilla: `itemsCargoSize` directo o el de la subclase `Cargo` (que también
   se hereda), el más cercano en la cadena. Si ambos están en el mismo nivel,
   gana el directo y se marca `cargo_ambiguous`.
6. `displayName`: un literal se queda tal cual; una referencia `$STR_...` se
   resuelve contra la tabla del `stringtable.csv` (ver `strings.py`) y, si la
   clave no está, queda sin nombre.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from . import strings as stringtable
from .rap import OP_APPEND, OP_DELETE, OP_SET, RapClass

#: Raíces que entran en el catálogo, en orden de preferencia ante colisiones.
ROOT_NAMES = ("cfgvehicles", "cfgweapons", "cfgmagazines")

#: Se sube a las huellas de caché: cambiar el lector invalida índice, addons
#: y catálogo resuelto, y no solo los ficheros ya versionados.
READER_REVISION = "catalog-b1-7"


@dataclass
class Addon:
    """Un PBO con config o textos: sus árboles por miembro, mod, posición y tabla."""

    key: str
    mod: str | None
    order: int
    configs: list[RapClass] = field(default_factory=list)
    partial: bool = False
    path: Path | None = None
    texts: Mapping[str, str] | None = None

    def patches(self) -> dict[str, list[str]]:
        """`CfgPatches` de todos sus miembros: nombre -> requiredAddons."""
        found: dict[str, list[str]] = {}
        for config in self.configs:
            patches = config.child("CfgPatches")
            if patches is None:
                continue
            for node in patches.classes.values():
                if node.extern or node.deleted:
                    continue
                required = _strings(node.own("requiredAddons"))
                found[node.name] = required
        return found

    def required_names(self) -> list[str]:
        names: list[str] = []
        for required in self.patches().values():
            for name in required:
                if name not in names:
                    names.append(name)
        return names


def _key(name: str) -> str:
    return name.lower()


def _strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _grid(value: Any) -> list[int] | None:
    """Par [ancho, alto] positivo a partir de un valor de config, o None.

    Un `{0,0}` del config no es una rejilla usable (p. ej. `Weapon_Base`), así
    que se devuelve None en vez de pintar una cuadrícula vacía.
    """
    if not isinstance(value, list) or len(value) != 2:
        return None
    out: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        if isinstance(item, float) and not math.isfinite(item):
            return None
        out.append(int(item))
    if out[0] <= 0 or out[1] <= 0:
        return None
    return out


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _fold(ops: Iterable[tuple[str, Any]], inherited: Any) -> Any:
    value = inherited
    owned = False
    for op, payload in ops:
        if op == OP_SET:
            value = payload
            owned = False
        elif op == OP_APPEND:
            if owned:
                value.extend(list(payload))
            else:
                private = list(value) if isinstance(value, list) else []
                private.extend(list(payload))
                value = private
                private = None
                owned = True
        else:  # OP_DELETE
            value = None
            owned = False
    return value


def order_addons(addons: list[Addon]) -> tuple[list[Addon], list[str]]:
    """Orden topológico estable; devuelve (addons ordenados, avisos)."""
    warnings: list[str] = []
    providers: dict[str, list[int]] = {}
    requirements: list[list[str]] = []
    for index, addon in enumerate(addons):
        patches = addon.patches()
        for patch in patches:
            providers.setdefault(_key(patch), []).append(index)
        requirements.append(list(dict.fromkeys(
            name for names in patches.values() for name in names
        )))

    dependents: list[list[int]] = [[] for _ in addons]
    indegree = [0] * len(addons)
    for index, addon in enumerate(addons):
        seen: set[int] = set()
        for required in requirements[index]:
            targets = providers.get(_key(required))
            if not targets:
                warnings.append(f"{addon.key}: requiredAddons ausente «{required}»")
                continue
            for target in targets:
                if target != index and target not in seen:
                    seen.add(target)
                    dependents[target].append(index)
        indegree[index] = len(seen)

    heap: list[tuple[int, str, int]] = [
        (addons[index].order, addons[index].key, index)
        for index in range(len(addons))
        if indegree[index] == 0
    ]
    heapq.heapify(heap)
    ordered: list[Addon] = []
    while heap:
        _, _, index = heapq.heappop(heap)
        ordered.append(addons[index])
        for dependent in dependents[index]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                heapq.heappush(
                    heap, (addons[dependent].order, addons[dependent].key, dependent)
                )

    if len(ordered) < len(addons):
        remaining = [addon for index, addon in enumerate(addons) if indegree[index] > 0]
        remaining.sort(key=lambda addon: (addon.order, addon.key))
        names = ", ".join(addon.key for addon in remaining)
        warnings.append(f"ciclo en requiredAddons; se cae al orden de la lista: {names}")
        ordered.extend(remaining)
    return ordered, warnings


def build_roots(addons: list[Addon]) -> dict[str, RapClass]:
    """Aplica los addons ya ordenados sobre un árbol sin resolver."""
    roots: dict[str, RapClass] = {}
    for addon in addons:
        for config in addon.configs:
            for name, node in config.classes.items():
                if name not in ROOT_NAMES:
                    continue
                target = roots.get(name)
                if target is None:
                    target = RapClass(name=node.name)
                    roots[name] = target
                target.absorb(node, addon.mod)
    return roots


class _Resolver:
    '''Resuelve propiedades subiendo por los padres, con memo y corte de ciclos.'''

    _NESTED_RESULT_LIMIT = 128
    _NESTED_CONTEXT_LIMIT = 32

    def __init__(self, roots: dict[str, RapClass], warnings: list[str]):
        self.roots = roots
        self.warnings = warnings
        self._memo: dict[int, dict[str, Any]] = {}
        # Clave semántica (cadena de identidades + terminación) -> resultado final.
        self._nested_memo: dict[tuple[Any, ...], dict[str, Any]] = {}
        # Atajo sólo para contextos y nodo inicial exactamente idénticos.
        self._nested_contexts: dict[tuple[tuple[int, ...], int], dict[str, Any]] = {}
        self._cycle_warnings: set[tuple[int, int]] = set()
        self._missing_warnings: set[tuple[int, str]] = set()

    def _warn_missing(self, node: RapClass) -> None:
        key = (id(node), _key(node.parent or ''))
        if key not in self._missing_warnings:
            self._missing_warnings.add(key)
            self.warnings.append(f'{node.name}: padre ausente «{node.parent}»')

    def _warn_cycle(self, node: RapClass, parent: RapClass) -> None:
        edge = (id(node), id(parent))
        if edge not in self._cycle_warnings:
            self._cycle_warnings.add(edge)
            self.warnings.append(f'{node.name}: ciclo de herencia con «{node.parent}»')

    @staticmethod
    def _remember(cache: dict[Any, Any], key: Any, value: Any, limit: int) -> None:
        if key not in cache and len(cache) >= limit:
            cache.pop(next(iter(cache)))
        cache[key] = value

    # -- propiedades ----------------------------------------------------
    def props(self, node: RapClass, lookup: Callable[[str], RapClass | None]) -> dict[str, Any]:
        return self._resolve(node, lookup, frozenset(), self._memo)

    def _resolve(
        self,
        node: RapClass,
        lookup: Callable[[str], RapClass | None],
        stack: frozenset[int],
        memo: dict[int, dict[str, Any]],
    ) -> dict[str, Any]:
        path = set(stack)
        pending: list[RapClass] = []
        current = node
        while True:
            current_id = id(current)
            cached = memo.get(current_id)
            if cached is None:
                inherited: dict[str, Any] = {}
                if current.parent:
                    parent = lookup(current.parent)
                    if parent is None:
                        self._warn_missing(current)
                    elif id(parent) in path or id(parent) == current_id:
                        self._warn_cycle(current, parent)
                    else:
                        pending.append(current)
                        path.add(current_id)
                        current = parent
                        continue
                resolved = dict(inherited)
                for key, ops in current.ops.items():
                    resolved[key] = _fold(ops, inherited.get(key))
                memo[current_id] = resolved
            else:
                resolved = cached

            while pending:
                child = pending.pop()
                child_id = id(child)
                path.discard(child_id)
                inherited = resolved
                child_resolved = dict(inherited)
                for key, ops in child.ops.items():
                    child_resolved[key] = _fold(ops, inherited.get(key))
                memo[child_id] = child_resolved
                resolved = child_resolved
            return resolved

    def root_lookup(self, root_key: str) -> Callable[[str], RapClass | None]:
        root = self.roots[root_key]

        def lookup(name: str) -> RapClass | None:
            return root.classes.get(_key(name))

        return lookup

    def chain(
        self,
        root_key: str,
        node: RapClass,
        lookup: Callable[[str], RapClass | None] | None = None,
    ) -> list[RapClass]:
        '''Cadena de ancestros de `node` (él primero), cortando ciclos.'''
        if lookup is None:
            lookup = self.root_lookup(root_key)
        out: list[RapClass] = []
        seen: set[int] = set()
        current: RapClass | None = node
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            out.append(current)
            current = lookup(current.parent) if current.parent else None
        return out

    def _resolve_nested(
        self, node: RapClass, lookup: Callable[[str], RapClass | None]
    ) -> tuple[dict[str, Any], bool]:
        visited: list[RapClass] = []
        seen: set[int] = set()
        current = node
        while True:
            current_id = id(current)
            visited.append(current)
            seen.add(current_id)
            if not current.parent:
                terminal: tuple[Any, ...] = (0,)
                break
            parent = lookup(current.parent)
            if parent is None:
                self._warn_missing(current)
                terminal = (1, _key(current.parent))
                break
            if id(parent) in seen:
                self._warn_cycle(current, parent)
                terminal = (2, id(parent))
                break
            current = parent

        key = (tuple(id(item) for item in visited), terminal)
        cached = self._nested_memo.get(key)
        if cached is not None:
            return cached, True

        resolved: dict[str, Any] = {}
        for item in reversed(visited):
            inherited = resolved
            resolved = dict(inherited)
            for prop, ops in item.ops.items():
                resolved[prop] = _fold(ops, inherited.get(prop))
        self._remember(
            self._nested_memo, key, resolved, self._NESTED_RESULT_LIMIT
        )
        return resolved, False

    def nested_props(self, node: RapClass, chain: list[RapClass]) -> dict[str, Any]:
        '''Propiedades de una clase anidada (p. ej. `Cargo`), con su ámbito.'''
        scopes = [scope for scope in chain if scope.classes]
        context = tuple(id(scope) for scope in scopes)
        fast_key = (context, id(node))
        cached = self._nested_contexts.get(fast_key)
        if cached is not None:
            return cached

        def lookup(name: str) -> RapClass | None:
            key = _key(name)
            for scope in scopes:
                found = scope.classes.get(key)
                if found is not None:
                    return found
            # Use the same fixed root precedence as build_entries, independent
            # of source member order or sorted parsed-cache JSON keys.
            for root_key in ROOT_NAMES:
                root = self.roots.get(root_key)
                if root is None:
                    continue
                found = root.classes.get(key)
                if found is not None:
                    return found
            return None

        resolved, semantic_hit = self._resolve_nested(node, lookup)
        probation: dict[Any, None] | None = getattr(
            self, '_nested_probation', None
        )
        if probation is None:
            probation = {}
            self._nested_probation = probation

        if not semantic_hit:
            probation.pop(fast_key, None)
            self._remember(
                self._nested_contexts,
                fast_key,
                resolved,
                self._NESTED_CONTEXT_LIMIT,
            )
            return resolved

        if fast_key in probation:
            probation.pop(fast_key, None)
            self._remember(
                self._nested_contexts,
                fast_key,
                resolved,
                self._NESTED_CONTEXT_LIMIT,
            )
            return resolved

        self._remember(
            probation, fast_key, None, self._NESTED_CONTEXT_LIMIT
        )
        return resolved


def _display_name(value: Any, texts: Mapping[str, str] | None) -> str | None:
    """Nombre legible del objeto: el literal tal cual o la clave del `stringtable`."""
    if not isinstance(value, str) or not value.strip():
        return None
    if not stringtable.is_reference(value):
        return value
    if texts is None:
        return None
    return texts.get(stringtable.key_of(value)) or None


def _entry(
    node: RapClass,
    props: dict[str, Any],
    chain: list[RapClass],
    resolver: _Resolver,
    texts: Mapping[str, str] | None,
) -> dict[str, Any]:
    size = _grid(props.get("itemsize"))
    cargo, ambiguous = _cargo(chain, resolver)
    return {
        "name": node.name,
        "display_name": _display_name(props.get("displayname"), texts),
        "size": size,
        "cargo": cargo,
        "cargo_ambiguous": ambiguous,
        "attachments": _strings(props.get("attachments")),
        "slots": _strings(props.get("inventoryslot")),
        "qmax": _number(props.get("varquantitymax")),
        "mod": node.mod,
    }


def _cargo(chain: list[RapClass], resolver: _Resolver) -> tuple[list[int] | None, bool]:
    nested_blocked = False
    for level in chain:
        declared = level.declares("itemscargosize")
        direct = _grid(level.own("itemscargosize")) if declared else None
        cleared = declared and direct is None
        cargo_node = level.classes.get("cargo")
        cargo = None
        if cargo_node is not None and cargo_node.deleted:
            nested_blocked = True
        elif (
            not nested_blocked
            and cargo_node is not None
            and not cargo_node.extern
        ):
            nested = resolver.nested_props(cargo_node, chain)
            cargo = _grid(nested.get("itemscargosize"))
            if cargo_node.reset:
                nested_blocked = True
        if direct is not None and cargo is not None:
            return direct, True
        if direct is not None:
            return direct, False
        if cargo is not None:
            return cargo, False
        if cleared:
            return None, False
    return None, False


def _merge_texts(
    ordered: list[Addon], extra: Mapping[str, str] | None
) -> dict[str, str] | None:
    """Tabla de textos en el mismo orden de carga que los configs (`requiredAddons`)."""
    merged: dict[str, str] = {}
    for addon in ordered:
        if addon.texts:
            merged.update(addon.texts)
    if extra:
        merged.update(extra)
    return merged or None


def build_entries(
    addons: list[Addon], texts: Mapping[str, str] | None = None
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Mezcla los addons y devuelve ({clase en minúsculas: entrada}, avisos).

    Los textos de cada addon (`Addon.texts`) se fusionan en el mismo orden
    topológico que sus configs (`requiredAddons`); si se pasa `texts`, se
    aplica encima como tabla plana.
    """
    ordered, warnings = order_addons(addons)
    merged_texts = _merge_texts(ordered, texts)
    roots = build_roots(ordered)
    resolver = _Resolver(roots, warnings)
    entries: dict[str, dict[str, Any]] = {}
    for root_key in ROOT_NAMES:
        root = roots.get(root_key)
        if root is None:
            continue
        lookup = resolver.root_lookup(root_key)
        for key, node in root.classes.items():
            if node.extern or node.deleted or key in entries:
                continue
            chain = resolver.chain(root_key, node, lookup)
            props = resolver.props(node, lookup)
            entries[key] = _entry(node, props, chain, resolver, merged_texts)
    return entries, warnings
