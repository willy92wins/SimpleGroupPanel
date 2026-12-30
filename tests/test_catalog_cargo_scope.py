"""Synthetic context-sensitive nested Cargo lookup regressions."""

from itertools import permutations
import pytest
from sgpanel.catalog import merge
from .test_catalog_merge import _class, _with, _root, _addon, _entries


def _scoped_fixture(order, recursive):
    if recursive:
        base = _with(_class("BaseCrate"), _class("CoreCargo", itemsCargoSize=[2, 2]),
                     _class("CargoTemplate", "CoreCargo"), _class("Cargo", "CargoTemplate"))
        name = "CoreCargo"
    else:
        base = _with(_class("BaseCrate"), _class("CargoTemplate", itemsCargoSize=[2, 2]),
                     _class("Cargo", "CargoTemplate"))
        name = "CargoTemplate"
    first = _with(_class("FirstCrate", "BaseCrate"), _class(name, itemsCargoSize=[3, 3]))
    second = _with(_class("SecondCrate", "BaseCrate"), _class(name, itemsCargoSize=[4, 4]))
    nodes = {"base": base, "first": first, "second": second}
    return [_addon("Addons/fixture.pbo", [_root(_with(_class("CfgVehicles"), *(nodes[k] for k in order)))])]


@pytest.mark.parametrize("recursive", [False, True])
@pytest.mark.parametrize("order", list(permutations(("base", "first", "second"))))
def test_nested_cargo_scope_is_independent_of_entry_order(recursive, order):
    addons = _scoped_fixture(order, recursive)
    expected = {"basecrate": [2, 2], "firstcrate": [3, 3], "secondcrate": [4, 4]}
    # Use the existing lookup algorithm with a fresh resolver per scope to establish the expected semantics.
    roots = merge.build_roots(addons)
    for key, value in expected.items():
        node = roots["cfgvehicles"].classes[key]
        fresh = merge._Resolver(roots, [])
        cargo, ambiguous = merge._cargo(fresh.chain("cfgvehicles", node), fresh)
        assert cargo == value and not ambiguous
    entries = _entries(addons)
    assert {key: value["cargo"] for key, value in entries.items()} == expected


def test_ordinary_root_lookup_retains_memo_and_inheritance():
    roots = merge.build_roots([_addon("Addons/root.pbo", [_root(_with(_class("CfgVehicles"),
        _class("BaseCrate", itemSize=[2,2]), _class("DerivedCrate", "BaseCrate", scope=2)))])])
    resolver = merge._Resolver(roots, [])
    node = roots["cfgvehicles"].classes["derivedcrate"]
    lookup = resolver.root_lookup("cfgvehicles")
    first = resolver.props(node, lookup)
    second = resolver.props(node, lookup)
    assert first is second
    assert first["itemsize"] == [2, 2] and first["scope"] == 2

def test_previous_reader_effective_cache_is_not_reused(tmp_path, monkeypatch):
    import json
    from sgpanel.catalog import build_catalog, store
    from . import pbofake

    server = tmp_path / "server"
    addons = server / "Addons"
    addons.mkdir(parents=True)
    cache = tmp_path / "cache"
    text = ("class CfgVehicles { class BaseCrate { class CargoTemplate { "
            "itemsCargoSize[]={2,2}; }; class Cargo: CargoTemplate {}; }; "
            "class DerivedCrate: BaseCrate { class CargoTemplate { "
            "itemsCargoSize[]={3,3}; }; }; };")
    (addons / "crates.pbo").write_bytes(pbofake.build_pbo([("config.cpp", text.encode())]))
    # Model the actual pre-fix effective cache payload under its previous reader revision.
    with monkeypatch.context() as old:
        old.setattr(merge, "READER_REVISION", "catalog-b1-3")
        old.setattr(store, "READER_REVISION", "catalog-b1-3")
        first = build_catalog(server, [], cache)
        assert first.state == "ready", first.error
        old_file = cache / f"effective-{first.fingerprint}.json"
        payload = json.loads(old_file.read_text("utf-8"))
        payload["classes"]["derivedcrate"]["cargo"] = [2, 2]
        old_file.write_text(json.dumps(payload), encoding="utf-8")
        old_cached = build_catalog(server, [], cache)
        assert old_cached.lookup("DerivedCrate")["cargo"] == [2, 2]
    upgraded = build_catalog(server, [], cache)
    assert upgraded.state == "ready", upgraded.error
    assert upgraded.fingerprint != first.fingerprint
    assert upgraded.lookup("BaseCrate")["cargo"] == [2, 2]
    assert upgraded.lookup("DerivedCrate")["cargo"] == [3, 3]
    assert old_file.is_file()  # revision change invalidates; no deletion or migration
    warm = build_catalog(server, [], cache)
    assert warm.fingerprint == upgraded.fingerprint
    assert warm.lookup("DerivedCrate")["cargo"] == [3, 3]

def _root_templates(count):
    return [_class(f"Template{i}", f"Template{i-1}" if i else "", itemsCargoSize=[2,2])
            for i in range(count)]


def test_warm_root_chain_can_resolve_deep_nested_cargo():
    import sys
    templates = _root_templates(sys.getrecursionlimit() + 10)
    base = _with(_class("DeepCrate"), _class("Cargo", templates[-1].name))
    roots = merge.build_roots([_addon("Addons/deep_fixture.pbo", [_root(_with(_class("CfgVehicles"), *templates, base))])])
    resolver = merge._Resolver(roots, [])
    lookup = resolver.root_lookup("cfgvehicles")
    for template in templates:
        assert resolver.props(roots["cfgvehicles"].classes[template.name.lower()], lookup)["itemscargosize"] == [2, 2]
    actual = roots["cfgvehicles"].classes["deepcrate"]
    assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([2, 2], False)


def test_equivalent_nested_scope_reuses_parent_resolution(monkeypatch):
    templates = _root_templates(32)
    base = _with(_class("ManyCopiesCrate"), _class("Cargo", templates[-1].name))
    variants = [_class(f"VariantCrate{i}", "ManyCopiesCrate") for i in range(5000)]
    roots = merge.build_roots([_addon("Addons/repeated_fixture.pbo", [_root(_with(_class("CfgVehicles"), *templates, base, *variants))])])
    resolver = merge._Resolver(roots, [])
    lookup = resolver.root_lookup("cfgvehicles")
    for template in templates:
        assert resolver.props(roots["cfgvehicles"].classes[template.name.lower()], lookup)["itemscargosize"] == [2, 2]
    folds = 0
    original = merge._fold
    def counted(ops, inherited):
        nonlocal folds
        folds += 1
        return original(ops, inherited)
    monkeypatch.setattr(merge, "_fold", counted)
    for variant in variants:
        actual = roots["cfgvehicles"].classes[variant.name.lower()]
        assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([2, 2], False)
    # All variants have an otherwise empty local scope and the same base. Recomputing each
    # of the 32 parent properties for every variant would perform 160,000 folds; at most
    # one chain per normalized equivalent lookup is enough. Allow a second bounded pass.
    assert folds <= 2 * len(templates), folds


def test_inherited_nested_cycle_warning_once_per_distinct_edge():
    def cyclic(name):
        return _with(_class(name), _class("Cargo", "Shelf"), _class("Shelf", "Cargo"))
    first, second = cyclic("FirstCrate"), cyclic("SecondCrate")
    variants = [_class(f"FirstVariant{i}", "FirstCrate") for i in range(250)]
    variants += [_class(f"SecondVariant{i}", "SecondCrate") for i in range(250)]
    roots = merge.build_roots([_addon("Addons/cycle_fixture.pbo", [_root(_with(_class("CfgVehicles"), first, second, *variants))])])
    resolver = merge._Resolver(roots, [])
    for name in (first.name, second.name, *(variant.name for variant in variants)):
        actual = roots["cfgvehicles"].classes[name.lower()]
        assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == (None, False)
    cycles = [warning for warning in resolver.warnings if "ciclo de herencia" in warning]
    # Each separate crate defines its own Cargo/Shelf nodes. Same warning text but two
    # distinct resolved recursive edges; inheriting either must not repeat its warning.
    assert len(cycles) == 2, len(cycles)

def _cargo_scope_traceback_marker(obj):
    import tracemalloc

    traceback = tracemalloc.get_object_traceback(obj)
    if traceback is None:
        raise AssertionError('object must be tracked by the active tracemalloc tracer')
    return tuple(traceback.format())


def _cargo_scope_memory_probe():
    import tracemalloc

    if tracemalloc.is_tracing():
        raise AssertionError('cargo scope probe must start with tracing disabled')
    templates = _root_templates(32)
    base = _with(_class('ManyCopiesCrate'), _class('Cargo', templates[-1].name))
    variants = [_with(_class(f'VariantCrate{i}', 'ManyCopiesCrate'), _class('Unrelated'))
                for i in range(5000)]
    roots = merge.build_roots([_addon('Addons/repeated_fixture.pbo', [_root(
        _with(_class('CfgVehicles'), *templates, base, *variants))])])
    resolver = merge._Resolver(roots, [])
    lookup = resolver.root_lookup('cfgvehicles')
    for template in templates:
        size = resolver.props(roots['cfgvehicles'].classes[template.name.lower()], lookup)['itemscargosize']
        if size != [2, 2]:
            raise AssertionError(f'unexpected template cargo size for {template.name}: {size!r}')
    folds = 0
    original = merge._fold
    def counted(ops, inherited):
        nonlocal folds
        folds += 1
        return original(ops, inherited)
    merge._fold = counted
    try:
        tracemalloc.start()
        try:
            for variant in variants:
                actual = roots['cfgvehicles'].classes[variant.name.lower()]
                result = merge._cargo(resolver.chain('cfgvehicles', actual), resolver)
                if result != ([2, 2], False):
                    raise AssertionError(
                        f'unexpected cargo resolution for {variant.name}: {result!r}'
                    )
            retained, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    finally:
        merge._fold = original
    if tracemalloc.is_tracing():
        raise AssertionError('cargo scope probe leaked tracing state')
    return folds, retained, peak


def _run_cargo_scope_memory_probe():
    import json
    import os
    import subprocess
    import sys
    import textwrap

    module_path = os.path.abspath(__file__)
    repo_root = os.path.dirname(os.path.dirname(module_path))
    script = textwrap.dedent(
        '''
        import json
        import os
        import sys
        import tracemalloc

        if not __debug__ or sys.flags.optimize != 0:
            raise RuntimeError(
                'cargo scope probe child must run without optimization: '
                f'__debug__={__debug__!r}, sys.flags.optimize={sys.flags.optimize!r}'
            )

        repo_root = sys.argv[1]
        module_path = os.path.abspath(sys.argv[2])
        if repo_root in sys.path:
            sys.path.remove(repo_root)
        sys.path.insert(0, repo_root)
        import tests.test_catalog_cargo_scope as probe_module
        if not os.path.samefile(probe_module.__file__, module_path):
            raise RuntimeError(
                f'cargo scope probe imported {probe_module.__file__!r}, expected {module_path!r}'
            )
        folds, retained, peak = probe_module._cargo_scope_memory_probe()
        if tracemalloc.is_tracing():
            raise RuntimeError('cargo scope probe child left tracing active')
        print(json.dumps({'folds': folds, 'retained': retained, 'peak': peak}))
        '''
    )
    env = os.environ.copy()
    for key in list(env):
        if key.upper() in {'PYTHONTRACEMALLOC', 'PYTHONOPTIMIZE'}:
            del env[key]
    completed = subprocess.run(
        [sys.executable, '-c', script, repo_root, module_path],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f'cargo scope probe child failed with exit code {completed.returncode}; '
            f'stdout={completed.stdout!r}; stderr={completed.stderr!r}'
        )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            'cargo scope probe child did not return JSON; '
            f'stdout={completed.stdout!r}; stderr={completed.stderr!r}'
        ) from exc
    if not isinstance(payload, dict) or set(payload) != {'folds', 'retained', 'peak'}:
        raise AssertionError(
            f'cargo scope probe child returned unexpected JSON {payload!r}; '
            f'stderr={completed.stderr!r}'
        )
    return payload['folds'], payload['retained'], payload['peak']


def test_irrelevant_nested_classes_do_not_repeat_warm_parent_resolution():
    import os
    import tracemalloc
    from unittest import mock

    was_tracing = tracemalloc.is_tracing()
    before = tracemalloc.get_traced_memory() if was_tracing else None
    with mock.patch.dict(os.environ, {'PYTHONOPTIMIZE': '1', 'PYTHONTRACEMALLOC': '1'}):
        folds, retained, peak = _run_cargo_scope_memory_probe()
    # The 5,000 local Unrelated classes cannot affect any template lookup.
    # Bound property folds AND retained/peak allocations, independent of memo representation.
    assert folds <= 64, folds
    assert retained < 8 * 1024 * 1024, retained
    assert peak < 12 * 1024 * 1024, peak
    assert tracemalloc.is_tracing() == was_tracing
    if before is not None:
        _, peak_after = tracemalloc.get_traced_memory()
        assert peak_after >= before[1]


def test_cargo_scope_memory_probe_preserves_active_caller_tracer():
    import os
    import tracemalloc
    from unittest import mock

    owned_tracer = not tracemalloc.is_tracing()
    if owned_tracer:
        tracemalloc.start()
    try:
        caller_payload = bytearray(16 * 1024 * 1024)
        caller_marker = _cargo_scope_traceback_marker(caller_payload)
        caller_peak = tracemalloc.get_traced_memory()[1]
        with mock.patch.dict(os.environ, {'PYTHONOPTIMIZE': '1', 'PYTHONTRACEMALLOC': '1'}):
            folds, retained, peak = _run_cargo_scope_memory_probe()
        assert folds <= 64, folds
        assert retained < 8 * 1024 * 1024, retained
        assert peak < 12 * 1024 * 1024, peak
        # The caller-owned tracer must not be stopped, reset, or have its traces cleared.
        assert tracemalloc.is_tracing()
        assert len(caller_payload) == 16 * 1024 * 1024
        assert _cargo_scope_traceback_marker(caller_payload) == caller_marker
        _, peak_after = tracemalloc.get_traced_memory()
        assert peak_after >= caller_peak
    finally:
        if owned_tracer:
            tracemalloc.stop()
    if owned_tracer:
        assert not tracemalloc.is_tracing()


def test_cargo_scope_memory_probe_survives_independent_unrelated_release():
    import subprocess
    import tracemalloc

    owned_tracer = not tracemalloc.is_tracing()
    if owned_tracer:
        tracemalloc.start()
    try:
        caller_payload = bytearray(16 * 1024 * 1024)
        caller_marker = _cargo_scope_traceback_marker(caller_payload)
        unrelated_payload = bytearray(32 * 1024 * 1024)
        caller_peak = tracemalloc.get_traced_memory()[1]

        released = False
        original_run = subprocess.run

        def run_after_releasing_unrelated(*args, **kwargs):
            nonlocal unrelated_payload, released
            if unrelated_payload is not None:
                unrelated_payload = None
                released = True
            return original_run(*args, **kwargs)

        subprocess.run = run_after_releasing_unrelated
        try:
            folds, retained, peak = _run_cargo_scope_memory_probe()
        finally:
            subprocess.run = original_run
        assert released
        assert folds <= 64, folds
        assert retained < 8 * 1024 * 1024, retained
        assert peak < 12 * 1024 * 1024, peak
        assert tracemalloc.is_tracing()
        assert len(caller_payload) == 16 * 1024 * 1024
        assert _cargo_scope_traceback_marker(caller_payload) == caller_marker
        _, peak_after = tracemalloc.get_traced_memory()
        assert peak_after >= caller_peak
    finally:
        if owned_tracer:
            tracemalloc.stop()
    if owned_tracer:
        assert not tracemalloc.is_tracing()


def test_nested_missing_parent_warns_once_across_root_and_equivalent_scopes():
    shared = _class("CargoTemplate", "Missing", itemsCargoSize=[2, 2])
    base = _with(_class("ManyCopiesCrate"), _class("Cargo", shared.name))
    separate = _with(_class("SeparateCrate"), _class("CargoTemplate", "Missing", itemsCargoSize=[3, 3]),
                     _class("Cargo", "CargoTemplate"))
    variants = [_with(_class(f"VariantCrate{i}", "ManyCopiesCrate"), _class("Unrelated"))
                for i in range(5000)]
    roots = merge.build_roots([_addon("Addons/missing_fixture.pbo", [_root(
        _with(_class("CfgVehicles"), shared, base, separate, *variants))])])
    resolver = merge._Resolver(roots, [])
    lookup = resolver.root_lookup("cfgvehicles")
    assert resolver.props(roots["cfgvehicles"].classes["cargotemplate"], lookup)["itemscargosize"] == [2, 2]
    for variant in variants:
        actual = roots["cfgvehicles"].classes[variant.name.lower()]
        assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([2, 2], False)
    missing = [w for w in resolver.warnings if "padre ausente" in w]
    # The shared node warns once no matter how many derived crates reach it.
    assert len(missing) == 1, missing
    actual = roots["cfgvehicles"].classes["separatecrate"]
    assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([3, 3], False)
    missing = [w for w in resolver.warnings if "padre ausente" in w]
    # Two distinct nodes with the same literal missing parent each warn, with identical text,
    # so deduplication by full warning text (instead of node ID plus normalized parent) fails.
    assert len(missing) == 2, missing
    assert missing[0] == missing[1], missing

def test_distinct_nested_parent_identity_is_correct_and_bounded():
    base = _with(_class("ManyCopiesCrate"), _class("Cargo", "CargoTemplate"))
    variants = [_with(_class(f"VariantCrate{i}", "ManyCopiesCrate"),
                     _class("CargoTemplate", itemsCargoSize=[i % 19 + 1, i % 23 + 1]))
                for i in range(5000)]
    roots = merge.build_roots([_addon("Addons/distinct_fixture.pbo", [_root(
        _with(_class("CfgVehicles"), base, *variants))])])
    resolver = merge._Resolver(roots, [])
    for i, variant in enumerate(variants):
        actual = roots["cfgvehicles"].classes[variant.name.lower()]
        assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([i % 19 + 1, i % 23 + 1], False)
    assert len(resolver._nested_memo) <= 128
    assert len(resolver._nested_contexts) <= 32


def test_semantic_hit_admits_repeated_second_exact_scope(monkeypatch):
    templates = _root_templates(32)
    base = _with(_class("ManyCopiesCrate"), _class("Cargo", templates[-1].name))
    middle = _with(_class("MiddleCrate", "ManyCopiesCrate"), _class("Unrelated"))
    variants = [_class(f"VariantCrate{i}", "MiddleCrate") for i in range(5000)]
    roots = merge.build_roots([_addon("Addons/repeated_scope.pbo", [_root(
        _with(_class("CfgVehicles"), *templates, base, middle, *variants))])])
    resolver = merge._Resolver(roots, [])
    lookup = resolver.root_lookup("cfgvehicles")
    for template in templates:
        resolver.props(roots["cfgvehicles"].classes[template.name.lower()], lookup)
    actual = roots["cfgvehicles"].classes["manycopiescrate"]
    assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([2, 2], False)
    calls = 0
    original = merge._key
    def counted(name):
        nonlocal calls
        if name.lower().startswith("template"):
            calls += 1
        return original(name)
    monkeypatch.setattr(merge, "_key", counted)
    for variant in variants:
        actual = roots["cfgvehicles"].classes[variant.name.lower()]
        assert merge._cargo(resolver.chain("cfgvehicles", actual), resolver) == ([2, 2], False)
    assert calls <= 64, calls
    assert len(resolver._nested_contexts) <= 32
    assert len(resolver._nested_memo) <= 128


def test_one_shot_semantic_scope_does_not_evict_warm_shortcuts(monkeypatch):
    templates = _root_templates(32)
    warm = [_with(_class(f"WarmCrate{i}"), _class("Cargo", templates[-1].name))
            for i in range(32)]
    other = _with(_class("OtherCrate", warm[0].name), _class("Unrelated"))
    roots = merge.build_roots([_addon("Addons/warm_scope.pbo", [_root(
        _with(_class("CfgVehicles"), *templates, *warm, other))])])
    resolver = merge._Resolver(roots, [])
    classes = roots["cfgvehicles"].classes
    def cargo(name):
        return merge._cargo(resolver.chain("cfgvehicles", classes[name.lower()]), resolver)
    for scope in warm:
        assert cargo(scope.name) == ([2, 2], False)
    calls = 0
    original = merge._key
    def counted(name):
        nonlocal calls
        if name.lower().startswith("template"):
            calls += 1
        return original(name)
    monkeypatch.setattr(merge, "_key", counted)
    assert cargo(other.name) == ([2, 2], False)
    assert calls == 32, calls
    calls = 0
    for scope in warm:
        assert cargo(scope.name) == ([2, 2], False)
    assert calls == 0, calls
    assert len(resolver._nested_contexts) <= 32
    assert len(resolver._nested_memo) <= 128


def test_cargo_scope_probe_ignores_optimized_child_environment(monkeypatch):
    monkeypatch.setenv("PYTHONOPTIMIZE", "1")
    folds, retained, peak = _run_cargo_scope_memory_probe()
    # The fixture actually visits every variant; zero folds indicates skipped work.
    assert 0 < folds <= 64, folds
    assert retained < 8 * 1024 * 1024 and peak < 12 * 1024 * 1024


def test_cargo_scope_probe_preserves_caller_when_unrelated_memory_freed(monkeypatch):
    import subprocess
    import tracemalloc

    owned = not tracemalloc.is_tracing()
    if owned:
        tracemalloc.start()
    try:
        external = [bytearray(32 * 1024 * 1024)]
        original = subprocess.run
        def dropping_external(*args, **kwargs):
            external.clear()
            return original(*args, **kwargs)
        monkeypatch.setattr(subprocess, "run", dropping_external)
        test_cargo_scope_memory_probe_preserves_active_caller_tracer()
        assert not external
        assert tracemalloc.is_tracing()
    finally:
        if owned:
            tracemalloc.stop()


def test_semantic_probation_is_bounded_without_evicting_warm_shortcuts():
    templates = _root_templates(32)
    warm = [_with(_class(f"WarmCrate{i}"), _class("Cargo", templates[-1].name))
            for i in range(32)]
    others = [_with(_class(f"OtherCrate{i}", warm[0].name), _class("Unrelated"))
              for i in range(40)]
    roots = merge.build_roots([_addon("Addons/warm_scope.pbo", [_root(
        _with(_class("CfgVehicles"), *templates, *warm, *others))])])
    resolver = merge._Resolver(roots, [])
    classes = roots["cfgvehicles"].classes
    def cargo(name):
        return merge._cargo(resolver.chain("cfgvehicles", classes[name.lower()]), resolver)
    for scope in warm:
        assert cargo(scope.name) == ([2, 2], False)
    hot = set(resolver._nested_contexts)
    for scope in others:
        assert cargo(scope.name) == ([2, 2], False)
        assert len(resolver._nested_probation) <= 32
        assert set(resolver._nested_contexts) == hot
    assert len(resolver._nested_probation) == 32
    assert len(resolver._nested_memo) <= 128
