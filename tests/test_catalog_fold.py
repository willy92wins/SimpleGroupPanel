"""Regression cases for list property fold semantics and ownership."""
from __future__ import annotations

import random
import pytest
from sgpanel.catalog.merge import _fold
from sgpanel.catalog.rap import OP_SET, OP_APPEND, OP_DELETE


def reference(ops, inherited):
    value = inherited
    for op, payload in ops:
        if op == OP_SET:
            value = payload
        elif op == OP_APPEND:
            base = value if isinstance(value, list) else []
            value = list(base) + list(payload)
        else:
            value = None
    return value


def test_unmodified_values_keep_exact_identity():
    inherited = ["base"]
    assigned = ["assigned"]
    assert _fold([], inherited) is inherited
    assert _fold([(OP_APPEND, ["x"]), (OP_SET, assigned)], inherited) is assigned
    assert _fold([(OP_SET, assigned), (OP_DELETE, None)], inherited) is None
    assert _fold([], None) is None


def test_append_never_mutates_inherited_assigned_or_payload_lists():
    token = object()
    inherited = [token]
    assigned = [token, "assigned"]
    incoming = [token, "appended"]
    ops = [(OP_APPEND, incoming), (OP_APPEND, incoming), (OP_SET, assigned),
           (OP_APPEND, incoming), (OP_APPEND, [])]
    out = _fold(ops, inherited)
    assert out == [token, "assigned", token, "appended"]
    assert out is not assigned
    assert inherited == [token]
    assert assigned == [token, "assigned"]
    assert incoming == [token, "appended"]
    assert out[0] is token and out[2] is token
    assert _fold([(OP_APPEND, [])], inherited) == inherited
    assert _fold([(OP_APPEND, [])], inherited) is not inherited


def test_append_handles_non_list_values_and_iterable_payloads():
    assert _fold([(OP_APPEND, (1, 2)), (OP_APPEND, iter([3, 4]))], "scalar") == [1, 2, 3, 4]
    assert _fold([(OP_APPEND, []), (OP_DELETE, None), (OP_APPEND, ["new"])], [1]) == ["new"]
    assert _fold([(OP_SET, False), (OP_APPEND, "xy")], None) == ["x", "y"]


def test_inherited_list_subclass_iterated_once_as_before():
    class Special(list):
        def __iter__(self):
            yield "from-custom-iterator"
    initial = Special([1, 2])
    assert _fold([(OP_APPEND, [3]), (OP_APPEND, [4])], initial) == ["from-custom-iterator", 3, 4]
    assert list.__getitem__(initial, 0) == 1
    assert _fold([], initial) is initial


def test_failing_payload_is_not_swallowed_and_original_lists_unchanged():
    inherited = [1]
    incoming = [2]
    def broken():
        yield 3
        raise RuntimeError("broken iterator")
    with pytest.raises(RuntimeError, match="broken iterator"):
        _fold([(OP_APPEND, incoming), (OP_APPEND, broken())], inherited)
    assert inherited == [1] and incoming == [2]
    with pytest.raises(TypeError):
        _fold([(OP_APPEND, None)], inherited)


def test_one_shot_operation_iterators_and_mutating_later_payload_are_consumed_in_order():
    inherited = [0]
    payload = [1]
    def ops():
        yield OP_APPEND, payload
        payload.append(2)
        yield OP_APPEND, payload
    assert _fold(ops(), inherited) == [0, 1, 1, 2]
    assert inherited == [0]


def test_seeded_differential_fold_sequences():
    rng = random.Random(20261231)
    for _ in range(1500):
        pool = [[rng.randrange(10) for _ in range(rng.randrange(8))] for _ in range(5)]
        inherited = rng.choice([None, 42, "text", *pool])
        ops = []
        for _ in range(rng.randrange(45)):
            op = rng.choice([OP_APPEND, OP_APPEND, OP_SET, OP_DELETE])
            payload = rng.choice(pool) if op == OP_APPEND else rng.choice([None, 42, "text", *pool])
            ops.append((op, payload))
        snapshots = [x[:] for x in pool]
        expected = reference(ops, inherited)
        actual = _fold(iter(ops), inherited)
        assert actual == expected
        if next((op for op, _ in reversed(ops)), None) != OP_APPEND:
            assert actual is expected
        assert pool == snapshots


def test_large_append_sequence_preserves_all_values():
    inherited = list(range(64))
    ops = [(OP_APPEND, list(range(i, i + 10))) for i in range(500)]
    assert _fold(ops, inherited) == reference(ops, inherited)
    assert inherited == list(range(64))


@pytest.mark.parametrize("reset", [OP_SET, OP_DELETE])
def test_discards_private_accumulator_immediately_at_reset(reset):
    import gc
    import weakref

    class Token:
        pass

    def ops():
        token = Token()
        ref = weakref.ref(token)
        yield OP_APPEND, iter([token])
        del token
        yield reset, None
        gc.collect()
        assert ref() is None
        yield OP_SET, ["final"]

    assert _fold(ops(), None) == ["final"]


@pytest.mark.parametrize("reset", [OP_SET, OP_DELETE])
def test_next_append_releases_discarded_assigned_list(reset):
    import gc
    import weakref

    class AssignedList(list):
        pass

    def ops():
        assigned = AssignedList()
        ref = weakref.ref(assigned)
        yield OP_SET, assigned
        yield OP_APPEND, (1,)
        assigned.extend([0] * 100)
        del assigned
        yield OP_APPEND, (2,)
        yield reset, None
        gc.collect()
        assert ref() is None
        yield OP_SET, ["final"]

    assert _fold(ops(), None) == ["final"]
